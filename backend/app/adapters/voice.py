from datetime import datetime, timezone
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utc_now
from app.db.models import CallLog, Contact, ContactIdentity, Conversation, Message
from app.schemas.canonical import CanonicalInboundEvent
from app.services.event_bus import event_bus, workspace_topic
from app.services.messaging import (
    _get_or_create_channel_account,
    _resolve_contact,
    _resolve_conversation,
    serialize_conversation,
    serialize_message,
)


async def record_call_event(
    db: AsyncSession,
    *,
    workspace_id: str,
    provider_call_sid: str,
    direction: str,
    from_number: str,
    to_number: str,
    status: str = "initiated",
    duration_seconds: int = 0,
    recording_storage_key: str | None = None,
    transcript: str | None = None,
    contact_name: str | None = None,
) -> tuple[CallLog, Message]:
    """
    Upsert a call_logs record and create/update a timeline call_event message.
    Real-time audio never passes through the text queue; only metadata lands here.
    """
    customer_number = from_number if direction == "inbound" else to_number
    ev = CanonicalInboundEvent(
        channel="voice",
        external_account_id="voice-default",
        external_message_id=f"call_{provider_call_sid}",
        sender_external_id=customer_number or "unknown-caller",
        sender_name=contact_name or customer_number or "Voice Caller",
        sender_phone=customer_number if customer_number.startswith("+") else None,
        message_type="call_event",
        body=f"{direction.title()} call · {status} ({duration_seconds}s)",
        created_at=utc_now(),
    )
    account = await _get_or_create_channel_account(db, workspace_id, "voice", "voice-default")
    contact = await _resolve_contact(db, workspace_id, ev)
    conv = await _resolve_conversation(db, workspace_id, contact, account, ev)

    call_log = (
        await db.execute(
            select(CallLog).where(
                CallLog.workspace_id == workspace_id,
                CallLog.provider_call_sid == provider_call_sid,
            )
        )
    ).scalar_one_or_none()

    now = datetime.now(timezone.utc)
    if call_log is None:
        call_log = CallLog(
            workspace_id=workspace_id,
            conversation_id=conv.id,
            provider_call_sid=provider_call_sid,
            direction=direction,
            from_number=from_number,
            to_number=to_number,
            status=status,
            duration_seconds=duration_seconds,
            recording_storage_key=recording_storage_key,
            transcript=transcript,
            started_at=now,
            ended_at=now if status in {"completed", "missed", "failed", "busy"} else None,
        )
        db.add(call_log)
    else:
        call_log.status = status
        if duration_seconds:
            call_log.duration_seconds = duration_seconds
        if recording_storage_key:
            call_log.recording_storage_key = recording_storage_key
        if transcript:
            call_log.transcript = transcript
        if status in {"completed", "missed", "failed", "busy"} and call_log.ended_at is None:
            call_log.ended_at = now

    msg = (
        await db.execute(
            select(Message).where(
                Message.workspace_id == workspace_id,
                Message.channel == "voice",
                Message.external_message_id == f"call_{provider_call_sid}",
            )
        )
    ).scalar_one_or_none()

    summary = f"{direction.title()} call · {status}" + (
        f" ({duration_seconds}s)" if duration_seconds else ""
    )
    meta = {
        "call_sid": provider_call_sid,
        "call_status": status,
        "duration_seconds": duration_seconds,
        "from_number": from_number,
        "to_number": to_number,
        "recording_storage_key": recording_storage_key,
        "transcript": transcript,
    }
    if msg is None:
        msg = Message(
            workspace_id=workspace_id,
            conversation_id=conv.id,
            channel="voice",
            direction="inbound" if direction == "inbound" else "outbound",
            message_type="call_event",
            body=summary,
            attachments=[],
            external_message_id=f"call_{provider_call_sid}",
            status="received" if direction == "inbound" else "sent",
            is_internal_note=False,
            metadata_json=meta,
            created_at=now,
        )
        db.add(msg)
        conv.last_message_at = now
        if direction == "inbound":
            conv.unread_count += 1
        event_type = "message.created"
    else:
        msg.body = summary
        msg.metadata_json = meta
        event_type = "message.status_updated"

    await db.commit()
    await db.refresh(call_log)
    await db.refresh(msg)
    await db.refresh(conv)

    await event_bus.publish(
        workspace_topic(workspace_id),
        {
            "type": event_type,
            "message": serialize_message(msg).model_dump(mode="json"),
            "conversation": serialize_conversation(conv, contact.display_name, summary).model_dump(
                mode="json"
            ),
        },
    )
    return call_log, msg


def serialize_call_log(c: CallLog) -> dict[str, Any]:
    return {
        "id": c.id,
        "conversation_id": c.conversation_id,
        "provider_call_sid": c.provider_call_sid,
        "direction": c.direction,
        "from_number": c.from_number,
        "to_number": c.to_number,
        "status": c.status,
        "duration_seconds": c.duration_seconds,
        "recording_storage_key": c.recording_storage_key,
        "transcript": c.transcript,
        "started_at": c.started_at.isoformat(),
        "ended_at": c.ended_at.isoformat() if c.ended_at else None,
    }


def make_dev_call_sid() -> str:
    return f"CA{uuid.uuid4().hex[:24]}"
