import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.config import get_settings
from app.db.base import utc_now
from app.db.models import Conversation
from app.db.seed import seed_default_workspace
from app.db.session import configure_database, get_session_factory, init_db
from app.main import create_app
from app.services.security import (
    compute_hmac_sha256,
    decrypt_credentials,
    encrypt_credentials,
    is_safe_media_url,
)


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_socify.db"
    configure_database(f"sqlite+aiosqlite:///{db_path}")

    async def _prep():
        await init_db()
        async with get_session_factory()() as db:
            await seed_default_workspace(db)

    asyncio.run(_prep())
    app = create_app()
    with TestClient(app) as c:
        yield c


def _login(client: TestClient) -> dict[str, str]:
    settings = get_settings()
    res = client.post(
        "/api/auth/login",
        json={"email": settings.default_admin_email, "password": settings.default_admin_password},
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_health_and_ui(client: TestClient):
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").json()["status"] == "ready"
    res = client.get("/")
    assert res.status_code == 200
    assert "Unison" in res.text


def test_inbound_and_outbound_idempotency(client: TestClient):
    headers = _login(client)
    payload = {
        "channel": "whatsapp",
        "sender_external_id": "+15551234567",
        "sender_name": "Jordan Lee",
        "external_message_id": "wamid.TEST_DEDUPE_001",
        "body": "Hello from WhatsApp!",
    }
    first = client.post("/api/simulator/inbound", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["created"] is True
    conv_id = first.json()["message"]["conversation_id"]

    second = client.post("/api/simulator/inbound", json=payload, headers=headers)
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["duplicate"] is True

    msgs = client.get(f"/api/conversations/{conv_id}/messages", headers=headers).json()
    assert len(msgs) == 1

    # Outbound idempotency key
    out1 = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"body": "Reply once", "idempotency_key": "idem-abc-123"},
        headers=headers,
    )
    out2 = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"body": "Reply once", "idempotency_key": "idem-abc-123"},
        headers=headers,
    )
    assert out1.json()["created"] is True
    assert out2.json()["duplicate"] is True


def test_monotonic_status_transitions(client: TestClient):
    headers = _login(client)
    res = client.post(
        "/api/simulator/inbound",
        json={
            "channel": "whatsapp",
            "sender_external_id": "+15559990000",
            "external_message_id": "wamid.STATUS_001",
            "body": "Track receipts",
        },
        headers=headers,
    )
    assert res.status_code == 200

    # delivered -> sent (out of order) must NOT regress status
    s1 = client.post(
        "/api/simulator/status",
        json={"channel": "whatsapp", "external_message_id": "wamid.STATUS_001", "status": "delivered"},
        headers=headers,
    )
    assert s1.json()["message"]["status"] == "delivered"
    assert s1.json()["message"]["delivered_at"] is not None

    s2 = client.post(
        "/api/simulator/status",
        json={"channel": "whatsapp", "external_message_id": "wamid.STATUS_001", "status": "sent"},
        headers=headers,
    )
    assert s2.json()["message"]["status"] == "delivered"
    assert s2.json()["message"]["sent_at"] is not None

    # read advances status
    s3 = client.post(
        "/api/simulator/status",
        json={"channel": "whatsapp", "external_message_id": "wamid.STATUS_001", "status": "read"},
        headers=headers,
    )
    assert s3.json()["message"]["status"] == "read"
    assert s3.json()["message"]["read_at"] is not None


def test_webhook_hmac_verification_and_meta_challenge(client: TestClient):
    settings = get_settings()
    challenge = client.get(
        "/webhooks/meta",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": settings.webhook_verify_token,
            "hub.challenge": "987654",
        },
    )
    assert challenge.status_code == 200
    assert challenge.text == "987654"

    body = json.dumps(
        {
            "channel": "whatsapp",
            "sender_external_id": "+15557778888",
            "sender_name": "Signed Sender",
            "external_message_id": "wamid.SIGNED_01",
            "body": "Verified webhook payload",
        }
    ).encode("utf-8")

    # Bad signature -> 401
    bad = client.post(
        "/webhooks/simulator",
        content=body,
        headers={"Content-Type": "application/json", "X-Socify-Signature": "sha256=deadbeef"},
    )
    assert bad.status_code == 401

    # Valid signature -> 200 ACK immediately
    sig = compute_hmac_sha256(settings.simulator_webhook_secret, body)
    good = client.post(
        "/webhooks/simulator",
        content=body,
        headers={"Content-Type": "application/json", "X-Socify-Signature": sig},
    )
    assert good.status_code == 200
    assert good.json()["ok"] is True

    headers = _login(client)
    events = client.get("/api/webhook-events", headers=headers).json()
    assert any(e["status"] == "rejected" for e in events)
    assert any(e["signature_valid"] is True for e in events)


