import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.seed import seed_default_workspace
from app.db.session import configure_database, get_session_factory, init_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_channel_cfg.db"
    configure_database(f"sqlite+aiosqlite:///{db_path}")

    async def _prep():
        await init_db()
        async with get_session_factory()() as db:
            await seed_default_workspace(db)

    asyncio.run(_prep())
    with TestClient(create_app()) as c:
        yield c


def _login(client: TestClient, email: str | None = None, password: str | None = None) -> dict[str, str]:
    s = get_settings()
    res = client.post(
        "/api/auth/login",
        json={"email": email or s.default_admin_email, "password": password or s.default_admin_password},
    )
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_channel_config_rbac_and_encrypted_roundtrip(client: TestClient):
    admin_hdr = _login(client)

    # Create non-admin agent -> MUST get 403 on channel config endpoints
    client.post(
        "/api/users",
        json={"email": "bob@unison.local", "full_name": "Bob", "password": "password123", "role": "agent"},
        headers=admin_hdr,
    )
    agent_hdr = _login(client, "bob@unison.local", "password123")
    assert client.get("/api/channels/config", headers=agent_hdr).status_code == 403
    assert client.put("/api/channels/whatsapp/config", json={"credentials": {}}, headers=agent_hdr).status_code == 403
    assert client.post("/api/channels/whatsapp/test", headers=agent_hdr).status_code == 403

    # Initially TikTok test fails with missing fields
    tt_test = client.post("/api/channels/tiktok/test", headers=admin_hdr).json()
    assert tt_test["ok"] is False
    assert "access_token" in tt_test["missing"]

    # Save WhatsApp credentials via browser config API
    save = client.put(
        "/api/channels/whatsapp/config",
        json={
            "is_active": True,
            "credentials": {
                "phone_number_id": "1234567890123",
                "waba_id": "999888777",
                "access_token": "EAAG_SUPER_SECRET_TOKEN_9876",
            },
        },
        headers=admin_hdr,
    )
    assert save.status_code == 200
    assert save.json()["status"] == "live"
    assert save.json()["external_account_id"] == "1234567890123"

    # GET NEVER returns plaintext secret!
    configs = {c["channel"]: c for c in client.get("/api/channels/config", headers=admin_hdr).json()}
    wa = configs["whatsapp"]
    assert wa["status"] == "live"
    assert "EAAG_SUPER_SECRET_TOKEN_9876" not in str(wa)
    assert wa["values"]["access_token"] == ""
    assert "access_token" in wa["saved_secrets"]
    assert wa["values"]["access_token__hint"].endswith("9876")
    assert wa["webhook_url"].endswith("/webhooks/whatsapp")

    # Updating non-secret field with blank password preserves existing secret!
    save2 = client.put(
        "/api/channels/whatsapp/config",
        json={"is_active": True, "credentials": {"waba_id": "111222333", "access_token": ""}},
        headers=admin_hdr,
    )
    assert save2.status_code == 200
    assert client.post("/api/channels/whatsapp/test", headers=admin_hdr).json()["ok"] is True

    # Status endpoint also reflects DB-configured channel as 'live'
    statuses = {c["channel"]: c for c in client.get("/api/channels/status", headers=admin_hdr).json()}
    assert statuses["whatsapp"]["status"] == "live"
