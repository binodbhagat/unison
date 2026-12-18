from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.models import Contact, ContactIdentity, Conversation, User
from app.db.session import get_db
from app.schemas.canonical import ContactIdentityOut, ContactOut, MergeContactsRequest
from app.services.messaging import merge_contacts

router = APIRouter(prefix="/api/contacts", tags=["contacts"])


@router.get("", response_model=list[ContactOut])
async def list_contacts(
    include_merged: bool = False,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ContactOut]:
    query = select(Contact).where(Contact.workspace_id == user.workspace_id)
    if not include_merged:
        query = query.where(Contact.merged_into_contact_id.is_(None))
    contacts = (await db.execute(query.order_by(Contact.created_at.desc()).limit(200))).scalars().all()

    results: list[ContactOut] = []
    for c in contacts:
        idents = (
            await db.execute(
                select(ContactIdentity).where(ContactIdentity.contact_id == c.id)
            )
        ).scalars().all()
        conv_count = (
            await db.execute(
                select(func.count(Conversation.id)).where(Conversation.contact_id == c.id)
            )
        ).scalar_one()
        results.append(
            ContactOut(
                id=c.id,
                display_name=c.display_name,
                primary_email=c.primary_email,
                primary_phone=c.primary_phone,
                avatar_url=c.avatar_url,
                merged_into_contact_id=c.merged_into_contact_id,
                identities=[
                    ContactIdentityOut(
                        id=i.id,
                        channel=i.channel,
                        external_id=i.external_id,
                        profile_data=i.profile_data or {},
                    )
                    for i in idents
                ],
                conversation_count=conv_count,
            )
        )
    return results


@router.post("/merge")
async def merge_contacts_endpoint(
    body: MergeContactsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        log = await merge_contacts(
            db,
            workspace_id=user.workspace_id,
            source_contact_id=body.source_contact_id,
            target_contact_id=body.target_contact_id,
            merged_by_user_id=user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "merge_log_id": log.id,
        "source_contact_id": log.source_contact_id,
        "target_contact_id": log.target_contact_id,
        "moved_identity_ids": log.moved_identity_ids,
        "moved_conversation_ids": log.moved_conversation_ids,
    }
