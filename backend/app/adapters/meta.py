from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import httpx

from app.adapters.base import ProviderSendResult
from app.config import get_settings
from app.schemas.canonical import (
    AttachmentSchema,
    CanonicalInboundEvent,
    CanonicalStatusEvent,
)
from app.services.security import verify_hmac_sha256


class MetaAdapter:
    """
    Shared Meta webhook & Graph API adapter for:
      - WhatsApp Business Platform (Cloud API)
      - Instagram DMs (object == 'instagram')
      - Facebook Messenger (object == 'page')
    """

    channel = "meta"

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = get_settings().meta_app_secret
        sig = headers.get("x-hub-signature-256") or headers.get("X-Hub-Signature-256")
        if not secret:
            return False
        return verify_hmac_sha256(secret, raw_body, sig)

    async def parse_inbound(
        self, payload: dict[str, Any]
    ) -> tuple[list[CanonicalInboundEvent], list[CanonicalStatusEvent]]:
        inbound: list[CanonicalInboundEvent] = []
        statuses: list[CanonicalStatusEvent] = []

        obj = payload.get("object", "")
        for entry in payload.get("entry", []):
            # --- WhatsApp Cloud API ---
            if obj == "whatsapp_business_account":
                for change in entry.get("changes", []):
                    value = change.get("value", {})
                    phone_number_id = value.get("metadata", {}).get("phone_number_id")
                    contacts_map = {
                        c.get("wa_id"): c.get("profile", {}).get("name")
                        for c in value.get("contacts", [])
                    }
                    for msg in value.get("messages", []):
                        sender = msg.get("from", "")
                        msg_type = msg.get("type", "text")
                        body = msg.get("text", {}).get("body", "") if msg_type == "text" else ""
                        attachments: list[AttachmentSchema] = []
                        if msg_type in {"image", "audio", "video", "document"}:
                            media = msg.get(msg_type) or {}
                            body = media.get("caption", "") or f"[{msg_type}]"
                            attachments.append(
                                AttachmentSchema(
                                    storage_key=media.get("id"),
                                    mime_type=media.get("mime_type", "application/octet-stream"),
                                    filename=media.get("filename") or f"wa_{msg_type}",
                                )
                            )
                        ts = msg.get("timestamp")
                        created_at = (
                            datetime.fromtimestamp(int(ts), tz=timezone.utc)
                            if ts
                            else datetime.now(timezone.utc)
                        )
                        inbound.append(
                            CanonicalInboundEvent(
                                channel="whatsapp",
                                external_account_id=phone_number_id,
                                external_message_id=msg.get("id"),
                                sender_external_id=sender,
                                sender_name=contacts_map.get(sender),
                                sender_phone=(
                                    f"+{sender}" if sender and not sender.startswith("+") else sender
                                ),
                                message_type=msg_type,
                                body=body,
                                attachments=attachments,
                                metadata={"raw_event_type": "messages", "wa_type": msg_type},
                                created_at=created_at,
                            )
                        )
                    for st in value.get("statuses", []):
                        status_val = st.get("status")
                        if status_val in {"sent", "delivered", "read", "failed"}:
                            errors = st.get("errors", [])
                            statuses.append(
                                CanonicalStatusEvent(
                                    channel="whatsapp",
                                    external_message_id=st.get("id", ""),
                                    status=status_val,
                                    error_message=errors[0].get("title") if errors else None,
                                    timestamp=datetime.now(timezone.utc),
                                )
                            )

            # --- Instagram DMs & Facebook Messenger ---
            elif obj in {"instagram", "page"}:
                channel_name = "instagram" if obj == "instagram" else "messenger"
                page_id = str(entry.get("id", ""))
                for event in entry.get("messaging", []):
                    if event.get("message"):
                        msg = event["message"]
                        if msg.get("is_echo"):
                            continue
                        sender_id = str(event.get("sender", {}).get("id", ""))
                        ts_ms = event.get("timestamp")
                        created_at = (
                            datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc)
                            if ts_ms
                            else datetime.now(timezone.utc)
                        )
                        attachments = [
                            AttachmentSchema(
                                url=a.get("payload", {}).get("url"),
                                mime_type=a.get("type", "file"),
                                filename=f"{channel_name}_{a.get('type', 'file')}",
                            )
                            for a in msg.get("attachments", [])
                        ]
                        inbound.append(
                            CanonicalInboundEvent(
                                channel=channel_name,
                                external_account_id=page_id or None,
                                external_message_id=msg.get("mid"),
                                sender_external_id=sender_id,
                                sender_name=f"{channel_name.title()} User {sender_id[-4:]}"
                                if sender_id
                                else None,
                                message_type="image" if attachments else "text",
                                body=msg.get("text", "") or ("[attachment]" if attachments else ""),
                                attachments=attachments,
                                metadata={
                                    "raw_event_type": "messaging",
                                    "reply_to": (msg.get("reply_to") or {}).get("mid"),
                                },
                                created_at=created_at,
                            )
                        )
                    elif event.get("read"):
                        # Messenger/IG read watermark receipt
                        pass

        return inbound, statuses

    async def send_outbound(
        self,
        *,
        recipient_external_id: str,
        body: str,
        message_type: str,
        metadata: dict[str, Any],
        credentials: dict[str, Any],
    ) -> ProviderSendResult:
        settings = get_settings()
        target_channel = credentials.get("channel") or metadata.get("channel") or "whatsapp"
        base = settings.meta_graph_base_url.rstrip("/")

        if target_channel == "whatsapp":
            token = credentials.get("access_token") or settings.whatsapp_access_token
            phone_id = credentials.get("phone_number_id") or settings.whatsapp_phone_number_id
            if not token or not phone_id:
                return ProviderSendResult(
                    ok=True,
                    external_message_id=f"wamid.dev_{recipient_external_id}",
                    raw_response={"simulated_meta": True, "channel": "whatsapp"},
                )
            payload: dict[str, Any] = {
                "messaging_product": "whatsapp",
                "to": recipient_external_id,
            }
            if metadata.get("template_name"):
                payload["type"] = "template"
                payload["template"] = {
                    "name": metadata["template_name"],
                    "language": {"code": metadata.get("template_language", "en_US")},
                }
            else:
                payload["type"] = "text"
                payload["text"] = {"body": body}
            url = f"{base}/{phone_id}/messages"
        else:
            token = credentials.get("access_token") or (
                settings.instagram_access_token
                if target_channel == "instagram"
                else settings.messenger_page_access_token
            )
            if not token:
                return ProviderSendResult(
                    ok=True,
                    external_message_id=f"mid.dev_{target_channel}",
                    raw_response={"simulated_meta": True, "channel": target_channel},
                )
            payload = {
                "recipient": {"id": recipient_external_id},
                "message": {"text": body},
            }
            url = f"{base}/me/messages"

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=payload,
                )
                data = resp.json()
                if resp.status_code >= 400:
                    return ProviderSendResult(
                        ok=False,
                        error_message=data.get("error", {}).get("message", f"HTTP {resp.status_code}"),
                        raw_response=data,
                    )
                ext_id = (
                    (data.get("messages") or [{}])[0].get("id")
                    or data.get("message_id")
                )
                return ProviderSendResult(ok=True, external_message_id=ext_id, raw_response=data)
        except Exception as exc:
            return ProviderSendResult(ok=False, error_message=str(exc))
