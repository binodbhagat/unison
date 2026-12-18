from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

MessageDirection = Literal["inbound", "outbound", "system"]
MessageStatus = Literal["received", "queued", "sent", "delivered", "read", "failed"]
ConversationStatus = Literal["open", "pending", "closed"]

STATUS_RANK: dict[str, int] = {
    "queued": 0,
    "sent": 1,
    "delivered": 2,
    "read": 3,
}


class AttachmentSchema(BaseModel):
    storage_key: str | None = None
    url: str | None = None
    mime_type: str = "application/octet-stream"
    size_bytes: int | None = None
    filename: str = "attachment"


class CanonicalInboundEvent(BaseModel):
    channel: str
    external_account_id: str | None = None
    external_message_id: str | None = None
    external_thread_id: str | None = None
    sender_external_id: str
    sender_name: str | None = None
    sender_email: str | None = None
    sender_phone: str | None = None
    subject: str | None = None
    message_type: str = "text"
    body: str = ""
    attachments: list[AttachmentSchema] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class CanonicalStatusEvent(BaseModel):
    channel: str
    external_message_id: str
    status: Literal["sent", "delivered", "read", "failed"]
    error_message: str | None = None
    timestamp: datetime | None = None


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    channel: str
    direction: str
    message_type: str
    body: str
    attachments: list[dict[str, Any]]
    external_message_id: str | None
    status: str
    is_internal_note: bool
    metadata: dict[str, Any]
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    failed_at: datetime | None
    created_at: datetime


class ContactIdentityOut(BaseModel):
    id: str
    channel: str
    external_id: str
    profile_data: dict[str, Any]


class ContactOut(BaseModel):
    id: str
    display_name: str
    primary_email: str | None
    primary_phone: str | None
    avatar_url: str | None
    merged_into_contact_id: str | None
    identities: list[ContactIdentityOut] = Field(default_factory=list)
    conversation_count: int = 0


class ConversationOut(BaseModel):
    id: str
    contact_id: str
    contact_name: str
    channel_account_id: str
    channel: str
    external_thread_id: str | None
    subject: str | None
    status: str
    assigned_agent_id: str | None
    last_inbound_at: datetime | None
    last_message_at: datetime
    unread_count: int
    window_open: bool
    last_message_preview: str = ""


class SendMessageRequest(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    message_type: str = "text"
    is_internal_note: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)
    attachments: list[AttachmentSchema] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateConversationRequest(BaseModel):
    status: ConversationStatus | None = None
    assigned_agent_id: str | None = None
    reset_unread: bool = False


class MergeContactsRequest(BaseModel):
    source_contact_id: str
    target_contact_id: str


class SimulateInboundRequest(BaseModel):
    channel: str = "whatsapp"
    sender_external_id: str = "+15550001111"
    sender_name: str = "Test Customer"
    sender_email: str | None = None
    sender_phone: str | None = "+15550001111"
    external_message_id: str | None = None
    external_thread_id: str | None = None
    body: str = "Is this item in stock?"
    message_type: str = "text"
    metadata: dict[str, Any] = Field(default_factory=dict)


class SimulateStatusRequest(BaseModel):
    channel: str
    external_message_id: str
    status: Literal["sent", "delivered", "read", "failed"]
    error_message: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict[str, Any]
