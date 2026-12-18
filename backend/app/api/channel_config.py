from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.config import get_settings
from app.db.models import ChannelAccount, User
from app.db.session import get_db
from app.services.security import decrypt_credentials, encrypt_credentials

router = APIRouter(prefix="/api/channels", tags=["channels"])

CHANNEL_SCHEMAS: dict[str, dict[str, Any]] = {
    "webchat": {
        "label": "Website Chat",
        "webhook_path": None,
        "required_keys": [],
        "steps": [
            "Copy the embed script tag below and paste it before </body> on your website.",
            "Customize the greeting or open /widget-demo to test live two-way chat immediately.",
        ],
        "fields": [
            {"key": "widget_title", "label": "Widget Title", "type": "text", "placeholder": "Unison Support"},
            {"key": "welcome_message", "label": "Welcome Message", "type": "text", "placeholder": "Hi! How can we help?"},
            {"key": "allowed_origin", "label": "Allowed Website Origin", "type": "text", "placeholder": "https://yoursite.com"},
        ],
    },
    "email": {
        "label": "Email",
        "webhook_path": "/webhooks/email",
        "required_keys": ["smtp_host", "from_email"],
        "steps": [
            "For Gmail/Google Workspace, enable 2FA and generate an App Password (or use SMTP relay like Resend/SES/Postmark).",
            "Enter your outbound SMTP details below and optional inbound IMAP settings to poll replies automatically.",
            "If using an inbound parse webhook (SendGrid/Postmark/Mailgun), point it to the Webhook URL below.",
        ],
        "fields": [
            {"key": "from_email", "label": "From Email Address", "type": "text", "placeholder": "support@yourdomain.com"},
            {"key": "smtp_host", "label": "SMTP Host", "type": "text", "placeholder": "smtp.gmail.com"},
            {"key": "smtp_port", "label": "SMTP Port", "type": "number", "placeholder": "587"},
            {"key": "smtp_username", "label": "SMTP Username", "type": "text", "placeholder": "support@yourdomain.com"},
            {"key": "smtp_password", "label": "SMTP Password / App Password", "type": "password", "placeholder": "••••••••"},
            {"key": "imap_host", "label": "IMAP Host (optional inbound)", "type": "text", "placeholder": "imap.gmail.com"},
            {"key": "imap_username", "label": "IMAP Username", "type": "text", "placeholder": "support@yourdomain.com"},
            {"key": "imap_password", "label": "IMAP Password", "type": "password", "placeholder": "••••••••"},
        ],
    },
    "whatsapp": {
        "label": "WhatsApp",
        "webhook_path": "/webhooks/whatsapp",
        "required_keys": ["phone_number_id", "access_token"],
        "steps": [
            "Open Meta Developers (developers.facebook.com) → Create Business App → Add WhatsApp product.",
            "Copy your Phone Number ID and permanent System User Access Token (paste below).",
            "Under WhatsApp → Configuration → Webhook, paste the Callback URL and Verify Token shown here, then subscribe to 'messages'.",
        ],
        "fields": [
            {"key": "phone_number_id", "label": "Phone Number ID", "type": "text", "placeholder": "123456789012345"},
            {"key": "waba_id", "label": "WhatsApp Business Account ID", "type": "text", "placeholder": "987654321098765"},
            {"key": "access_token", "label": "Permanent Access Token", "type": "password", "placeholder": "EAAG..."},
            {"key": "app_secret", "label": "Meta App Secret (HMAC)", "type": "password", "placeholder": "••••••••"},
        ],
    },
    "instagram": {
        "label": "Instagram DMs",
        "webhook_path": "/webhooks/instagram",
        "required_keys": ["page_id", "access_token"],
        "steps": [
            "Link your Instagram Professional/Business account to a Facebook Page in Meta Business Suite.",
            "In your Meta App, add Messenger / Instagram Messaging and request 'instagram_manage_messages' permission.",
            "Set the Webhook Callback URL + Verify Token below and subscribe to 'messages'.",
        ],
        "fields": [
            {"key": "page_id", "label": "Instagram Account / Page ID", "type": "text", "placeholder": "17841400000000000"},
            {"key": "access_token", "label": "Page / IG Access Token", "type": "password", "placeholder": "EAAG..."},
            {"key": "app_secret", "label": "Meta App Secret (HMAC)", "type": "password", "placeholder": "••••••••"},
        ],
    },
    "messenger": {
        "label": "Messenger",
        "webhook_path": "/webhooks/messenger",
        "required_keys": ["page_id", "access_token"],
        "steps": [
            "In your Meta App, add the Messenger product and link your Facebook Page.",
            "Generate a Page Access Token and paste it with your Page ID below.",
            "Configure the Webhook Callback URL + Verify Token below and subscribe to 'messages' & 'messaging_postbacks'.",
        ],
        "fields": [
            {"key": "page_id", "label": "Facebook Page ID", "type": "text", "placeholder": "102938475610293"},
            {"key": "access_token", "label": "Page Access Token", "type": "password", "placeholder": "EAAG..."},
            {"key": "app_secret", "label": "Meta App Secret (HMAC)", "type": "password", "placeholder": "••••••••"},
        ],
    },
    "voice": {
        "label": "Voice (WebRTC)",
        "webhook_path": "/webhooks/voice",
        "required_keys": ["account_sid", "auth_token", "phone_number"],
        "steps": [
            "Create a Twilio (or Telnyx) account and buy a voice-capable phone number.",
            "Copy your Account SID, Auth Token, and phone number below.",
            "For live browser calling, also create an API Key SID/Secret and a TwiML App pointing to your Voice webhook URL.",
        ],
        "fields": [
            {"key": "account_sid", "label": "Account SID", "type": "text", "placeholder": "ACxxxxxxxx..."},
            {"key": "auth_token", "label": "Auth Token", "type": "password", "placeholder": "••••••••"},
            {"key": "phone_number", "label": "Phone Number (E.164)", "type": "text", "placeholder": "+15551234567"},
            {"key": "api_key_sid", "label": "API Key SID (WebRTC)", "type": "text", "placeholder": "SKxxxxxxxx..."},
            {"key": "api_key_secret", "label": "API Key Secret (WebRTC)", "type": "password", "placeholder": "••••••••"},
            {"key": "twiml_app_sid", "label": "TwiML App SID", "type": "text", "placeholder": "APxxxxxxxx..."},
        ],
    },
    "tiktok": {
        "label": "TikTok",
        "webhook_path": "/webhooks/tiktok",
        "required_keys": ["business_id", "access_token"],
        "steps": [
            "Apply for TikTok Business Messaging API access (or connect an approved TikTok BSP partner).",
            "Do NOT use unofficial scrapers or browser automation — those risk permanent account bans.",
            "Once approved, enter your Business ID, Access Token, and Webhook Secret below.",
        ],
        "fields": [
            {"key": "business_id", "label": "TikTok Business ID", "type": "text", "placeholder": "7200000000000000000"},
            {"key": "access_token", "label": "Official API / BSP Access Token", "type": "password", "placeholder": "••••••••"},
            {"key": "client_key", "label": "Client Key", "type": "text", "placeholder": "aw..."},
            {"key": "webhook_secret", "label": "Webhook Signing Secret", "type": "password", "placeholder": "••••••••"},
        ],
    },
}


