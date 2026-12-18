import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.adapters.email import EmailAdapter, resolve_email_thread_id, sanitize_email_html
from app.adapters.meta import MetaAdapter
from app.adapters.tiktok import TikTokAdapter
from app.config import get_settings
from app.db.seed import seed_default_workspace
from app.db.session import configure_database, get_session_factory, init_db
from app.main import create_app
from app.services.media import archive_remote_media, resolve_local_media_path
from app.services.security import compute_hmac_sha256


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_all_phases.db"
    configure_database(f"sqlite+aiosqlite:///{db_path}")

    async def _prep():
        await init_db()
        async with get_session_factory()() as db:
            await seed_default_workspace(db)

    asyncio.run(_prep())
    with TestClient(create_app()) as c:
        yield c


def _login(client: TestClient) -> dict[str, str]:
    s = get_settings()
    res = client.post("/api/auth/login", json={"email": s.default_admin_email, "password": s.default_admin_password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_phase2_widget_bidirectional_and_no_note_leak(client: TestClient):
    assert client.get("/widget-demo").status_code == 200
    assert client.get("/static/widget/socify-widget.js").status_code == 200

    sess = client.post("/api/widget/session", json={"name": "Maya"}).json()
    token = sess["visitor_token"]

    sent = client.post(
        "/api/widget/messages",
        json={"visitor_token": token, "name": "Maya", "email": "maya@shop.test", "body": "Hi there!"},
    ).json()
    conv_id = sent["conversation_id"]

    headers = _login(client)
    with client.websocket_connect(f"/ws/widget?visitor_token={token}&conversation_id={conv_id}") as ws:
        assert ws.receive_json()["type"] == "connected"

        # Internal note MUST NOT leak to visitor WebSocket
        client.post(
            f"/api/conversations/{conv_id}/messages",
            json={"body": "Secret agent note", "is_internal_note": True},
            headers=headers,
        )
        # Public agent reply MUST arrive immediately
        client.post(
            f"/api/conversations/{conv_id}/messages",
            json={"body": "Hello Maya! How can I help?"},
            headers=headers,
        )
        ev = ws.receive_json()
        assert ev["type"] == "message.created"
        assert ev["message"]["body"] == "Hello Maya! How can I help?"
        assert ev["message"]["is_internal_note"] is False


def test_phase2_email_threading_and_sanitization(client: TestClient):
    raw_html = (
        '<p>Hello</p><script>alert(1)</script><iframe src="https://evil.test"></iframe>'
        '<img src="https://track.test/p.gif" width="1" height="1">'
        '<a href="javascript:alert(2)">Bad</a><a href="https://ok.test">Good</a>'
    )
    clean = sanitize_email_html(raw_html)
    assert "script" not in clean.lower()
    assert "iframe" not in clean.lower()
    assert "track.test" not in clean
    assert "javascript:" not in clean
    assert "https://ok.test" in clean

    assert resolve_email_thread_id("<m3@x>", "<m2@x>", "<m1@x> <m2@x>") == "<m1@x>"

    async def _parse():
        adapter = EmailAdapter()
        e1, _ = await adapter.parse_inbound(
            {
                "from": "Bob <bob@example.com>",
                "subject": "Order #42",
                "message_id": "<root@example.com>",
                "body_text": "Where is order 42?",
            }
        )
        e2, _ = await adapter.parse_inbound(
            {
                "from": "Bob <bob@example.com>",
                "subject": "Re: Order #42",
                "message_id": "<reply1@example.com>",
                "in_reply_to": "<root@example.com>",
                "references": "<root@example.com>",
                "body_text": "Following up!",
            }
        )
        return e1[0], e2[0]

    e1, e2 = asyncio.run(_parse())
    assert e1.external_thread_id == e2.external_thread_id == "<root@example.com>"

    # Signed email webhook ingestion attaches both replies to the exact same conversation
    headers = _login(client)
    secret = get_settings().email_webhook_secret
    event_ids = []
    for payload in [
        {"from": "bob@example.com", "subject": "Order #42", "message_id": "<root@ex.com>", "body_text": "First"},
        {
            "from": "bob@example.com",
            "subject": "Re: Order #42",
            "message_id": "<rep2@ex.com>",
            "in_reply_to": "<root@ex.com>",
            "body_text": "Second",
        },
    ]:
        raw = json.dumps(payload).encode()
        sig = compute_hmac_sha256(secret, raw)
        res = client.post(
            "/webhooks/email",
            content=raw,
            headers={"Content-Type": "application/json", "X-Socify-Signature": sig},
        )
        assert res.status_code == 200
        event_ids.append(res.json()["webhook_event_id"])

    # Ensure deterministic processing (also exercises Phase 4 webhook replay endpoint)
    for eid in event_ids:
        rep = client.post(f"/api/webhook-events/{eid}/replay", headers=headers)
        assert rep.status_code == 200
        assert rep.json()["status"] == "processed"

    convs = [c for c in client.get("/api/conversations", headers=headers).json() if c["channel"] == "email"]
    assert len(convs) == 1
    msgs = client.get(f"/api/conversations/{convs[0]['id']}/messages", headers=headers).json()
    assert len(msgs) == 2


def test_phase3_meta_all_three_channels_and_media_guards():
    adapter = MetaAdapter()

    async def _run():
        ig_in, _ = await adapter.parse_inbound(
            {
                "object": "instagram",
                "entry": [
                    {
                        "id": "ig_biz_1",
                        "messaging": [
                            {"sender": {"id": "ig_user_1234"}, "message": {"mid": "m_echo", "is_echo": True, "text": "skip"}},
                            {"sender": {"id": "ig_user_5678"}, "timestamp": 1700000000000, "message": {"mid": "m_ig_1", "text": "DM from IG!"}},
                        ],
                    }
                ],
            }
        )
        fb_in, _ = await adapter.parse_inbound(
            {
                "object": "page",
                "entry": [
                    {
                        "id": "pg_1",
                        "messaging": [
                            {"sender": {"id": "fb_user_9999"}, "timestamp": 1700000000000, "message": {"mid": "m_fb_1", "text": "DM from Messenger!"}},
                        ],
                    }
                ],
            }
        )
        wa_in, wa_st = await adapter.parse_inbound(
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "metadata": {"phone_number_id": "pn_1"},
                                    "contacts": [{"wa_id": "15550001", "profile": {"name": "Dana"}}],
                                    "messages": [{"id": "wamid.1", "from": "15550001", "timestamp": "1700000000", "type": "image", "image": {"id": "med_9", "mime_type": "image/jpeg", "caption": "Receipt"}}],
                                    "statuses": [{"id": "wamid.1", "status": "delivered"}],
                                }
                            }
                        ]
                    }
                ],
            }
        )
        return ig_in, fb_in, wa_in, wa_st

    ig_in, fb_in, wa_in, wa_st = asyncio.run(_run())
    assert len(ig_in) == 1 and ig_in[0].channel == "instagram" and ig_in[0].body == "DM from IG!"
    assert len(fb_in) == 1 and fb_in[0].channel == "messenger" and fb_in[0].body == "DM from Messenger!"
    assert len(wa_in) == 1 and wa_in[0].attachments[0].storage_key == "med_9"
    assert len(wa_st) == 1 and wa_st[0].status == "delivered"

    # SSRF & traversal guards
    with pytest.raises(ValueError):
        asyncio.run(archive_remote_media("http://127.0.0.1/secret"))
    assert resolve_local_media_path("../config.py") is None


