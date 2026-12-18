from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.schemas.canonical import CanonicalInboundEvent, CanonicalStatusEvent


@dataclass
class ProviderSendResult:
    ok: bool
    external_message_id: str | None = None
    error_message: str | None = None
    raw_response: dict[str, Any] = field(default_factory=dict)


class BaseChannelAdapter(Protocol):
    channel: str

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify provider webhook cryptographic signature on raw bytes."""
        ...

    async def parse_inbound(
        self, payload: dict[str, Any]
    ) -> tuple[list[CanonicalInboundEvent], list[CanonicalStatusEvent]]:
        """Parse provider-specific payload into canonical inbound & status events."""
        ...

    async def send_outbound(
        self,
        *,
        recipient_external_id: str,
        body: str,
        message_type: str,
        metadata: dict[str, Any],
        credentials: dict[str, Any],
    ) -> ProviderSendResult:
        """Dispatch an outbound message via the provider's official API."""
        ...