class SaveChannelConfigRequest(BaseModel):
    external_account_id: str | None = Field(default=None, max_length=255)
    name: str | None = Field(default=None, max_length=200)
    is_active: bool = True
    credentials: dict[str, Any] = Field(default_factory=dict)


def _require_admin(user: User) -> None:
    if user.role not in {"owner", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin or owner role required to configure channels",
        )


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "••••••"
    return f"{value[:2]}••••••{value[-4:]}"


def _env_defaults_present(channel: str) -> bool:
    s = get_settings()
    if channel == "webchat":
        return True
    if channel == "email":
        return bool(s.smtp_host or s.imap_host)
    if channel == "whatsapp":
        return bool(s.whatsapp_access_token and s.whatsapp_phone_number_id)
    if channel == "instagram":
        return bool(s.instagram_access_token)
    if channel == "messenger":
        return bool(s.messenger_page_access_token)
    if channel == "voice":
        return bool(s.twilio_account_sid and s.twilio_auth_token)
    if channel == "tiktok":
        return bool(s.tiktok_access_token)
    return False


def _account_is_configured(channel: str, creds: dict[str, Any]) -> bool:
    if channel == "webchat":
        return True
    schema = CHANNEL_SCHEMAS.get(channel)
    if schema is None:
        return False
    required = schema["required_keys"]
    return bool(required) and all(bool(creds.get(k)) for k in required)


