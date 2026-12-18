from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utc_now
from app.db.models import (
    ChannelAccount,
    Contact,
    ContactIdentity,
    ContactMergeLog,
    Conversation,
    Message,
)
from app.schemas.canonical import (
    STATUS_RANK,
    CanonicalInboundEvent,
    CanonicalStatusEvent,
    ConversationOut,
    MessageOut,
)
from app.services.event_bus import event_bus, widget_topic, workspace_topic

WINDOW_HOURS = 24


def is_window_open(channel: str, last_inbound_at: datetime | None) -> bool:
    if channel not in {"whatsapp", "instagram", "messenger"}:
        return True
    if last_inbound_at is None:
        return False
    ts = last_inbound_at if last_inbound_at.tzinfo else last_inbound_at.replace(tzinfo=timezone.utc)
    return (utc_now() - ts) < timedelta(hours=WINDOW_HOURS)


def serialize_message(msg: Message) -> MessageOut:
    return MessageOut(
        id=msg.id,
        conversation_id=msg.conversation_id,
        channel=msg.channel,
        direction=msg.direction,
        message_type=msg.message_type,
        body=msg.body,
        attachments=msg.attachments or [],
        external_message_id=msg.external_message_id,
        status=msg.status,
        is_internal_note=msg.is_internal_note,
        metadata=msg.metadata_json or {},
        sent_at=msg.sent_at,
        delivered_at=msg.delivered_at,
        read_at=msg.read_at,
        failed_at=msg.failed_at,
        created_at=msg.created_at,
    )


def serialize_conversation(
    conv: Conversation, contact_name: str, last_message_preview: str = ""
) -> ConversationOut:
    return ConversationOut(
        id=conv.id,
        contact_id=conv.contact_id,
        contact_name=contact_name,
        channel_account_id=conv.channel_account_id,
        channel=conv.channel,
        external_thread_id=conv.external_thread_id,
        subject=conv.subject,
        status=conv.status,
        assigned_agent_id=conv.assigned_agent_id,
        last_inbound_at=conv.last_inbound_at,
        last_message_at=conv.last_message_at,
        unread_count=conv.unread_count,
        window_open=is_window_open(conv.channel, conv.last_inbound_at),
        last_message_preview=last_message_preview,
    )


async def _get_or_create_channel_account(
    db: AsyncSession, workspace_id: str, channel: str, external_account_id: str | None
) -> ChannelAccount:
    query = select(ChannelAccount).where(
        ChannelAccount.workspace_id == workspace_id,
        ChannelAccount.channel == channel,
    )
    if external_account_id:
        query = query.where(ChannelAccount.external_account_id == external_account_id)
    account = (await db.execute(query.limit(1))).scalar_one_or_none()
    if account is None:
        account = ChannelAccount(
            workspace_id=workspace_id,
            channel=channel,
            external_account_id=external_account_id or f"{channel}-default",
            name=f"{channel.title()} Channel",
            is_active=True,
        )
        db.add(account)
        await db.flush()
    return account


async def _resolve_contact(
    db: AsyncSession, workspace_id: str, event: CanonicalInboundEvent
) -> Contact:
    identity = (
        await db.execute(
            select(ContactIdentity).where(
                ContactIdentity.workspace_id == workspace_id,
                ContactIdentity.channel == event.channel,
                ContactIdentity.external_id == event.sender_external_id,
            )
        )
    ).scalar_one_or_none()

    if identity is not None:
        contact = (
            await db.execute(select(Contact).where(Contact.id == identity.contact_id))
        ).scalar_one()
        # Follow soft-merge chain safely if present
        while contact.merged_into_contact_id:
            nxt = (
                await db.execute(
                    select(Contact).where(Contact.id == contact.merged_into_contact_id)
                )
            ).scalar_one_or_none()
            if nxt is None:
                break
            contact = nxt
        if event.sender_name and contact.display_name == "Unknown Contact":
            contact.display_name = event.sender_name
        return contact

    contact = Contact(
        workspace_id=workspace_id,
        display_name=event.sender_name or event.sender_external_id or "Unknown Contact",
        primary_email=event.sender_email,
        primary_phone=event.sender_phone,
    )
    db.add(contact)
    await db.flush()

    db.add(
        ContactIdentity(
            workspace_id=workspace_id,
            contact_id=contact.id,
            channel=event.channel,
            external_id=event.sender_external_id,
            profile_data={"name": event.sender_name} if event.sender_name else {},
        )
    )
    await db.flush()
    return contact


