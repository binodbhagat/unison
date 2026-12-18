# Security Policy

## Reporting a Vulnerability

Please **do not** open public GitHub issues for security vulnerabilities. Report suspected vulnerabilities privately to the repository maintainers with reproduction steps and impact details.

## Production Security Checklist

Before exposing Unison to the public internet, verify every item below:

- [ ] **Strong `SECRET_KEY`:** Replace the default dev key with a high-entropy random value (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).
- [ ] **Explicit `CREDENTIALS_ENCRYPTION_KEY`:** Generate a dedicated Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) so rotating `SECRET_KEY` does not invalidate encrypted channel credentials.
- [ ] **Change default admin credentials:** Update `DEFAULT_ADMIN_EMAIL` / `DEFAULT_ADMIN_PASSWORD` before first boot (or immediately create a new owner account and deactivate the seeded dev account).
- [ ] **Rotate webhook secrets:** Set unique values for `WEBHOOK_VERIFY_TOKEN`, `META_APP_SECRET`, `EMAIL_WEBHOOK_SECRET`, `TIKTOK_BSP_WEBHOOK_SECRET`, and `SIMULATOR_WEBHOOK_SECRET`.
- [ ] **HTTPS everywhere:** Terminate TLS in front of FastAPI (Caddy, Nginx, Cloudflare, or PaaS TLS) so Meta, Twilio, and TikTok webhooks and WebSockets (`wss://`) are encrypted in transit.
- [ ] **Restrict CORS origins:** Set `CORS_ORIGINS` strictly to your deployed frontend/domain URLs.
- [ ] **Protect `/api/simulator/*` in production:** Disable or firewall dev simulation routes if deploying publicly.
- [ ] **No unofficial scrapers:** Use only official Meta Cloud API, Twilio/Telnyx, and approved TikTok Business Messaging API / BSP credentials.
