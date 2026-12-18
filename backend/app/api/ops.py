import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.email_imap import poll_imap_unseen
from app.api.deps import get_current_user
from app.config import get_settings
from app.db.models import CannedReply, User, WebhookEvent
from app.db.session import get_db
from app.services.media import (
    ALLOWED_UPLOAD_PREFIXES,
    resolve_local_media_path,
    save_bytes_media,
)
from app.services.security import hash_password
from app.workers.tasks import process_webhook_event

router = APIRouter(prefix="/api", tags=["ops"])


class CreateUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(default="agent", pattern="^(owner|admin|agent)$")


class UpdateUserRequest(BaseModel):
    role: str | None = Field(default=None, pattern="^(owner|admin|agent)$")
    is_active: bool | None = None
    full_name: str | None = Field(default=None, min_length=1, max_length=200)


class CannedReplyRequest(BaseModel):
    shortcode: str = Field(min_length=1, max_length=64, pattern="^[a-zA-Z0-9_-]+$")
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=5000)


class UploadMediaRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = "application/octet-stream"
    data_base64: str = Field(min_length=1)


def _require_admin(user: User) -> None:
    if user.role not in {"owner", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin or owner role required",
        )


@router.get("/users")
async def list_workspace_users(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    users = (
        await db.execute(
            select(User)
            .where(User.workspace_id == user.workspace_id)
            .order_by(User.full_name.asc())
        )
    ).scalars().all()
    return [
        {
            "id": u.id,
            "full_name": u.full_name,
            "email": u.email,
            "role": u.role,
            "is_active": u.is_active,
        }
        for u in users
    ]


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def create_workspace_user(
    body: CreateUserRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_admin(user)
    new_user = User(
        workspace_id=user.workspace_id,
        email=body.email.strip().lower(),
        full_name=body.full_name.strip(),
        password_hash=hash_password(body.password),
        role=body.role,
        is_active=True,
    )
    db.add(new_user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Email already exists") from exc
    await db.refresh(new_user)
    return {
        "id": new_user.id,
        "full_name": new_user.full_name,
        "email": new_user.email,
        "role": new_user.role,
        "is_active": new_user.is_active,
    }


@router.patch("/users/{target_user_id}")
async def update_workspace_user(
    target_user_id: str,
    body: UpdateUserRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_admin(user)
    target = (
        await db.execute(
            select(User).where(User.id == target_user_id, User.workspace_id == user.workspace_id)
        )
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if body.role is not None:
        target.role = body.role
    if body.is_active is not None:
        target.is_active = body.is_active
    if body.full_name is not None:
        target.full_name = body.full_name.strip()
    await db.commit()
    await db.refresh(target)
    return {
        "id": target.id,
        "full_name": target.full_name,
        "email": target.email,
        "role": target.role,
        "is_active": target.is_active,
    }


@router.get("/canned-replies")
async def list_canned_replies(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, str]]:
    rows = (
        await db.execute(
            select(CannedReply)
            .where(CannedReply.workspace_id == user.workspace_id)
            .order_by(CannedReply.shortcode.asc())
        )
    ).scalars().all()
    return [{"id": r.id, "shortcode": r.shortcode, "title": r.title, "body": r.body} for r in rows]


@router.post("/canned-replies", status_code=status.HTTP_201_CREATED)
async def create_canned_reply(
    body: CannedReplyRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    row = CannedReply(
        workspace_id=user.workspace_id,
        shortcode=body.shortcode.lower().strip(),
        title=body.title.strip(),
        body=body.body.strip(),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Shortcode already exists") from exc
    await db.refresh(row)
    return {"id": row.id, "shortcode": row.shortcode, "title": row.title, "body": row.body}


@router.delete("/canned-replies/{reply_id}")
async def delete_canned_reply(
    reply_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    row = (
        await db.execute(
            select(CannedReply).where(
                CannedReply.id == reply_id,
                CannedReply.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Canned reply not found")
    await db.delete(row)
    await db.commit()
    return {"deleted": True}


@router.post("/media/upload")
async def upload_media(
    body: UploadMediaRequest,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ct = body.content_type.split(";")[0].strip().lower()
    if not any(ct.startswith(prefix) for prefix in ALLOWED_UPLOAD_PREFIXES):
        raise HTTPException(status_code=400, detail=f"Unsupported content type '{ct}'")
    raw_b64 = body.data_base64.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 data") from exc
    try:
        return save_bytes_media(data, content_type=ct, filename_hint=body.filename)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc


@router.get("/media/{storage_key}")
async def serve_media(storage_key: str) -> FileResponse:
    path = resolve_local_media_path(storage_key)
    if path is None:
        raise HTTPException(status_code=404, detail="Media not found")
    return FileResponse(str(path))


@router.post("/email/poll-imap")
async def trigger_imap_poll(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    s = get_settings()
    if not (s.imap_host and s.imap_username and s.imap_password):
        return {"configured": False, "ingested": 0, "message": "Set IMAP_HOST/USERNAME/PASSWORD in .env to poll mail."}
    count = await poll_imap_unseen(db, user.workspace_id)
    return {"configured": True, "ingested": count}


@router.get("/channels/status")
async def channels_status(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.api.channel_config import _account_is_configured, _env_defaults_present
    from app.db.models import ChannelAccount
    from app.services.security import decrypt_credentials

    accounts = (
        await db.execute(select(ChannelAccount).where(ChannelAccount.workspace_id == user.workspace_id))
    ).scalars().all()
    creds_by_ch: dict[str, tuple[bool, bool]] = {}
    for a in accounts:
        creds = decrypt_credentials(a.encrypted_credentials) if a.encrypted_credentials else {}
        if _account_is_configured(a.channel, creds):
            creds_by_ch[a.channel] = (True, a.is_active)

    def _status(ch: str, fallback: str = "sandbox") -> str:
        if ch == "webchat":
            return "live"
        db_ok, is_active = creds_by_ch.get(ch, (False, True))
        if (db_ok or _env_defaults_present(ch)) and is_active:
            return "live"
        return fallback

    return [
        {"channel": "webchat", "label": "Website Chat", "status": "live", "mode": "local_widget", "detail": "Embeddable JS widget active at /widget-demo"},
        {"channel": "email", "label": "Email", "status": _status("email"), "mode": "smtp_imap", "detail": "Header threading + HTML sanitization + IMAP poller"},
        {"channel": "whatsapp", "label": "WhatsApp", "status": _status("whatsapp"), "mode": "cloud_api", "detail": "24h window enforcement + template support"},
        {"channel": "instagram", "label": "Instagram DMs", "status": _status("instagram"), "mode": "meta_graph", "detail": "Shared Meta webhook parser & Graph API"},
        {"channel": "messenger", "label": "Messenger", "status": _status("messenger"), "mode": "meta_graph", "detail": "Shared Meta webhook parser & Graph API"},
        {"channel": "voice", "label": "Voice (WebRTC)", "status": _status("voice"), "mode": "twilio", "detail": "Decoupled call_logs & timeline events"},
        {"channel": "tiktok", "label": "TikTok", "status": _status("tiktok", "awaiting_approval"), "mode": "official_or_bsp", "detail": "DM & comment adapter (official API/BSP only)"},
    ]


@router.post("/webhook-events/{event_id}/replay")
async def replay_webhook_event(
    event_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ev = (
        await db.execute(
            select(WebhookEvent).where(
                WebhookEvent.id == event_id,
                WebhookEvent.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if ev is None:
        raise HTTPException(status_code=404, detail="Webhook event not found")
    await process_webhook_event(None, ev.id)
    await db.refresh(ev)
    return {
        "id": ev.id,
        "status": ev.status,
        "attempts": ev.attempts,
        "error_message": ev.error_message,
    }
