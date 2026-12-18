# SOCIFY — Omnichannel Inbox Technical Design & Project Plan

**Status:** Draft v1.1 (Rechecked & Hardened)  
**Stack:** Python (FastAPI), PostgreSQL, Redis, ARQ/Celery, S3-compatible Storage (R2/S3/MinIO), React (WebSockets + WebRTC), Docker  
**Local Dev Fallback:** Supports SQLite (`aiosqlite`) + in-process `asyncio` Pub/Sub/queue when PostgreSQL/Redis are not running locally (e.g., before Docker is installed).

---

## 1. Executive Summary & Build-vs-Extend Decision

SOCIFY is a unified omnichannel customer communication platform consolidating **Website Chat, Email, WhatsApp, Instagram DMs, Facebook Messenger, Voice Calls, and TikTok** into a single agent inbox.

### Architectural Principle: Channel Adapter Pattern
The core domain database, real-time messaging hub, and React agent UI **never** couple to provider-specific payloads or APIs. Every channel is implemented as a thin adapter that translates:
1. **Inbound provider webhooks/events** → Canonical Internal Event Schema.
2. **Canonical outbound agent replies** → Provider-specific API calls (respecting channel policies, reply windows, and threading headers).

### Build vs. Extend Evaluation
Before committing to full custom engineering across all layers, evaluate whether the inbox is a proprietary product differentiator or an operational tool:
- **Extend Open-Source (Chatwoot via Docker):** Covers Website Chat, Email, WhatsApp, Messenger, and Instagram out of the box (including collision detection, canned replies, and read receipts). Engineering effort shifts primarily to Voice/WebRTC integration, TikTok BSP bridging, and custom workflows.
- **Build Custom (This Design):** Recommended when the inbox UX, identity graph, custom automation, or data model is core IP and requires full control over the FastAPI/PostgreSQL/React stack.

---

## 2. Channel Feasibility & Integration Matrix

> [!IMPORTANT]
> Exact API eligibility, messaging windows, pricing, and local phone number (PSTN) availability vary by region and provider policy. Confirm business eligibility and start Meta/TikTok approvals on Day 1.

| Channel | Integration Method | Effort | Key Constraints & Design Requirements |
| :--- | :--- | :--- | :--- |
| **Website Chat** | Custom JS widget + WebSockets | Low | Full control over auth, UI, session cookies/tokens, and visitor-to-contact promotion. |
| **Email** | Gmail / Microsoft Graph API or IMAP + SMTP | Low–Med | Must store and emit `Message-ID`, `In-Reply-To`, and `References` headers to preserve threading; sanitize inbound HTML. |
| **WhatsApp** | WhatsApp Business Platform (Cloud API) | Medium | Requires Meta Business Verification. Free-form replies are restricted to a 24-hour customer service window; re-engagement requires pre-approved templates. |
| **Instagram DMs** | Instagram API via Meta Graph API & webhooks | Medium | Requires Professional/Business account linked to a Meta app; App Review required for production access. |
| **Messenger** | Meta Messenger Platform & webhooks | Medium | Shares Meta webhook verification, HMAC signing, and App Review pipeline with Instagram—build together. |
| **Voice Calls** | Browser WebRTC + Telephony SDK (Twilio Voice / Telnyx / Vonage) or SIP (Asterisk/FreePBX) | High | Real-time audio cannot pass through Redis text queues. Local PSTN numbers depend on domestic telecom regulations. |
| **TikTok** | Official TikTok Business Messaging API (or approved BSP) | High | Private DM API access is gated by region, Business Account eligibility, and partner approval. Public video comments can serve as an interim/supplementary channel. |

---

## 3. System Architecture

### 3.1 High-Level Data Flow

