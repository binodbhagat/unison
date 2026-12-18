import asyncio
import logging
from typing import Any

from sqlalchemy import select

from app.adapters.email import EmailAdapter
from app.adapters.meta import MetaAdapter
from app.adapters.simulator import SimulatorAdapter
from app.adapters.tiktok import TikTokAdapter
from app.config import get_settings
from app.db.base import utc_now
from app.db.models import ChannelAccount, ContactIdentity, Conversation, Message, WebhookEvent
from app.db.session import get_session_factory
from app.schemas.canonical import AttachmentSchema, CanonicalStatusEvent
from app.services.media import archive_remote_media
from app.services.messaging import apply_status_update, ingest_canonical_inbound
from app.services.security import decrypt_credentials

logger = logging.getLogger(__name__)

_ADAPTERS = {
    "simulator": SimulatorAdapter(),
    "webchat": SimulatorAdapter(),
    "email": EmailAdapter(),
    "meta": MetaAdapter(),
    "whatsapp": MetaAdapter(),
    "instagram": MetaAdapter(),
    "messenger": MetaAdapter(),
    "tiktok": TikTokAdapter(),
    "tiktok_comment": TikTokAdapter(),
}


def get_adapter(channel: str):
    return _ADAPTERS.get(channel)


async def _archive_event_attachments(attachments: list[AttachmentSchema]) -> list[AttachmentSchema]:
    """Archive any expiring remote HTTPS attachment URLs using SSRF-guarded storage."""
    archived: list[AttachmentSchema] = []
    for att in attachments:
        if att.url and not att.url.startswith("/api/media/"):
            try:
                saved = await archive_remote_media(att.url, filename_hint=att.filename)
                archived.append(
                    AttachmentSchema(
                        storage_key=saved["storage_key"],
                        url=saved["url"],
                        mime_type=saved["mime_type"],
                        size_bytes=saved["size_bytes"],
                        filename=saved["filename"],
                    )
                )
                continue
            except Exception as exc:
                logger.warning("Skipping media archival for %s: %s", att.url, exc)
        archived.append(att)
    return archived


async def process_webhook_event(ctx: dict[str, Any] | None, webhook_event_id: str) -> None:
    """Process a persisted WebhookEvent row into canonical messages / status updates."""
    factory = get_session_factory()
    async with factory() as db:
        ev = (
            await db.execute(select(WebhookEvent).where(WebhookEvent.id == webhook_event_id))
        ).scalar_one_or_none()
        if ev is None:
            logger.warning("WebhookEvent %s not found", webhook_event_id)
            return

        ev.attempts += 1
        adapter = get_adapter(ev.channel)
        if adapter is None:
            ev.status = "failed"
            ev.error_message = f"No adapter registered for channel '{ev.channel}'"
            await db.commit()
            return

        if not ev.workspace_id:
            ev.status = "failed"
            ev.error_message = "Missing workspace_id on webhook event"
            await db.commit()
            return

        try:
            inbound_events, status_events = await adapter.parse_inbound(ev.payload)
            for item in inbound_events:
                if item.attachments:
                    item.attachments = await _archive_event_attachments(item.attachments)
                await ingest_canonical_inbound(db, ev.workspace_id, item, trace_id=ev.trace_id)
            for st in status_events:
                await apply_status_update(db, ev.workspace_id, st)
            ev.status = "processed"
            ev.processed_at = utc_now()
            ev.error_message = None
            await db.commit()
        except Exception as exc:
            logger.exception("Failed processing webhook event %s", webhook_event_id)
            ev.status = "failed"
            ev.error_message = str(exc)
            await db.commit()


async def _mark_outbound_failed(db, msg: Message, error_message: str) -> None:
    if not msg.external_message_id:
        msg.external_message_id = f"fail_{msg.id[:16]}"
        await db.commit()
    await apply_status_update(
        db,
        msg.workspace_id,
        CanonicalStatusEvent(
            channel=msg.channel,
            external_message_id=msg.external_message_id,
            status="failed",
            error_message=error_message,
        ),
    )