def test_soft_contact_merge_preserves_thread_channels(client: TestClient):
    headers = _login(client)
    wa = client.post(
        "/api/simulator/inbound",
        json={
            "channel": "whatsapp",
            "sender_external_id": "+15551112222",
            "sender_name": "Sam WA",
            "sender_phone": "+15551112222",
            "body": "Hi from WhatsApp",
        },
        headers=headers,
    ).json()["message"]
    em = client.post(
        "/api/simulator/inbound",
        json={
            "channel": "email",
            "sender_external_id": "sam@example.com",
            "sender_name": "Sam Email",
            "sender_email": "sam@example.com",
            "body": "Hi from Email",
        },
        headers=headers,
    ).json()["message"]

    contacts = client.get("/api/contacts", headers=headers).json()
    assert len(contacts) == 2
    wa_contact = next(c for c in contacts if c["display_name"] == "Sam WA")
    em_contact = next(c for c in contacts if c["display_name"] == "Sam Email")

    merged = client.post(
        "/api/contacts/merge",
        json={"source_contact_id": em_contact["id"], "target_contact_id": wa_contact["id"]},
        headers=headers,
    )
    assert merged.status_code == 200
    assert em["conversation_id"] in merged.json()["moved_conversation_ids"]

    remaining = client.get("/api/contacts", headers=headers).json()
    assert len(remaining) == 1
    assert remaining[0]["primary_email"] == "sam@example.com"
    assert remaining[0]["conversation_count"] == 2
    channels = {i["channel"] for i in remaining[0]["identities"]}
    assert channels == {"whatsapp", "email"}

    convs = {c["id"]: c for c in client.get("/api/conversations", headers=headers).json()}
    assert convs[wa["conversation_id"]]["channel"] == "whatsapp"
    assert convs[em["conversation_id"]]["channel"] == "email"


def test_whatsapp_24h_window_enforcement(client: TestClient):
    headers = _login(client)
    msg = client.post(
        "/api/simulator/inbound",
        json={
            "channel": "whatsapp",
            "sender_external_id": "+15553334444",
            "body": "Old message",
        },
        headers=headers,
    ).json()["message"]
    conv_id = msg["conversation_id"]

    async def _expire_window():
        async with get_session_factory()() as db:
            await db.execute(
                update(Conversation)
                .where(Conversation.id == conv_id)
                .values(last_inbound_at=utc_now() - timedelta(hours=25))
            )
            await db.commit()

    asyncio.run(_expire_window())

    blocked = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"body": "Free-form reply after 24h"},
        headers=headers,
    )
    assert blocked.status_code == 409

    # Internal notes and templates remain allowed
    note = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"body": "Reminder to send template", "is_internal_note": True},
        headers=headers,
    )
    assert note.status_code == 200

    tpl = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"body": "Template message", "metadata": {"template_name": "order_followup"}},
        headers=headers,
    )
    assert tpl.status_code == 200


def test_websocket_broadcast_to_two_clients(client: TestClient):
    headers = _login(client)
    t1 = client.post("/api/auth/ws-ticket", headers=headers).json()["ticket"]
    t2 = client.post("/api/auth/ws-ticket", headers=headers).json()["ticket"]

    with client.websocket_connect(f"/ws/inbox?ticket={t1}") as ws1, client.websocket_connect(
        f"/ws/inbox?ticket={t2}"
    ) as ws2:
        assert ws1.receive_json()["type"] == "connected"
        assert ws2.receive_json()["type"] == "connected"

        res = client.post(
            "/api/simulator/inbound",
            json={
                "channel": "webchat",
                "sender_external_id": "visitor_42",
                "sender_name": "Live Visitor",
                "body": "Does this hit both tabs live?",
            },
            headers=headers,
        )
        assert res.status_code == 200

        ev1 = ws1.receive_json()
        ev2 = ws2.receive_json()
        assert ev1["type"] == "message.created"
        assert ev2["type"] == "message.created"
        assert ev1["message"]["body"] == "Does this hit both tabs live?"
        assert ev2["message"]["body"] == "Does this hit both tabs live?"


def test_security_helpers():
    secret = {"access_token": "meta-secret-token", "phone_number_id": "123"}
    enc = encrypt_credentials(secret)
    assert "meta-secret-token" not in enc
    assert decrypt_credentials(enc) == secret

    assert is_safe_media_url("https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1")
    assert not is_safe_media_url("http://lookaside.fbsbx.com/insecure")
    assert not is_safe_media_url("https://127.0.0.1/internal")
    assert not is_safe_media_url("https://169.254.169.254/latest/meta-data/")
    assert not is_safe_media_url("https://evil.example.com/payload.png")