```mermaid
flowchart LR
    subgraph Channels
        WC[Website Chat]
        EM[Email / IMAP / Graph]
        META[WhatsApp / IG / Messenger]
        TT[TikTok / BSP]
        TEL[Twilio / Telnyx / SIP]
    end

    subgraph Ingress["FastAPI Gateway"]
        WH["/webhooks/{channel}<br/>HMAC Verify + 200 OK"]
        WS_W["/ws/widget<br/>Visitor WebSocket"]
        WS_A["/ws/inbox<br/>Agent WebSocket"]
        API["REST API<br/>Conversations / Merge / Replies"]
    end

    subgraph Async["Async Processing"]
        RQ[(Redis Queue)]
        WK[Background Workers<br/>ARQ / Celery]
        PUB[(Redis Pub/Sub)]
    end

    subgraph Storage["Persistence & Media"]
        PG[(PostgreSQL)]
        S3[(S3 / R2 / MinIO)]
    end

    subgraph Client["Agent Workspace (React)"]
        UI[Omnichannel Inbox UI]
        RTC[WebRTC Softphone]
    end

    META & EM & TT --> WH
    WH -->|Enqueue raw event| RQ
    RQ --> WK
    WK -->|Fetch & archive expiring media| S3
    WK -->|Normalize + Idempotent write| PG
    WK -->|Publish event| PUB
    PUB --> WS_A
    PUB --> WS_W

    WC <--> WS_W
    WS_W --> PG
    API --> PG
    API -->|Enqueue outbound job| RQ
    WK -->|Adapter send_outbound| Channels

    UI <--> WS_A
    UI <--> API
    TEL <-->|Real-time RTP / WebRTC| RTC
    TEL -->|Call status & recording webhooks| WH
```

### 3.2 Core Architectural Decisions

1. **Non-Blocking Webhook Ingestion & Dead-Letter Log:** Webhook handlers validate cryptographic signatures (using raw request bytes before JSON deserialization), persist an append-only `webhook_events` row (`pending | processed | failed | ignored`), push raw jobs into Redis, and immediately return `200 OK` (< 200ms) to prevent provider timeouts and allow deterministic replay of failed events.
2. **Redis Pub/Sub Bridge for WebSockets:** Because background workers process inbound webhooks out-of-process, workers publish normalized message and ephemeral events to Redis Pub/Sub channels (`inbox:ws:{workspace_id}`, `widget:conv:{conv_id}`). FastAPI WebSocket instances subscribe and fan out updates to connected agent and visitor browsers.
3. **Media Archival Pipeline with SSRF Protection:** Meta and TikTok media URLs are ephemeral. Workers immediately stream inbound attachments (images, voice notes, PDFs) and call recordings into S3-compatible object storage (Cloudflare R2, AWS S3, or local MinIO) and serve short-lived signed URLs to the UI. Downloads enforce HTTPS-only and allowlisted host/IP validation to prevent SSRF.
4. **Decoupled Voice Media Plane:** Live audio flows directly between the browser (WebRTC) and the telephony provider/SIP bridge. Only signaling metadata, call state transitions, recordings, and transcripts enter the unified conversation timeline.
5. **Monotonic Status Lifecycle & Client Idempotency:** Provider delivery receipts (`sent`, `delivered`, `read`) can arrive out of order. Transitions are guarded by status rank (`queued=0 < sent=1 < delivered=2 < read=3`) plus per-state timestamps (`sent_at`, `delivered_at`, `read_at`, `failed_at`). Outbound sends store a client-supplied `idempotency_key` before enqueuing so double-clicks never send duplicate messages.
6. **Multi-Tenant Scoping from Day 1:** Every domain entity carries a `workspace_id` foreign key so RBAC, WebSocket fan-out, and channel credentials remain strictly isolated—avoiding a costly migration later.

---

## 4. Core Data Model (PostgreSQL)

### 4.1 Entity-Relationship Overview

