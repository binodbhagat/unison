from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
import uuid

from app.adapters.base import ProviderSendResult
from app.config import get_settings
from app.schemas.canonical import (
    AttachmentSchema,
    CanonicalInboundEvent,
    CanonicalStatusEvent,
)
from app.services.security import verify_hmac_sha256


class SimulatorAdapter:
    """Development & integration test adapter supporting signed webhooks and instant outbound."""

    channel = "simulator"

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        settings = get_settings()
        sig = headers.get("x-socify-signature") or headers.get("X-Socify-Signature")
        if not sig:
            return False
        return verify_hmac_sha256(settings.simulator_webhook_secret, raw_body, sig)

    async def parse_inbound(
        self, payload: dict[str, Any]
    ) -> tuple[list[CanonicalInboundEvent], list[CanonicalStatusEvent]]:
        inbound: list[CanonicalInboundEvent] = []
        statuses: list[CanonicalStatusEvent] = []

        event_kind = payload.get("event_kind", "message")
        if event_kind == "status":
            statuses.append(
                CanonicalStatusEvent(
                    channel=payload.get("channel", self.channel),
                    external_message_id=str(payload["external_message_id"]),
                    status=payload["status"],
                    error_message=payload.get("error_message"),
                    timestamp=datetime.now(timezone.utc),
                )
            )
            return inbound, statuses

        attachments = [
            AttachmentSchema(**att) if isinstance(att, dict) else att
            for att in payload.get("attachments", [])
        ]
        inbound.append(
            CanonicalInboundEvent(
                channel=payload.get("channel", "whatsapp"),
                external_account_id=payload.get("external_account_id"),
                external_message_id=payload.get("external_message_id")
                or f"sim_{uuid.uuid4().hex[:16]}",
                external_thread_id=payload.get("external_thread_id"),
                sender_external_id=str(payload.get("sender_external_id", "+15550001111")),
                sender_name=payload.get("sender_name"),
                sender_email=payload.get("sender_email"),
                sender_phone=payload.get("sender_phone"),
                subject=payload.get("subject"),
                message_type=payload.get("message_type", "text"),
                body=payload.get("body", ""),
                attachments=attachments,
                metadata=payload.get("metadata", {}),
                created_at=datetime.now(timezone.utc),
            )
        )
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
        return ProviderSendResult(
            ok=True,
            external_message_id=f"out_{uuid.uuid4().hex[:16]}",
            raw_response={"simulated": True, "to": recipient_external_id},
        )