@router.get("/config")
async def get_channels_config(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Return configuration schemas, webhook URLs, and masked saved values for all 7 channels."""
    _require_admin(user)
    s = get_settings()
    base_url = str(request.base_url).rstrip("/")

    accounts = (
        await db.execute(select(ChannelAccount).where(ChannelAccount.workspace_id == user.workspace_id))
    ).scalars().all()
    by_channel: dict[str, ChannelAccount] = {}
    for acct in accounts:
        # Prefer active accounts with saved encrypted credentials
        existing = by_channel.get(acct.channel)
        if existing is None or (acct.encrypted_credentials and not existing.encrypted_credentials):
            by_channel[acct.channel] = acct

    out: list[dict[str, Any]] = []
    for channel, schema in CHANNEL_SCHEMAS.items():
        acct = by_channel.get(channel)
        creds = decrypt_credentials(acct.encrypted_credentials) if (acct and acct.encrypted_credentials) else {}
        masked_values: dict[str, Any] = {}
        saved_secrets: list[str] = []
        for field in schema["fields"]:
            k = field["key"]
            val = creds.get(k)
            if val is None or val == "":
                masked_values[k] = ""
            elif field["type"] == "password":
                masked_values[k] = ""
                saved_secrets.append(k)
                masked_values[f"{k}__hint"] = _mask_secret(str(val))
            else:
                masked_values[k] = str(val)

        db_ok = _account_is_configured(channel, creds)
        env_ok = _env_defaults_present(channel)
        if channel == "webchat" or ((db_ok or env_ok) and (acct is None or acct.is_active)):
            ch_status = "live"
        elif channel == "tiktok":
            ch_status = "awaiting_approval"
        else:
            ch_status = "sandbox"

        out.append(
            {
                "channel": channel,
                "label": schema["label"],
                "status": ch_status,
                "is_active": acct.is_active if acct else True,
                "external_account_id": acct.external_account_id if acct else f"{channel}-default",
                "webhook_url": f"{base_url}{schema['webhook_path']}" if schema["webhook_path"] else None,
                "verify_token": s.webhook_verify_token if channel in {"whatsapp", "instagram", "messenger"} else None,
                "embed_script": f'<script src="{base_url}/static/widget/socify-widget.js"></script>' if channel == "webchat" else None,
                "steps": schema["steps"],
                "fields": schema["fields"],
                "values": masked_values,
                "saved_secrets": saved_secrets,
            }
        )
    return out


@router.put("/{channel}/config")
async def save_channel_config(
    channel: str,
    body: SaveChannelConfigRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Encrypt and store channel credentials in ChannelAccount (preserves blank password fields)."""
    _require_admin(user)
    if channel not in CHANNEL_SCHEMAS:
        raise HTTPException(status_code=404, detail=f"Unknown channel '{channel}'")

    schema = CHANNEL_SCHEMAS[channel]
    secret_keys = {f["key"] for f in schema["fields"] if f["type"] == "password"}
    allowed_keys = {f["key"] for f in schema["fields"]}

    acct = (
        await db.execute(
            select(ChannelAccount)
            .where(
                ChannelAccount.workspace_id == user.workspace_id,
                ChannelAccount.channel == channel,
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    existing_creds = (
        decrypt_credentials(acct.encrypted_credentials)
        if (acct and acct.encrypted_credentials)
        else {}
    )
    merged: dict[str, Any] = {k: v for k, v in existing_creds.items() if k in allowed_keys}
    for k, v in body.credentials.items():
        if k not in allowed_keys:
            continue
        if k in secret_keys and (v is None or str(v).strip() == ""):
            # Keep existing saved secret when admin leaves password input blank
            continue
        if v is None or str(v).strip() == "":
            merged.pop(k, None)
        else:
            merged[k] = str(v).strip()

    # Use natural external ID when provided by channel credentials (enables tenant webhook routing)
    ext_id = (
        body.external_account_id
        or merged.get("phone_number_id")
        or merged.get("page_id")
        or merged.get("business_id")
        or merged.get("from_email")
        or merged.get("phone_number")
        or (acct.external_account_id if acct else f"{channel}-default")
    )

    if acct is None:
        acct = ChannelAccount(
            workspace_id=user.workspace_id,
            channel=channel,
            external_account_id=str(ext_id),
            name=body.name or schema["label"],
            encrypted_credentials=encrypt_credentials(merged),
            is_active=body.is_active,
        )
        db.add(acct)
    else:
        acct.external_account_id = str(ext_id)
        if body.name:
            acct.name = body.name
        acct.encrypted_credentials = encrypt_credentials(merged)
        acct.is_active = body.is_active

    await db.commit()
    await db.refresh(acct)

    configured = _account_is_configured(channel, merged) or _env_defaults_present(channel)
    ch_status = (
        "live"
        if (channel == "webchat" or (configured and acct.is_active))
        else ("awaiting_approval" if channel == "tiktok" else "sandbox")
    )
    return {
        "ok": True,
        "channel": channel,
        "external_account_id": acct.external_account_id,
        "status": ch_status,
        "is_active": acct.is_active,
        "saved_fields": sorted(merged.keys()),
    }


@router.post("/{channel}/test")
async def test_channel_config(
    channel: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Validate completeness of saved channel credentials without exposing secrets."""
    _require_admin(user)
    if channel not in CHANNEL_SCHEMAS:
        raise HTTPException(status_code=404, detail=f"Unknown channel '{channel}'")
    if channel == "webchat":
        return {"ok": True, "message": "Website Chat widget is ready and serving live."}

    acct = (
        await db.execute(
            select(ChannelAccount)
            .where(
                ChannelAccount.workspace_id == user.workspace_id,
                ChannelAccount.channel == channel,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    creds = decrypt_credentials(acct.encrypted_credentials) if (acct and acct.encrypted_credentials) else {}
    required = CHANNEL_SCHEMAS[channel]["required_keys"]
    missing = [k for k in required if not creds.get(k)]
    if missing and not _env_defaults_present(channel):
        return {
            "ok": False,
            "missing": missing,
            "message": f"Missing required field(s): {', '.join(missing)}",
        }
    return {
        "ok": True,
        "missing": [],
        "message": f"{CHANNEL_SCHEMAS[channel]['label']} configuration looks complete and encrypted at rest.",
    }