def test_phase4_assignment_reopen_and_replay(client: TestClient):
    headers = _login(client)
    users = client.get("/api/users", headers=headers).json()
    assert len(users) >= 1
    agent_id = users[0]["id"]

    msg = client.post(
        "/api/simulator/inbound",
        json={"channel": "whatsapp", "sender_external_id": "+15558881111", "body": "Initial"},
        headers=headers,
    ).json()["message"]
    conv_id = msg["conversation_id"]

    upd = client.patch(
        f"/api/conversations/{conv_id}",
        json={"status": "closed", "assigned_agent_id": agent_id, "reset_unread": True},
        headers=headers,
    ).json()
    assert upd["status"] == "closed"
    assert upd["assigned_agent_id"] == agent_id
    assert upd["unread_count"] == 0

    # New inbound message re-opens closed conversation automatically
    client.post(
        "/api/simulator/inbound",
        json={"channel": "whatsapp", "sender_external_id": "+15558881111", "body": "Reopen me!"},
        headers=headers,
    )
    convs = {c["id"]: c for c in client.get("/api/conversations", headers=headers).json()}
    assert convs[conv_id]["status"] == "open"
    assert convs[conv_id]["unread_count"] == 1


def test_phase5_voice_call_logs_and_timeline(client: TestClient):
    headers = _login(client)
    assert client.get("/api/voice/status", headers=headers).status_code == 200
    assert client.post("/api/voice/token", headers=headers).status_code == 200

    res = client.post(
        "/api/voice/calls",
        json={
            "direction": "inbound",
            "from_number": "+15554443333",
            "to_number": "+15550001000",
            "status": "completed",
            "duration_seconds": 120,
            "transcript": "Confirmed delivery address.",
        },
        headers=headers,
    ).json()
    conv_id = res["conversation_id"]

    calls = client.get("/api/voice/calls", headers=headers).json()
    assert len(calls) == 1 and calls[0]["duration_seconds"] == 120

    msgs = client.get(f"/api/conversations/{conv_id}/messages", headers=headers).json()
    assert msgs[0]["message_type"] == "call_event"
    assert "120s" in msgs[0]["body"]


def test_phase6_tiktok_adapter_and_7_channel_status(client: TestClient):
    adapter = TikTokAdapter()

    async def _parse():
        dm, _ = await adapter.parse_inbound(
            {"event": "direct_message", "content": {"message_id": "tt1", "from_user_id": "u_99", "text": "Price please?"}}
        )
        cm, _ = await adapter.parse_inbound(
            {"event": "video_comment", "content": {"comment_id": "c1", "video_id": "v_77", "user_id": "u_88", "username": "viewer", "text": "Available in black?"}}
        )
        return dm[0], cm[0]

    dm, cm = asyncio.run(_parse())
    assert dm.channel == "tiktok" and dm.body == "Price please?"
    assert cm.channel == "tiktok_comment" and cm.external_thread_id == "video_v_77"

    headers = _login(client)
    statuses = {c["channel"]: c for c in client.get("/api/channels/status", headers=headers).json()}
    assert set(statuses.keys()) == {"webchat", "email", "whatsapp", "instagram", "messenger", "voice", "tiktok"}
    assert statuses["webchat"]["status"] == "live"
    assert statuses["tiktok"]["status"] == "awaiting_approval"
