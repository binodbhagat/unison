from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import CannedReply, ChannelAccount, User, Workspace
from app.services.security import hash_password


async def seed_default_workspace(db: AsyncSession) -> Workspace:
    settings = get_settings()

    ws = (
        await db.execute(select(Workspace).where(Workspace.slug == settings.default_workspace_slug))
    ).scalar_one_or_none()
    if ws is None:
        ws = Workspace(
            name=settings.default_workspace_name,
            slug=settings.default_workspace_slug,
        )
        db.add(ws)
        await db.flush()

    admin = (
        await db.execute(select(User).where(User.email == settings.default_admin_email))
    ).scalar_one_or_none()
    if admin is None:
        admin = User(
            workspace_id=ws.id,
            email=settings.default_admin_email,
            full_name="SOCIFY Admin",
            password_hash=hash_password(settings.default_admin_password),
            role="owner",
            is_active=True,
        )
        db.add(admin)

    default_channels = [
        ("simulator", "sim-default", "Channel Simulator"),
        ("webchat", "webchat-default", "Website Chat Widget"),
        ("whatsapp", "wa-sandbox", "WhatsApp Sandbox"),
        ("email", "email-default", "Support Email"),
        ("instagram", "ig-sandbox", "Instagram DMs"),
        ("messenger", "fb-sandbox", "Facebook Messenger"),
    ]
    for channel, ext_id, name in default_channels:
        existing = (
            await db.execute(
                select(ChannelAccount).where(
                    ChannelAccount.workspace_id == ws.id,
                    ChannelAccount.channel == channel,
                    ChannelAccount.external_account_id == ext_id,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                ChannelAccount(
                    workspace_id=ws.id,
                    channel=channel,
                    external_account_id=ext_id,
                    name=name,
                    is_active=True,
                )
            )

    starter_replies = [
        ("greeting", "Friendly Greeting", "Hi! Thanks for reaching out to SOCIFY. How can we help you today?"),
        ("hours", "Business Hours", "Our support team is available Monday–Friday, 9:00 AM to 6:00 PM."),
        ("thanks", "Wrap-up Thanks", "Glad we could help! Reply anytime if you have more questions."),
    ]
    for shortcode, title, body in starter_replies:
        existing_cr = (
            await db.execute(
                select(CannedReply).where(
                    CannedReply.workspace_id == ws.id,
                    CannedReply.shortcode == shortcode,
                )
            )
        ).scalar_one_or_none()
        if existing_cr is None:
            db.add(CannedReply(workspace_id=ws.id, shortcode=shortcode, title=title, body=body))

    await db.commit()
    await db.refresh(ws)
    return ws
