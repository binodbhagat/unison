from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"
    debug: bool = True
    app_name: str = "Unison"

    # Persistence
    database_url: str = "sqlite+aiosqlite:///./socify_dev.db"
    redis_url: str = ""

    # Security
    secret_key: str = "dev-only-change-me-to-a-long-random-string"
    credentials_encryption_key: str = ""
    access_token_ttl_minutes: int = 720
    ws_ticket_ttl_seconds: int = 60

    # Webhooks
    webhook_verify_token: str = "socify-dev-verify-token"
    meta_app_secret: str = ""
    simulator_webhook_secret: str = "socify-sim-secret"

    # S3-compatible media storage (falls back to local ./media_store when unset)
    s3_endpoint_url: str = ""
    s3_bucket_name: str = "socify-media"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_region: str = "auto"
    local_media_dir: str = "./media_store"

    # Email / SMTP (Phase 2)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "support@socify.local"
    smtp_use_tls: bool = True
    email_webhook_secret: str = "socify-email-secret"
    imap_host: str = ""
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""
    imap_mailbox: str = "INBOX"

    # Meta Graph API (Phase 3)
    meta_graph_base_url: str = "https://graph.facebook.com/v21.0"
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    instagram_access_token: str = ""
    messenger_page_access_token: str = ""

    # Voice / Telephony (Phase 5 — Twilio-compatible)
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_api_key_sid: str = ""
    twilio_api_key_secret: str = ""
    twilio_twiml_app_sid: str = ""
    twilio_phone_number: str = ""

    # TikTok Business Messaging (Phase 6 — official API / BSP only)
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_access_token: str = ""
    tiktok_business_id: str = ""
    tiktok_bsp_webhook_secret: str = "socify-tiktok-secret"

    # CORS
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ]
    )

    # Default dev bootstrap
    default_workspace_name: str = "Unison Default"
    default_workspace_slug: str = "default"
    default_admin_email: str = "admin@socify.local"
    default_admin_password: str = "changeme123"


@lru_cache
def get_settings() -> Settings:
    return Settings()
