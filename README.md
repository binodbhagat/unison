<p align="center">
  <img src="frontend/assets/unison-logo.svg" alt="Unison logo" width="72" height="72" />
</p>

<h1 align="center">Unison</h1>

<p align="center">
  <strong>Every channel, one voice.</strong><br />
  A unified omnichannel customer inbox built with FastAPI, PostgreSQL/SQLite, Redis, WebSockets, and a clean light-first agent workspace.
</p>

<p align="center">
  <a href="#quickstart-local-dev">Quickstart</a> •
  <a href="docs/CHANNEL_SETUP.md">Channel Setup</a> •
  <a href="docs/DEPLOYMENT.md">Deployment</a> •
  <a href="docs/TECHNICAL_DESIGN.md">Technical Design</a> •
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

---

## Screenshots

| Inbox — Light Mode | Inbox — Dark Mode |
| :---: | :---: |
| ![Unison Inbox Light Mode](docs/screenshots/1-inbox-light.png) | ![Unison Inbox Dark Mode](docs/screenshots/2-inbox-dark.png) |

| Channels Overview | In-Browser Channel Setup |
| :---: | :---: |
| ![Unison Channels Overview](docs/screenshots/3-channels.png) | ![WhatsApp Configuration Drawer](docs/screenshots/4-channel-config.png) |

<p align="center">
  <img src="docs/screenshots/5-chat-widget.png" alt="Unison Embeddable Website Chat Widget" width="85%" />
</p>

---

## Features

- **7 Channels Behind One Canonical Adapter Pattern:**
  - **Website Chat** — embeddable JS widget (`/static/widget/socify-widget.js`) + demo host (`/widget-demo`) + real-time `/ws/widget` with ownership checks & rate limiting.
  - **Email** — deterministic `References` → `In-Reply-To` → `Message-ID` header threading, HTML/tracking-pixel sanitization, outbound SMTP, inbound parse webhook, and RFC 5322 IMAP poller.
  - **WhatsApp Business Platform (Cloud API)** — shared Meta HMAC-SHA256 webhook, 24-hour customer service window enforcement, and approved template picker.
  - **Instagram DMs & Facebook Messenger** — shared Meta webhook parser with echo filtering, attachment extraction, and Graph API outbound client.
  - **Voice Calls (WebRTC + Telephony)** — decoupled `call_logs` and timeline `call_event` cards keeping live audio off the text queue (Twilio-compatible config ready).
  - **TikTok** — official Business Messaging API & approved BSP adapter supporting DMs and public video comments (zero unofficial scraping).
- **In-Browser Channel Configuration:** Owner/admin slide-over drawer under **Channels → Configure** with setup steps, copyable webhook callback URLs, verify tokens, connection checks, and **Fernet-encrypted credentials at rest**.
- **Team & Inbox Productivity:** Multi-tenant `workspace_id` scoping, RBAC (`owner`, `admin`, `agent`), soft contact merge with audit logs, conversation search (`⌘/Ctrl+K`), status & agent assignment, internal notes, `/` slash-command canned replies, file attachment uploads, agent viewing/typing collision banners, and webhook event replay.
- **Unison UX:** Light-first alabaster design system with Dark Mode toggle, slim Left Icon Rail, circular initials avatars, vector channel badges, and floating composer with status checkmarks (`◷` `✓` `✓✓`).

---

## Quickstart (Local Dev — No Docker Required)

```powershell
# 1. Create virtual environment & install dependencies
python -m venv backend\.venv
.\backend\.venv\Scripts\pip install fastapi "uvicorn[standard]" pydantic pydantic-settings "sqlalchemy[asyncio]" aiosqlite alembic cryptography httpx python-dotenv pytest pytest-asyncio

# 2. (Optional) Copy env template
copy .env.example .env

# 3. Start the server (auto-creates local SQLite DB & seeds default admin/macros)
.\backend\.venv\Scripts\uvicorn.exe app.main:app --app-dir backend --host 127.0.0.1 --port 8001
```

Open **`http://127.0.0.1:8001/`** and sign in with the seeded dev credentials:
- **Email:** `admin@socify.local`
- **Password:** `changeme123`

*(Change these immediately in production.)*

- Chat widget demo: `http://127.0.0.1:8001/widget-demo`
- Interactive OpenAPI docs: `http://127.0.0.1:8001/docs`

---

## Quickstart (Docker Compose — Production-Like Stack)

Starts **PostgreSQL 16**, **Redis 7**, **MinIO (S3-compatible)**, **FastAPI API**, and **ARQ background worker**:

```bash
cp .env.example .env
# Edit .env with strong SECRET_KEY, CREDENTIALS_ENCRYPTION_KEY, and DB passwords
docker compose up --build
```

Run database migrations inside the API container:

```bash
docker compose exec api alembic upgrade head
```

---

## Configuring Channels in the Browser

1. Sign in as an **Owner** or **Admin**.
2. Open **Channels** from the left rail and click **Configure** on any channel.
3. Follow the inline **Setup steps**, copy the **Webhook Callback URL** & **Verify Token**, paste your credentials, click **Test connection**, and hit **Save configuration**.

See [docs/CHANNEL_SETUP.md](docs/CHANNEL_SETUP.md) for provider-by-provider details.

---

## Running Tests & Migrations

```powershell
# Run automated test suite (22 tests)
.\backend\.venv\Scripts\pytest backend\tests -v

# Verify Alembic migrations on a clean database
cd backend
.\.venv\Scripts\alembic.exe upgrade head
```

---

## Repository Layout

```text
.
├── .github/                  # Actions CI workflow, PR & issue templates
├── backend/
│   ├── alembic/              # Versioned SQLAlchemy migrations
│   ├── app/
│   │   ├── adapters/         # Channel adapters (webchat/sim, email, imap, meta, voice, tiktok)
│   │   ├── api/              # REST, webhooks, WebSocket, and channel config routers
│   │   ├── db/               # Models, session, dev seeding
│   │   ├── schemas/          # Canonical event & API Pydantic schemas
│   │   ├── services/         # EventBus (Redis/memory), messaging, media, security
│   │   ├── workers/          # ARQ + in-process background tasks
│   │   └── main.py           # FastAPI app entrypoint
│   ├── tests/                # Pytest suite (Phase 1–6, hardening, config, product features)
│   ├── Dockerfile
│   ├── pyproject.toml
│   └── requirements.txt
├── docs/
│   ├── TECHNICAL_DESIGN.md   # Architecture, ER diagram, invariants, roadmap
│   ├── CHANNEL_SETUP.md      # Provider-by-provider setup guide
│   └── DEPLOYMENT.md         # VPS/Docker/PaaS deployment & HTTPS guide
├── frontend/
│   ├── assets/unison-logo.svg
│   ├── widget/socify-widget.js
│   ├── index.html            # Unison agent workspace (light/dark)
│   └── widget-demo.html      # Embeddable chat widget preview page
├── docker-compose.yml
├── .env.example
├── CONTRIBUTING.md
├── SECURITY.md
└── LICENSE
```

---

## License

Licensed under the [MIT License](LICENSE).