async def dispatch_outbound_message(ctx: dict[str, Any] | None, message_id: str) -> None:
    """
    Dispatch a queued outbound message through its channel adapter using
    decrypted ChannelAccount credentials, updating status monotonically to
    'sent' or 'failed'.
    """
    factory = get_session_factory()
    async with factory() as db:
        msg = (
            await db.execute(select(Message).where(Message.id == message_id))
        ).scalar_one_or_none()
        if msg is None or msg.is_internal_note or msg.status != "queued":
            return

        adapter = get_adapter(msg.channel)
        if adapter is None:
            await _mark_outbound_failed(db, msg, f"No outbound adapter for channel '{msg.channel}'")
            return

        conv = (
            await db.execute(select(Conversation).where(Conversation.id == msg.conversation_id))
        ).scalar_one_or_none()
        if conv is None:
            await _mark_outbound_failed(db, msg, "Conversation not found")
            return

        account = (
            await db.execute(
                select(ChannelAccount).where(ChannelAccount.id == conv.channel_account_id)
            )
        ).scalar_one_or_none()
        credentials: dict[str, Any] = {}
        if account and account.encrypted_credentials:
            credentials = decrypt_credentials(account.encrypted_credentials)
        credentials.setdefault("channel", msg.channel)

        ident = (
            await db.execute(
                select(ContactIdentity).where(
                    ContactIdentity.contact_id == conv.contact_id,
                    ContactIdentity.channel == msg.channel,
                )
            )
        ).scalars().first()
        recipient = ident.external_id if ident else ""

        metadata = dict(msg.metadata_json or {})
        metadata.setdefault("channel", msg.channel)
        if msg.channel == "email" and conv.subject:
            metadata.setdefault("subject", conv.subject)

        try:
            result = await adapter.send_outbound(
                recipient_external_id=recipient or "local",
                body=msg.body,
                message_type=msg.message_type,
                metadata=metadata,
                credentials=credentials,
            )
        except Exception as exc:
            logger.exception("Outbound dispatch exception for message %s", message_id)
            await _mark_outbound_failed(db, msg, str(exc))
            return

        if result.ok:
            msg.external_message_id = msg.external_message_id or result.external_message_id
            meta = dict(msg.metadata_json or {})
            if result.raw_response:
                meta["provider_response"] = result.raw_response
            msg.metadata_json = meta
            await db.commit()
            await apply_status_update(
                db,
                msg.workspace_id,
                CanonicalStatusEvent(
                    channel=msg.channel,
                    external_message_id=msg.external_message_id,
                    status="sent",
                ),
            )
        else:
            await _mark_outbound_failed(
                db, msg, result.error_message or "Provider rejected outbound message"
            )


def schedule_background_coro(coro) -> None:
    """Schedule async task in-process when Redis/ARQ worker is not configured."""
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)


_JOB_MAP = {
    "process_webhook_event": process_webhook_event,
    "dispatch_outbound_message": dispatch_outbound_message,
}


async def enqueue_job(job_name: str, *args: Any) -> str:
    """
    Enqueue a background job to ARQ when REDIS_URL is configured;
    otherwise run in-process via asyncio.create_task for local dev.
    Returns the dispatch backend ('arq' or 'memory').
    """
    redis_url = get_settings().redis_url
    if redis_url:
        try:
            from arq import create_pool
            from arq.connections import RedisSettings

            pool = await create_pool(RedisSettings.from_dsn(redis_url))
            try:
                await pool.enqueue_job(job_name, *args)
                return "arq"
            finally:
                await pool.aclose()
        except Exception as exc:
            logger.warning("ARQ enqueue failed (%s) — falling back to in-process task", exc)

    fn = _JOB_MAP[job_name]
    schedule_background_coro(fn(None, *args))
    return "memory"


# ARQ WorkerSettings for Docker / production (`arq app.workers.tasks.WorkerSettings`)
class WorkerSettings:
    functions = [process_webhook_event, dispatch_outbound_message]

    @staticmethod
    def redis_settings():
        from arq.connections import RedisSettings

        return RedisSettings.from_dsn(get_settings().redis_url or "redis://localhost:6379/0")