async def _resolve_conversation(
    db: AsyncSession,
    workspace_id: str,
    contact: Contact,
    channel_account: ChannelAccount,
    event: CanonicalInboundEvent,
) -> Conversation:
    conv: Conversation | None = None
    if event.external_thread_id:
        conv = (
            await db.execute(
                select(Conversation).where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.channel_account_id == channel_account.id,
                    Conversation.external_thread_id == event.external_thread_id,
                )
            )
        ).scalar_one_or_none()

    if conv is None:
        conv = (
            await db.execute(
                select(Conversation)
                .where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.contact_id == contact.id,
                    Conversation.channel_account_id == channel_account.id,
                )
                .order_by(desc(Conversation.last_message_at))
                .limit(1)
            )
        ).scalar_one_or_none()

    now = event.created_at or utc_now()
    if conv is None:
        conv = Conversation(
            workspace_id=workspace_id,
            contact_id=contact.id,
            channel_account_id=channel_account.id,
            channel=event.channel,
            external_thread_id=event.external_thread_id,
            subject=event.subject,
            status="open",
            last_inbound_at=now,
            last_message_at=now,
            unread_count=0,
        )
        db.add(conv)
        await db.flush()
    return conv


async def ingest_canonical_inbound(
    db: AsyncSession, workspace_id: str, event: CanonicalInboundEvent, trace_id: str = ""
) -> tuple[Message | None, bool]:
    """
    Idempotently ingest a canonical inbound event.
    Returns (message, created). Duplicate (workspace_id, channel, external_message_id)
    returns (existing_message, False).
    """
    if event.external_message_id:
        existing = (
            await db.execute(
                select(Message).where(
                    Message.workspace_id == workspace_id,
                    Message.channel == event.channel,
                    Message.external_message_id == event.external_message_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    channel_account = await _get_or_create_channel_account(
        db, workspace_id, event.channel, event.external_account_id
    )
    contact = await _resolve_contact(db, workspace_id, event)
    conv = await _resolve_conversation(db, workspace_id, contact, channel_account, event)

    now = event.created_at or utc_now()
    metadata = dict(event.metadata or {})
    if trace_id:
        metadata.setdefault("trace_id", trace_id)

    msg = Message(
        workspace_id=workspace_id,
        conversation_id=conv.id,
        channel=event.channel,
        direction="inbound",
        message_type=event.message_type,
        body=event.body,
        attachments=[att.model_dump() for att in event.attachments],
        external_message_id=event.external_message_id,
        status="received",
        is_internal_note=False,
        metadata_json=metadata,
        created_at=now,
    )
    db.add(msg)

    # Re-open closed conversation on new inbound message
    if conv.status == "closed":
        conv.status = "open"
    conv.last_inbound_at = now
    conv.last_message_at = now
    conv.unread_count += 1

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if event.external_message_id:
            existing = (
                await db.execute(
                    select(Message).where(
                        Message.workspace_id == workspace_id,
                        Message.channel == event.channel,
                        Message.external_message_id == event.external_message_id,
                    )
                )
            ).scalar_one_or_none()
            return existing, False
        raise

    await db.refresh(msg)
    await db.refresh(conv)

    msg_out = serialize_message(msg).model_dump(mode="json")
    conv_out = serialize_conversation(conv, contact.display_name, msg.body[:120]).model_dump(
        mode="json"
    )
    await event_bus.publish(
        workspace_topic(workspace_id),
        {"type": "message.created", "message": msg_out, "conversation": conv_out},
    )
    return msg, True


async def apply_status_update(
    db: AsyncSession, workspace_id: str, status_event: CanonicalStatusEvent
) -> Message | None:
    """Apply delivery/read receipt monotonically (out-of-order lower rank ignored)."""
    msg = (
        await db.execute(
            select(Message).where(
                Message.workspace_id == workspace_id,
                Message.channel == status_event.channel,
                Message.external_message_id == status_event.external_message_id,
            )
        )
    ).scalar_one_or_none()
    if msg is None:
        return None

    now = status_event.timestamp or utc_now()
    changed = False

    if status_event.status == "failed":
        if msg.status != "read":
            msg.status = "failed"
            msg.failed_at = msg.failed_at or now
            meta = dict(msg.metadata_json or {})
            if status_event.error_message:
                meta["error_message"] = status_event.error_message
            msg.metadata_json = meta
            changed = True
    else:
        current_rank = STATUS_RANK.get(msg.status, -1)
        new_rank = STATUS_RANK.get(status_event.status, -1)
        if status_event.status == "sent" and msg.sent_at is None:
            msg.sent_at = now
            changed = True
        elif status_event.status == "delivered" and msg.delivered_at is None:
            msg.delivered_at = now
            changed = True
        elif status_event.status == "read" and msg.read_at is None:
            msg.read_at = now
            changed = True

        if new_rank > current_rank:
            msg.status = status_event.status
            changed = True

    if changed:
        await db.commit()
        await db.refresh(msg)
        await event_bus.publish(
            workspace_topic(workspace_id),
            {"type": "message.status_updated", "message": serialize_message(msg).model_dump(mode="json")},
        )
    return msg


async def create_outbound_message(
    db: AsyncSession,
    *,
    workspace_id: str,
    conversation_id: str,
    author_user_id: str | None,
    body: str,
    message_type: str = "text",
    is_internal_note: bool = False,
    idempotency_key: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[Message, bool]:
    """Create outbound message or internal note with client idempotency_key protection."""
    if idempotency_key:
        existing = (
            await db.execute(
                select(Message).where(
                    Message.workspace_id == workspace_id,
                    Message.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise ValueError("Conversation not found")

    if not is_internal_note and not is_window_open(conv.channel, conv.last_inbound_at):
        is_template = (metadata or {}).get("template_name") is not None
        if not is_template:
            raise PermissionError(
                f"24-hour customer service window expired for {conv.channel}. Use an approved template."
            )

    now = utc_now()
    msg = Message(
        workspace_id=workspace_id,
        conversation_id=conv.id,
        channel=conv.channel,
        direction="outbound",
        message_type=message_type,
        body=body,
        attachments=list(attachments or []),
        idempotency_key=idempotency_key,
        status="sent" if is_internal_note else "queued",
        sent_at=now if is_internal_note else None,
        is_internal_note=is_internal_note,
        author_user_id=author_user_id,
        metadata_json=dict(metadata or {}),
        created_at=now,
    )
    db.add(msg)
    conv.last_message_at = now
    await db.commit()
    await db.refresh(msg)
    await db.refresh(conv)

    contact = (
        await db.execute(select(Contact).where(Contact.id == conv.contact_id))
    ).scalar_one()
    msg_out = serialize_message(msg).model_dump(mode="json")
    await event_bus.publish(
        workspace_topic(workspace_id),
        {
            "type": "message.created",
            "message": msg_out,
            "conversation": serialize_conversation(conv, contact.display_name, body[:120]).model_dump(
                mode="json"
            ),
        },
    )
    if conv.channel == "webchat" and not is_internal_note:
        await event_bus.publish(
            widget_topic(conv.id),
            {"type": "message.created", "message": msg_out},
        )
    return msg, True


async def merge_contacts(
    db: AsyncSession,
    *,
    workspace_id: str,
    source_contact_id: str,
    target_contact_id: str,
    merged_by_user_id: str | None = None,
) -> ContactMergeLog:
    """
    Transactionally soft-merge source contact into target contact.
    Invariant: each conversation keeps its original channel & channel_account_id.
    """
    if source_contact_id == target_contact_id:
        raise ValueError("Cannot merge a contact into itself")

    source = (
        await db.execute(
            select(Contact).where(
                Contact.id == source_contact_id, Contact.workspace_id == workspace_id
            )
        )
    ).scalar_one_or_none()
    target = (
        await db.execute(
            select(Contact).where(
                Contact.id == target_contact_id, Contact.workspace_id == workspace_id
            )
        )
    ).scalar_one_or_none()
    if source is None or target is None:
        raise ValueError("Contact not found")
    if source.merged_into_contact_id is not None:
        raise ValueError("Source contact has already been merged")
    if target.merged_into_contact_id is not None:
        raise ValueError("Target contact has already been merged")

    identities = (
        await db.execute(
            select(ContactIdentity).where(ContactIdentity.contact_id == source.id)
        )
    ).scalars().all()
    moved_identity_ids = [i.id for i in identities]
    for ident in identities:
        ident.contact_id = target.id

    conversations = (
        await db.execute(
            select(Conversation).where(Conversation.contact_id == source.id)
        )
    ).scalars().all()
    moved_conversation_ids = [c.id for c in conversations]
    for conv in conversations:
        conv.contact_id = target.id

    # Fill missing profile attributes on target
    if not target.primary_email and source.primary_email:
        target.primary_email = source.primary_email
    if not target.primary_phone and source.primary_phone:
        target.primary_phone = source.primary_phone
    if not target.avatar_url and source.avatar_url:
        target.avatar_url = source.avatar_url

    source.merged_into_contact_id = target.id

    log = ContactMergeLog(
        workspace_id=workspace_id,
        source_contact_id=source.id,
        target_contact_id=target.id,
        merged_by_user_id=merged_by_user_id,
        moved_identity_ids=moved_identity_ids,
        moved_conversation_ids=moved_conversation_ids,
    )
    db.add(log)
    await db.commit()
    await db.refresh(log)

    await event_bus.publish(
        workspace_topic(workspace_id),
        {
            "type": "contact.merged",
            "source_contact_id": source.id,
            "target_contact_id": target.id,
            "moved_conversation_ids": moved_conversation_ids,
        },
    )
    return log
