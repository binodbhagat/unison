import asyncio
import base64
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from app.adapters.email_imap import parse_rfc5322_email
from app.config import get_settings
from app.db.seed import seed_default_workspace
from app.db.session import configure_database, get_session_factory, init_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_features.db"
    configure_database(f"sqlite+aiosqlite:///{db_path}")
    get_settings().local_media_dir = str(tmp_path / "media")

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


def test_team_management_and_rbac(client: TestClient):
    admin_hdr = _login(client)
    created = client.post(
        "/api/users",
        json={
            "email": "agent1@socify.local",
            "full_name": "Agent One",
            "password": "password123",
            "role": "agent",
        },
        headers=admin_hdr,
    )
    assert created.status_code == 201
    agent_id = created.json()["id"]

    # New agent can sign in, but cannot create other users (RBAC 403)
    agent_hdr = _login(client, "agent1@socify.local", "password123")
    denied = client.post(
        "/api/users",
        json={
            "email": "agent2@socify.local",
            "full_name": "Agent Two",
            "password": "password123",
            "role": "agent",
        },
        headers=agent_hdr,
    )
    assert denied.status_code == 403

    # Admin can deactivate agent
    upd = client.patch(f"/api/users/{agent_id}", json={"is_active": False}, headers=admin_hdr)
    assert upd.status_code == 200
    assert upd.json()["is_active"] is False


def test_conversation_search_and_canned_replies(client: TestClient):
    hdr = _login(client)
    client.post(
        "/api/simulator/inbound",
        json={"channel": "whatsapp", "sender_external_id": "+15551", "sender_name": "Alice", "body": "Checking invoice 7788"},
        headers=hdr,
    )
    client.post(
        "/api/simulator/inbound",
        json={"channel": "email", "sender_external_id": "carol@ex.com", "sender_name": "Carol", "body": "Need password reset"},
        headers=hdr,
    )

    hits = client.get("/api/conversations", params={"q": "invoice 7788"}, headers=hdr).json()
    assert len(hits) == 1 and hits[0]["contact_name"] == "Alice"

    # Canned replies seeded + CRUD
    seeded = client.get("/api/canned-replies", headers=hdr).json()
    assert any(r["shortcode"] == "greeting" for r in seeded)

    new_cr = client.post(
        "/api/canned-replies",
        json={"shortcode": "refund", "title": "Refund Policy", "body": "Refunds process in 3-5 business days."},
        headers=hdr,
    )
    assert new_cr.status_code == 201
    cr_id = new_cr.json()["id"]
    assert client.delete(f"/api/canned-replies/{cr_id}", headers=hdr).json()["deleted"] is True


def test_media_upload_and_attach_to_reply(client: TestClient):
    hdr = _login(client)
    bad = client.post(
        "/api/media/upload",
        json={"filename": "hack.exe", "content_type": "application/x-msdownload", "data_base64": base64.b64encode(b"MZ").decode()},
        headers=hdr,
    )
    assert bad.status_code == 400

    b64 = base64.b64encode(b"hello attachment").decode()
    up = client.post(
        "/api/media/upload",
        json={"filename": "note.txt", "content_type": "text/plain", "data_base64": b64},
        headers=hdr,
    )
    assert up.status_code == 200
    att = up.json()
    assert att["url"].startswith("/api/media/")
    assert client.get(att["url"]).content == b"hello attachment"

    msg = client.post(
        "/api/simulator/inbound",
        json={"channel": "webchat", "sender_external_id": "vis_att", "body": "Send file"},
        headers=hdr,
    ).json()["message"]
    sent = client.post(
        f"/api/conversations/{msg['conversation_id']}/messages",
        json={"body": "Here is your file", "attachments": [att]},
        headers=hdr,
    ).json()["message"]
    assert len(sent["attachments"]) == 1
    assert sent["attachments"][0]["filename"] == "note.txt"


def test_rfc5322_imap_email_parser():
    em = EmailMessage()
    em["From"] = "Customer <cust@example.com>"
    em["To"] = "support@socify.local"
    em["Subject"] = "Re: Broken zipper"
    em["Message-ID"] = "<m2@example.com>"
    em["In-Reply-To"] = "<m1@example.com>"
    em["References"] = "<m1@example.com>"
    em.set_content("Sending a quick follow-up.")

    parsed = parse_rfc5322_email(em.as_bytes())
    assert parsed["message_id"] == "<m2@example.com>"
    assert parsed["in_reply_to"] == "<m1@example.com>"
    assert "follow-up" in parsed["body_text"]