```mermaid
erDiagram
    WORKSPACES ||--o{ USERS : "employs"
    WORKSPACES ||--o{ CONTACTS : "owns"
    WORKSPACES ||--o{ CHANNEL_ACCOUNTS : "configures"
    WORKSPACES ||--o{ WEBHOOK_EVENTS : "logs"
    CONTACTS ||--o{ CONTACT_IDENTITIES : "has many"
    CONTACTS ||--o{ CONVERSATIONS : "participates in"
    CONVERSATIONS ||--o{ MESSAGES : "contains"
    CONVERSATIONS ||--o{ CALL_LOGS : "records"
    CHANNEL_ACCOUNTS ||--o{ CONVERSATIONS : "receives via"

    WORKSPACES {
        uuid id PK
        text name
        text slug UK
        timestamptz created_at
    }
    USERS {
        uuid id PK
        uuid workspace_id FK
        text email UK
        text full_name
        text password_hash
        text role
        boolean is_active
    }
    CONTACTS {
        uuid id PK
        uuid workspace_id FK
        text display_name
        text primary_email
        text primary_phone
        text avatar_url
        uuid merged_into_contact_id FK
        timestamptz created_at
    }
    CONTACT_IDENTITIES {
        uuid id PK
        uuid workspace_id FK
        uuid contact_id FK
        text channel
        text external_id
        jsonb profile_data
        timestamptz created_at
    }
    CONTACT_MERGE_LOGS {
        uuid id PK
        uuid workspace_id FK
        uuid source_contact_id
        uuid target_contact_id
        uuid merged_by_user_id
        jsonb moved_identity_ids
        jsonb moved_conversation_ids
        timestamptz created_at
    }
    CHANNEL_ACCOUNTS {
        uuid id PK
        uuid workspace_id FK
        text channel
        text external_account_id
        text name
        text encrypted_credentials
        boolean is_active
    }
    CONVERSATIONS {
        uuid id PK
        uuid workspace_id FK
        uuid contact_id FK
        uuid channel_account_id FK
        text channel
        text external_thread_id
        text status
        uuid assigned_agent_id FK
        timestamptz last_inbound_at
        timestamptz last_message_at
        int unread_count
    }
    MESSAGES {
        uuid id PK
        uuid workspace_id FK
        uuid conversation_id FK
        text channel
        text direction
        text message_type
        text body
        jsonb attachments
        text external_message_id
        text idempotency_key
        text status
        boolean is_internal_note
        jsonb metadata
        timestamptz sent_at
        timestamptz delivered_at
        timestamptz read_at
        timestamptz failed_at
        timestamptz created_at
    }
    CALL_LOGS {
        uuid id PK
        uuid workspace_id FK
        uuid conversation_id FK
        text provider_call_sid
        text direction
        text from_number
        text to_number
        text status
        int duration_seconds
        text recording_storage_key
        text transcript
        timestamptz started_at
        timestamptz ended_at
    }
    WEBHOOK_EVENTS {
        uuid id PK
        uuid workspace_id FK
        text channel
        text event_type
        text signature_valid
        text status
        text error_message
        int attempts
        jsonb headers
        jsonb payload
        text trace_id
        timestamptz received_at
        timestamptz processed_at
    }
```

### 4.2 Critical Constraints, Indexes & Conversation Rules
- **Inbound Idempotency:** `UNIQUE (workspace_id, channel, external_message_id)` on `messages` (where `external_message_id IS NOT NULL`) guarantees duplicate webhook deliveries are silently ignored.
- **Outbound Idempotency:** `UNIQUE (workspace_id, idempotency_key)` on `messages` (where `idempotency_key IS NOT NULL`) prevents UI retries or double-clicks from duplicating outbound sends.
- **Identity Uniqueness:** `UNIQUE (workspace_id, channel, external_id)` on `contact_identities` maps a phone number (WhatsApp), email address, or Meta Scoped ID (IG/Messenger) deterministically to a contact.
- **Conversation Threading & Re-Open Rule:**
  - Lookup by `(workspace_id, channel_account_id, external_thread_id)` when a provider thread ID or email `In-Reply-To`/`References` chain exists.
  - Otherwise match the most recent active conversation for `(workspace_id, contact_id, channel_account_id)`.
  - New inbound messages on a `closed` conversation automatically re-open it (`status = "open"`) and increment `unread_count`.
- **24-Hour Window Enforcement:** `conversations.last_inbound_at` tracks the customer's latest message timestamp so the UI and outbound worker can enforce Meta's 24-hour reply window and prompt for WhatsApp templates when expired.
- **Soft Identity Merging + Audit Log:** Merging Contact B into Contact A executes inside a single database transaction:
  1. Reassign `contact_identities.contact_id` from B → A.
  2. Reassign `conversations.contact_id` from B → A.
  3. Fill null profile fields on A from B, and soft-mark `B.merged_into_contact_id = A.id` (never hard-delete so audits and recovery stay possible).
  4. Insert a `contact_merge_logs` row recording moved identity and conversation IDs.
  5. **Invariant:** Each `conversation` retains its original `channel` and `channel_account_id`, ensuring replies always route back through the channel where that thread originated.
- **Hot-Path Indexes:**
  - `conversations (workspace_id, status, last_message_at DESC)`
  - `messages (conversation_id, created_at ASC)`
  - `webhook_events (status, received_at)`
  - GIN index on `messages.metadata` (PostgreSQL).

---

## 5. Canonical Event Schema & Adapter Interface

### 5.1 Normalized Event Shape

