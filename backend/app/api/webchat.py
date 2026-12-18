import asyncio
from collections import defaultdict, deque
import json
import time
import uuid
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Contact, ContactIdentity, Conversation, Message, Workspace
from app.db.session import get_db, get_session_factory
from app.schemas.canonical import CanonicalInboundEvent
from app.services.event_bus import event_bus, widget_topic
from app.services.messaging import ingest_canonical_inbound, serialize_message

router = APIRouter(tags=["webchat"])

# Sliding-window rate limiter for public widget messages (30 msgs / 60s per key)
_RATE_WINDOW_SECONDS = 60.0
_RATE_MAX_REQUESTS = 30
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


def _check_widget_rate_limit(key: str) -> None:
    now = time.monotonic()
    bucket = _rate_buckets[key]
    cutoff = now - _RATE_WINDOW_SECONDS
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= _RATE_MAX_REQUESTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please wait before sending more messages.",
        )
    bucket.append(now)


class WidgetSessionRequest(BaseModel):
    visitor_token: str | None = None
    name: str | None = None
    email: str | None = None


class WidgetMessageRequest(BaseModel):
    visitor_token: str = Field(min_length=4, max_length=128)
    body: str = Field(min_length=1, max_length=5000)
    name: str | None = None
    email: str | None = None
    client_message_id: str | None = None


async def _default_workspace(db: AsyncSession) -> Workspace:
    slug = get_settings().default_workspace_slug
    ws = (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one_or_none()
    if ws is None:
        raise HTTPException(status_code=503, detail="Workspace not initialized")
    return ws


@router.post("/api/widget/session")
async def init_widget_session(
    body: WidgetSessionRequest, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Initialize or resume an anonymous website chat visitor session."""
    ws = await _default_workspace(db)
    token = body.visitor_token or f"vis_{uuid.uuid4().hex[:20]}"

    identity = (
        await db.execute(
            select(ContactIdentity).where(
                ContactIdentity.workspace_id == ws.id,
                ContactIdentity.channel == "webchat",
                ContactIdentity.external_id == token,
            )
        )
    ).scalar_one_or_none()

    conv = None
    messages: list[dict[str, Any]] = []
    if identity is not None:
        contact = (
            await db.execute(select(Contact).where(Contact.id == identity.contact_id))
        ).scalar_one_or_none()
        if contact:
            if body.name and contact.display_name in {"Unknown Contact", token, "Website Visitor"}:
                contact.display_name = body.name.strip()
            if body.email and not contact.primary_email:
                contact.primary_email = body.email.strip().lower()
            await db.commit()
        conv = (
            await db.execute(
                select(Conversation)
                .where(
                    Conversation.workspace_id == ws.id,
                    Conversation.channel == "webchat",
                    Conversation.external_thread_id == token,
                )
                .order_by(desc(Conversation.last_message_at))
                .limit(1)
            )
        ).scalar_one_or_none()
        if conv:
            rows = (
                await db.execute(
                    select(Message)
                    .where(
                        Message.conversation_id == conv.id,
                        Message.is_internal_note.is_(False),
                    )
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            messages = [serialize_message(m).model_dump(mode="json") for m in rows]

    return {
        "visitor_token": token,
        "conversation_id": conv.id if conv else None,
        "messages": messages,
    }


@router.post("/api/widget/messages")
async def send_widget_message(
    body: WidgetMessageRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Receive an inbound message from the embeddable website chat widget."""
    client_ip = request.client.host if request.client else "unknown"
    _check_widget_rate_limit(f"{client_ip}:{body.visitor_token}")
    ws = await _default_workspace(db)
    event = CanonicalInboundEvent(
        channel="webchat",
        external_account_id="webchat-default",
        external_message_id=body.client_message_id or f"wc_{uuid.uuid4().hex[:16]}",
        external_thread_id=body.visitor_token,
        sender_external_id=body.visitor_token,
        sender_name=body.name or "Website Visitor",
        sender_email=body.email.strip().lower() if body.email else None,
        message_type="text",
        body=body.body.strip(),
        metadata={"source": "widget"},
    )
    msg, created = await ingest_canonical_inbound(db, ws.id, event)
    assert msg is not None
    serialized = serialize_message(msg).model_dump(mode="json")
    await event_bus.publish(
        widget_topic(msg.conversation_id),
        {"type": "message.created", "message": serialized},
    )
    return {
        "created": created,
        "conversation_id": msg.conversation_id,
        "message": serialized,
    }


async def _verify_widget_ownership(conversation_id: str, visitor_token: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        conv = (
            await db.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.channel == "webchat",
                )
            )
        ).scalar_one_or_none()
        if conv is None:
            return False
        if conv.external_thread_id == visitor_token:
            return True
        ident = (
            await db.execute(
                select(ContactIdentity).where(
                    ContactIdentity.contact_id == conv.contact_id,
                    ContactIdentity.channel == "webchat",
                    ContactIdentity.external_id == visitor_token,
                )
            )
        ).scalar_one_or_none()
        return ident is not None


@router.websocket("/ws/widget")
async def widget_websocket(
    websocket: WebSocket,
    visitor_token: str = Query(..., min_length=4),
    conversation_id: str | None = Query(default=None),
) -> None:
    """Bidirectional visitor WebSocket strictly verified to belong to visitor_token."""
    if not conversation_id:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not await _verify_widget_ownership(conversation_id, visitor_token):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    topic = widget_topic(conversation_id)
    await websocket.accept()
    queue = event_bus.subscribe_local(topic)
    await websocket.send_json({"type": "connected", "conversation_id": conversation_id})

    async def _sender() -> None:
        while True:
            ev = await queue.get()
            msg = ev.get("message") or {}
            # Never leak internal agent notes to visitors!
            if msg.get("is_internal_note"):
                continue
            await websocket.send_json(ev)

    async def _receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})

    sender_task = asyncio.create_task(_sender())
    receiver_task = asyncio.create_task(_receiver())
    try:
        _, pending = await asyncio.wait(
            {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        sender_task.cancel()
        receiver_task.cancel()
        event_bus.unsubscribe_local(topic, queue)
