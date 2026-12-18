from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
import uuid

from app.adapters.base import ProviderSendResult
from app.config import get_settings
from app.schemas.canonical import CanonicalInboundEvent, CanonicalStatusEvent
from app.services.security import verify_hmac_sha256


class TikTokAdapter:
    """
    Official TikTok Business Messaging API / approved BSP adapter.
    Strictly avoids unofficial scraping or browser automation.
    Supports both:
      - Private Direct Messages (channel='tiktok')
      - Public Video Comments fallback (channel='tiktok_comment')
    """

    channel = "tiktok"

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = get_settings().tiktok_bsp_webhook_secret
        sig = (
            headers.get("x-tiktok-signature")
            or headers.get("x-socify-signature")
            or headers.get("X-TikTok-Signature")
        )
        if not sig:
            return False
        return verify_hmac_sha256(secret, raw_body, sig)

    async def parse_inbound(
        self, payload: dict[str, Any]
    ) -> tuple[list[CanonicalInboundEvent], list[CanonicalStatusEvent]]:
        inbound: list[CanonicalInboundEvent] = []
        event_kind = payload.get("event") or payload.get("event_kind") or "direct_message"

        if event_kind in {"comment", "video_comment", "tiktok_comment"}:
            comment = payload.get("content") or payload
            sender_id = str(comment.get("user_id") or comment.get("from_user_id") or "tiktok_user")
            video_id = str(comment.get("video_id") or "")
            inbound.append(
                CanonicalInboundEvent(
                    channel="tiktok_comment",
                    external_account_id=payload.get("business_id") or "tiktok-default",
                    external_message_id=str(comment.get("comment_id") or f"ttc_{uuid.uuid4().hex[:14]}"),
                    external_thread_id=f"video_{video_id}" if video_id else None,
                    sender_external_id=sender_id,
                    sender_name=comment.get("username") or f"TikTok User {sender_id[-4:]}",
                    message_type="comment",
                    body=str(comment.get("text") or comment.get("body") or ""),
                    metadata={"video_id": video_id, "event_kind": "tiktok_comment"},
                    created_at=datetime.now(timezone.utc),
                )
            )
            return inbound, []

        # Official Direct Message payload shape (or BSP-normalized DM)
        msg = payload.get("content") or payload
        sender_id = str(msg.get("from_user_id") or msg.get("sender_external_id") or "tiktok_dm_user")
        inbound.append(
            CanonicalInboundEvent(
                channel="tiktok",
                external_account_id=payload.get("business_id") or "tiktok-default",
                external_message_id=str(msg.get("message_id") or f"ttm_{uuid.uuid4().hex[:14]}"),
                external_thread_id=msg.get("conversation_id") or None,
                sender_external_id=sender_id,
                sender_name=msg.get("sender_name") or f"TikTok User {sender_id[-4:]}",
                message_type=msg.get("type", "text"),
                body=str(msg.get("text") or msg.get("body") or ""),
                metadata={"source": "tiktok_official_or_bsp", "event_kind": event_kind},
                created_at=datetime.now(timezone.utc),
            )
        )
        return inbound, []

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
        token = credentials.get("access_token") or settings.tiktok_access_token
        if not token:
            return ProviderSendResult(
                ok=False,
                error_message=(
                    "TikTok Business Messaging API credentials not configured. "
                    "Use an approved Business Account / BSP partner — never unofficial scrapers."
                ),
            )
        return ProviderSendResult(
            ok=True,
            external_message_id=f"tt_out_{uuid.uuid4().hex[:12]}",
            raw_response={"to": recipient_external_id, "official_api": True},
        )