```json
{
  "id": "msg_01J...",
  "conversation_id": "conv_8842",
  "contact_id": "cnt_219",
  "channel": "whatsapp",
  "direction": "inbound",
  "type": "text",
  "body": "Is this item in stock?",
  "attachments": [
    {
      "storage_key": "media/2026/12/att_991.jpg",
      "mime_type": "image/jpeg",
      "size_bytes": 184320,
      "filename": "product.jpg"
    }
  ],
  "external_message_id": "wamid.HBgM...",
  "status": "received",
  "is_internal_note": false,
  "metadata": {
    "reply_to_external_id": null,
    "raw_event_type": "messages"
  },
  "created_at": "2026-12-17T09:10:00Z"
}
```

**Status Lifecycle (Monotonic Rank):**
- Inbound: `received`
- Outbound: `queued (0)` → `sent (1)` → `delivered (2)` → `read (3)` (or `failed` with error details in `metadata` and `failed_at` timestamp; out-of-order lower-rank updates do not regress status)

**Real-Time WebSocket Events:**
- `message.created` — new inbound/outbound message or internal note
- `message.status_updated` — monotonic status receipt change (`sent`, `delivered`, `read`, `failed`)
- `conversation.updated` — status, assignee, `unread_count`, or `last_inbound_at` change
- `contact.merged` — contact identities/threads consolidated
- `typing.started` / `typing.stopped` — ephemeral typing indicators
- `presence.viewing` — ephemeral agent collision detection (TTL-backed in Redis/memory)

### 5.2 Python Channel Adapter Contract

Every channel implements a shared abstract base class (`app/adapters/base.py`):

```python
class BaseChannelAdapter(Protocol):
    channel: str

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool: ...
    async def parse_inbound(self, payload: dict) -> list[CanonicalInboundEvent]: ...
    async def send_outbound(self, message: OutboundMessage, conversation: Conversation) -> ProviderSendResult: ...
    async def fetch_media(self, media_ref: str, credentials: dict) -> MediaStream: ...
```

---

## 6. Channel-Specific Implementation Notes

### 6.1 Website Chat
- **Widget:** Lightweight vanilla JS bundle (`<script>` embed) storing an anonymous `visitor_token` in `localStorage`.
- **Upgrading Identity:** When a visitor submits an email/name in a pre-chat form or authenticated session, attach an identity row so history persists across sessions.

### 6.2 Email
- **Threading:** Generate a deterministic `Message-ID` (`<msg_{uuid}@domain>`) for every outbound email; store inbound `Message-ID` and `References` in `messages.metadata` and attach `In-Reply-To` + `References` on replies.
- **Safety:** Strip tracking pixels/scripts and sanitize HTML bodies before rendering in the React inbox.

### 6.3 Meta Stack (WhatsApp, Instagram, Messenger)
- **Shared Webhook Endpoint:** Single verification handshake (`hub.verify_token`) and HMAC-SHA256 (`X-Hub-Signature-256`) validation middleware.
- **App Review & Verification Lead Time:** Submit Meta Business Verification and request `whatsapp_business_messaging`, `instagram_manage_messages`, and `pages_messaging` permissions at project kickoff.
- **Window & Templates:** Display a countdown badge in the composer for WhatsApp/IG/Messenger 24h windows; disable free-form text and switch to approved template picker when expired on WhatsApp.

### 6.4 Voice Calls (WebRTC + Telephony)
- **Browser Softphone:** Embed Twilio Voice JS SDK or Telnyx WebRTC SDK in React; FastAPI mints short-lived JWT capability tokens for authenticated agents.
- **Timeline Integration:** Call events (`initiated`, `ringing`, `answered`, `completed`, `missed`) write to `call_logs` and emit a `message_type: "call_event"` entry into the conversation timeline.

### 6.5 TikTok
- **Policy Guardrail:** Never use unofficial scraping or browser automation (high risk of permanent account bans). Integrate only via the official TikTok Business Messaging API or an approved Business Solution Provider (BSP).
- **Fallback:** If direct DM access is unavailable in the target region, ingest public video comments as a read/reply feed under a separate `tiktok_comment` adapter.

---

## 7. Proposed Repository Layout

