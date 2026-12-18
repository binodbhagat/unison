from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.models import Contact, Conversation, Message, User
from app.db.session import get_db
from app.schemas.canonical import (
    ConversationOut,
    MessageOut,
    SendMessageRequest,
    UpdateConversationRequest,
)
from app.services.event_bus import event_bus, workspace_topic
from app.services.messaging import (
    create_outbound_message,
    serialize_conversation,
    serialize_message,
)
from app.workers.tasks import enqueue_job

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


@router.get("", response_model=list[ConversationOut])
async def list_conversations(
    status_filter: str | None = Query(default=None, alias="status"),
    channel: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ConversationOut]:
    query = (
        select(Conversation, Contact.display_name, Contact.primary_email, Contact.primary_phone)
        .join(Contact, Conversation.contact_id == Contact.id)
        .where(Conversation.workspace_id == user.workspace_id)
    )
    if status_filter:
        query = query.where(Conversation.status == status_filter)
    if channel:
        query = query.where(Conversation.channel == channel)
    rows = (await db.execute(query.order_by(desc(Conversation.last_message_at)).limit(200))).all()

    needle = (q or "").strip().lower()
    results: list[ConversationOut] = []
    for conv, contact_name, primary_email, primary_phone in rows:
        last_msg = (
            await db.execute(
                select(Message.body)
                .where(Message.conversation_id == conv.id)
                .order_by(desc(Message.created_at))
                .limit(1)
            )
        ).scalar_one_or_none()
        if needle:
            hay = " ".join(
                filter(
                    None,
                    [contact_name, primary_email, primary_phone, conv.subject, last_msg],
                )
            ).lower()
            if needle not in hay:
                # Fall back to searching any message body inside this conversation
                matched_msg = (
                    await db.execute(
                        select(Message.id)
                        .where(
                            Message.conversation_id == conv.id,
                            Message.body.ilike(f"%{needle}%"),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if matched_msg is None:
                    continue
        results.append(serialize_conversation(conv, contact_name, (last_msg or "")[:120]))
    return results


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MessageOut]:
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    msgs = (
        await db.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc())
        )
    ).scalars().all()
    return [serialize_message(m) for m in msgs]


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: SendMessageRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        msg, created = await create_outbound_message(
            db,
            workspace_id=user.workspace_id,
            conversation_id=conversation_id,
            author_user_id=user.id,
            body=body.body,
            message_type=body.message_type,
            is_internal_note=body.is_internal_note,
            idempotency_key=body.idempotency_key,
            attachments=[att.model_dump() for att in body.attachments],
            metadata=body.metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if created and not msg.is_internal_note:
        await enqueue_job("dispatch_outbound_message", msg.id)

    return {
        "created": created,
        "duplicate": not created,
        "message": serialize_message(msg).model_dump(mode="json"),
    }


@router.patch("/{conversation_id}", response_model=ConversationOut)
async def update_conversation(
    conversation_id: str,
    body: UpdateConversationRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if body.status is not None:
        conv.status = body.status
    if body.assigned_agent_id is not None:
        conv.assigned_agent_id = body.assigned_agent_id or None
    if body.reset_unread:
        conv.unread_count = 0

    await db.commit()
    await db.refresh(conv)
    contact = (
        await db.execute(select(Contact).where(Contact.id == conv.contact_id))
    ).scalar_one()
    conv_out = serialize_conversation(conv, contact.display_name)
    await event_bus.publish(
        workspace_topic(user.workspace_id),
        {"type": "conversation.updated", "conversation": conv_out.model_dump(mode="json")},
    )
    return conv_out
