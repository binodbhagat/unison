import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.config import get_settings
from app.db.models import ChannelAccount, User, WebhookEvent, Workspace
from app.db.session import get_db
from app.schemas.canonical import (
    CanonicalInboundEvent,
    CanonicalStatusEvent,
    SimulateInboundRequest,
    SimulateStatusRequest,
)
from app.services.messaging import apply_status_update, ingest_canonical_inbound, serialize_message
from app.workers.tasks import enqueue_job, get_adapter

router = APIRouter(tags=["webhooks"])


def _extract_external_account_id(channel: str, payload: dict[str, Any]) -> str | None:
    if payload.get("external_account_id"):
        return str(payload["external_account_id"])
    obj = payload.get("object")
    entries = payload.get("entry") or []
    if obj == "whatsapp_business_account" and entries:
        changes = (entries[0] or {}).get("changes") or []
        if changes:
            meta = ((changes[0] or {}).get("value") or {}).get("metadata") or {}
            if meta.get("phone_number_id"):
                return str(meta["phone_number_id"])
    elif obj in {"instagram", "page"} and entries:
        if entries[0].get("id"):
            return str(entries[0]["id"])
    elif channel in {"tiktok", "tiktok_comment"} and payload.get("business_id"):
        return str(payload["business_id"])
    elif channel == "email" and payload.get("to"):
        return str(payload["to"]).strip().lower()
    return None


async def _resolve_workspace_id(
    db: AsyncSession, channel: str, payload: dict[str, Any]
) -> str | None:
    ext_account_id = _extract_external_account_id(channel, payload)
    if ext_account_id:
        acct = (
            await db.execute(
                select(ChannelAccount).where(ChannelAccount.external_account_id == ext_account_id)
            )
        ).scalars().first()
        if acct is not None:
            return acct.workspace_id
    slug = get_settings().default_workspace_slug
    ws = (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one_or_none()
    return ws.id if ws else None


@router.get("/webhooks/{channel}")
async def verify_webhook_challenge(
    channel: str,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    """Meta-compatible webhook verification handshake."""
    if hub_mode == "subscribe" and hub_verify_token == get_settings().webhook_verify_token:
        return Response(content=hub_challenge or "", media_type="text/plain")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification token mismatch")


@router.post("/webhooks/{channel}")
async def receive_webhook(
    channel: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Verify HMAC on raw body, persist WebhookEvent, enqueue async processing, ACK 200 OK."""
    adapter = get_adapter(channel)
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"Unsupported channel '{channel}'")

    raw_body = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}
    sig_valid = await adapter.verify_webhook(headers, raw_body)

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        payload = {}

    ws_id = await _resolve_workspace_id(db, channel, payload)
    ev = WebhookEvent(
        workspace_id=ws_id,
        channel=channel,
        event_type=str(payload.get("event_kind") or payload.get("object") or "webhook"),
        signature_valid=sig_valid,
        status="pending" if sig_valid else "rejected",
        error_message=None if sig_valid else "Invalid webhook signature",
        headers={
            k: v
            for k, v in headers.items()
            if k in {"x-hub-signature-256", "x-socify-signature", "x-tiktok-signature", "content-type", "user-agent"}
        },
        payload=payload,
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)

    if not sig_valid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    dispatch_backend = await enqueue_job("process_webhook_event", ev.id)
    return {
        "ok": True,
        "webhook_event_id": ev.id,
        "trace_id": ev.trace_id,
        "workspace_id": ws_id,
        "queue": dispatch_backend,
    }


@router.post("/api/simulator/inbound")
async def simulate_inbound(
    body: SimulateInboundRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Authenticated dev helper to simulate an inbound canonical message directly."""
    event = CanonicalInboundEvent(
        channel=body.channel,
        external_message_id=body.external_message_id,
        external_thread_id=body.external_thread_id,
        sender_external_id=body.sender_external_id,
        sender_name=body.sender_name,
        sender_email=body.sender_email,
        sender_phone=body.sender_phone,
        message_type=body.message_type,
        body=body.body,
        metadata=body.metadata,
    )
    msg, created = await ingest_canonical_inbound(db, user.workspace_id, event)
    return {
        "created": created,
        "duplicate": not created,
        "message": serialize_message(msg).model_dump(mode="json") if msg else None,
    }


@router.post("/api/simulator/status")
async def simulate_status(
    body: SimulateStatusRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Authenticated dev helper to simulate provider delivery/read receipts."""
    msg = await apply_status_update(
        db,
        user.workspace_id,
        CanonicalStatusEvent(
            channel=body.channel,
            external_message_id=body.external_message_id,
            status=body.status,
            error_message=body.error_message,
        ),
    )
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"message": serialize_message(msg).model_dump(mode="json")}


@router.get("/api/webhook-events")
async def list_webhook_events(
    status_filter: str | None = Query(default=None, alias="status"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    query = select(WebhookEvent).where(WebhookEvent.workspace_id == user.workspace_id)
    if status_filter:
        query = query.where(WebhookEvent.status == status_filter)
    events = (
        await db.execute(query.order_by(WebhookEvent.received_at.desc()).limit(100))
    ).scalars().all()
    return [
        {
            "id": e.id,
            "channel": e.channel,
            "event_type": e.event_type,
            "signature_valid": e.signature_valid,
            "status": e.status,
            "error_message": e.error_message,
            "attempts": e.attempts,
            "trace_id": e.trace_id,
            "received_at": e.received_at.isoformat(),
            "processed_at": e.processed_at.isoformat() if e.processed_at else None,
        }
        for e in events
    ]