```text
SOCIFY/
├── docker-compose.yml          # FastAPI, Worker, Postgres, Redis, MinIO, Frontend
├── docs/
│   └── TECHNICAL_DESIGN.md
├── backend/
│   ├── pyproject.toml
│   ├── alembic/                # DB migrations
│   ├── app/
│   │   ├── main.py             # FastAPI entrypoint + WebSocket hub
│   │   ├── config.py
│   │   ├── db/                 # SQLAlchemy models & session
│   │   ├── schemas/            # Canonical message & API Pydantic models
│   │   ├── api/                # REST endpoints (conversations, contacts, webhooks)
│   │   ├── adapters/           # base.py, webchat.py, email.py, meta.py, voice.py, tiktok.py
│   │   ├── workers/            # Redis queue tasks (ingest, outbound, media archival)
│   │   └── services/           # Identity resolution, contact merge, pubsub
│   └── tests/
└── frontend/
    ├── package.json
    └── src/
        ├── features/inbox/     # Conversation list, thread timeline, composer
        ├── features/contacts/  # Contact profile & merge modal
        ├── features/voice/     # WebRTC softphone bar
        └── widget/             # Embeddable website chat widget
```

---

## 8. Phased Build Roadmap & Verification Gates

| Phase | Timeline | Scope & Deliverables | Exit Verification Criteria |
| :--- | :--- | :--- | :--- |
| **Phase 1: Core Engine** | Week 1–2 | Docker Compose (FastAPI, Postgres, Redis, MinIO), Alembic schema, canonical message pipeline, Redis Pub/Sub → WebSocket `/ws/inbox`, idempotency constraints. | `POST` simulated canonical event writes to Postgres once (duplicates ignored) and renders live in two open browser tabs without refresh. |
| **Phase 2: WebChat & Email** | Week 2–3 | Embeddable JS chat widget + `/ws/widget`; Email adapter (Gmail/Graph OAuth or IMAP/SMTP) with full `Message-ID`/`In-Reply-To`/`References` threading. | Widget messages stream bidirectionally; two external email replies land in the same thread and agent replies stay threaded in Gmail/Outlook. |
| **Phase 3: Meta Stack** | Week 3–6 | *(Start Meta verification Week 1)* Shared Meta webhook + HMAC verification, WhatsApp Cloud API, Instagram DMs, Messenger, S3/R2 media archival, 24h window & template UI. | Inbound/outbound text & images succeed across all 3 Meta test accounts; images load after provider URL expiry; expired window blocks free-form send. |
| **Phase 4: Identity & Team Ops** | Week 5–6 | Agent assignment, `open`/`pending`/`closed` statuses, internal notes, unread counts, transactional contact-merge workflow. | Merging email + WhatsApp contacts shows unified history under one contact card while preserving per-thread reply channel routing. |
| **Phase 5: Voice & WebRTC** | Week 6–9 | Telephony SDK integration (Twilio/Telnyx/SIP), browser softphone UI, `call_logs` timeline events, recording archival to S3/R2. | Inbound and outbound test calls ring in browser with two-way audio and persist a playable recording entry in the customer timeline. |
| **Phase 6: TikTok** | Week 9+ | Regional/account eligibility check; official TikTok Business Messaging API or BSP adapter (plus optional public comment ingestion). | Authenticated webhook events normalize into canonical schema and comply with TikTok reply/rate policies without account flags. |

---

## 9. Production Pitfalls Checklist

- [ ] **Idempotency (Inbound & Outbound):** Enforce `UNIQUE (workspace_id, channel, external_message_id)` and `UNIQUE (workspace_id, idempotency_key)` at the database layer.
- [ ] **Fast Webhook ACKs & Replay Log:** Verify HMAC on raw body → write `webhook_events` → enqueue job → return `200 OK`; zero external API calls or AI inference in the HTTP handler.
- [ ] **Monotonic Status Receipts:** Guard status transitions against out-of-order provider webhooks and record per-state timestamps.
- [ ] **Media Persistence & SSRF Guard:** Allowlist HTTPS provider domains/IPs and stream inbound attachments/recordings to S3/R2 immediately.
- [ ] **Credential & WebSocket Security:** Encrypt OAuth/channel tokens at rest (Fernet/AES-GCM), authenticate WebSocket handshakes with short-lived tokens/tickets, and rate-limit public widget endpoints.
- [ ] **Outbound Reliability:** Implement bounded exponential backoff and per-channel rate-limit queues in workers.
- [ ] **Observability:** Propagate `trace_id` from webhook → worker → DB → WebSocket event and expose `/health/live` and `/health/ready`.
- [ ] **Compliance & Account Safety:** Zero unofficial scrapers or headless-browser bots for WhatsApp/TikTok.
