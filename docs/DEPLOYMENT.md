# Deployment Guide

Unison runs cleanly via **Docker Compose** (recommended for self-hosting on an Ubuntu VPS) or across managed PaaS platforms (Railway, Render, Fly.io).

---

## Option A: Self-Hosted Ubuntu VPS with Docker Compose

### 1. Prerequisites
- Ubuntu 22.04+ with Docker Engine & Docker Compose plugin installed
- A domain pointing to your server IP (e.g., `inbox.yourdomain.com`)

### 2. Configure Environment
```bash
git clone https://github.com/<your-org>/<your-repo>.git unison
cd unison
cp .env.example .env
```

Generate production secrets and set them in `.env`:
```bash
# SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(48))"

# CREDENTIALS_ENCRYPTION_KEY (Fernet)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Also set:
- `ENVIRONMENT=production`
- `DEBUG=false`
- Strong `POSTGRES_PASSWORD`, `MINIO_ROOT_PASSWORD`, `DEFAULT_ADMIN_PASSWORD`
- `WEBHOOK_VERIFY_TOKEN` (unique random string)
- `CORS_ORIGINS=["https://inbox.yourdomain.com"]`

### 3. Start Stack & Run Migrations
```bash
docker compose up -d --build
docker compose exec api alembic upgrade head
```

### 4. Add Automatic HTTPS (Caddy)
Install Caddy and point `/etc/caddy/Caddyfile` to Unison (handles TLS certificates and WebSocket upgrades automatically):

```caddy
inbox.yourdomain.com {
    reverse_proxy 127.0.0.1:8000
}
```

Reload Caddy:
```bash
sudo systemctl reload caddy
```

---

## Option B: Managed PaaS (Railway / Render / Fly.io)

1. Provision managed **PostgreSQL** and **Redis** services.
2. Deploy the **API** service from `backend/Dockerfile`:
   - Set `DATABASE_URL=postgresql+asyncpg://...`
   - Set `REDIS_URL=redis://...`
   - Set `SECRET_KEY`, `CREDENTIALS_ENCRYPTION_KEY`, `WEBHOOK_VERIFY_TOKEN`, and `CORS_ORIGINS`
   - Run start command: `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`
3. Deploy the **Worker** service from the same `backend/Dockerfile`:
   - Start command: `arq app.workers.tasks.WorkerSettings`
   - Share the same `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, and `CREDENTIALS_ENCRYPTION_KEY`.
4. Configure **S3 / Cloudflare R2** (`S3_ENDPOINT_URL`, `S3_BUCKET_NAME`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`) so media persists across ephemeral container restarts.

---

## Health Checks & Backups

- Liveness probe: `GET /health/live`
- Readiness probe: `GET /health/ready` (verifies DB + EventBus backend)
- Back up **PostgreSQL** daily (`pg_dump`) and protect **`CREDENTIALS_ENCRYPTION_KEY`** in a password manager / secrets vault — losing that key prevents decrypting saved channel tokens.
