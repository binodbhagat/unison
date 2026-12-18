import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.api import webchat as webchat_api
from app.config import get_settings
from app.db.models import ChannelAccount, Message, Workspace
from app.db.seed import seed_default_workspace
from app.db.session import configure_database, get_session_factory, init_db
from app.main import create_app
from app.schemas.canonical import CanonicalInboundEvent
from app.services.messaging import create_outbound_message, ingest_canonical_inbound
from app.services.security import compute_hmac_sha256, encrypt_credentials
from app.workers.tasks import dispatch_outbound_message


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_hardening.db"
    configure_database(f"sqlite+aiosqlite:///{db_path}")
    webchat_api._rate_buckets.clear()

    async def _prep():
        await init_db()
        async with get_session_factory()() as db:
            await seed_default_workspace(db)

    asyncio.run(_prep())
    with TestClient(create_app()) as c:
        yield c


def _login(client: TestClient) -> dict[str, str]:
    s = get_settings()
    res = client.post(
        "/api/auth/login",
        json={"email": s.default_admin_email, "password": s.default_admin_password},
    )
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_outbound_dispatch_meta_and_tiktok_failure(client: TestClient):
    async def _run():
        factory = get_session_factory()
        async with factory() as db:
            ws = (await db.execute(select(Workspace))).scalar_one()

            # WhatsApp outbound (no live Meta token -> dev-mode ok -> status='sent')
            wa_in, _ = await ingest_canonical_inbound(
                db,
                ws.id,
                CanonicalInboundEvent(
                    channel="whatsapp",
                    external_account_id="wa-sandbox",
                    external_message_id="wamid.DISPATCH_1",
                    sender_external_id="+15551110001",
                    body="Hi WA",
                ),
            )
            wa_out, _ = await create_outbound_message(
                db,
                workspace_id=ws.id,
                conversation_id=wa_in.conversation_id,
                author_user_id=None,
                body="Reply via MetaAdapter",
            )
            await dispatch_outbound_message(None, wa_out.id)

            # TikTok outbound (no token -> ok=False -> status='failed' + error_message)
            tt_in, _ = await ingest_canonical_inbound(
                db,
                ws.id,
                CanonicalInboundEvent(
                    channel="tiktok",
                    external_account_id="tiktok-default",
                    external_message_id="tt.DISPATCH_1",
                    sender_external_id="tt_user_99",
                    body="Hi TT",
                ),
            )
            tt_out, _ = await create_outbound_message(
                db,
                workspace_id=ws.id,
                conversation_id=tt_in.conversation_id,
                author_user_id=None,
                body="Reply via TikTokAdapter",
            )
            await dispatch_outbound_message(None, tt_out.id)

            await db.refresh(wa_out)
            await db.refresh(tt_out)
            return wa_out, tt_out

    wa_out, tt_out = asyncio.run(_run())
    assert wa_out.status == "sent"
    assert wa_out.sent_at is not None
    assert tt_out.status == "failed"
    assert tt_out.failed_at is not None
    assert "TikTok" in (tt_out.metadata_json or {}).get("error_message", "")


def test_webhook_routes_to_matching_tenant_workspace(client: TestClient):
    async def _seed_second_workspace():
        async with get_session_factory()() as db:
            ws2 = Workspace(name="Tenant Two", slug="tenant-two")
            db.add(ws2)
            await db.flush()
            db.add(
                ChannelAccount(
                    workspace_id=ws2.id,
                    channel="tiktok",
                    external_account_id="biz_tenant_2",
                    name="Tenant 2 TikTok",
                    encrypted_credentials=encrypt_credentials({"note": "isolated"}),
                    is_active=True,
                )
            )
            await db.commit()
            return ws2.id

    ws2_id = asyncio.run(_seed_second_workspace())
    raw = json.dumps(
        {
            "event": "direct_message",
            "business_id": "biz_tenant_2",
            "content": {"message_id": "tt_t2_1", "from_user_id": "u_2", "text": "Hello Tenant 2"},
        }
    ).encode()
    sig = compute_hmac_sha256(get_settings().tiktok_bsp_webhook_secret, raw)
    res = client.post(
        "/webhooks/tiktok",
        content=raw,
        headers={"Content-Type": "application/json", "X-TikTok-Signature": sig},
    )
    assert res.status_code == 200
    assert res.json()["workspace_id"] == ws2_id


def test_widget_ws_ownership_and_rate_limit(client: TestClient):
    sess = client.post("/api/widget/session", json={"name": "Owner"}).json()
    owner_token = sess["visitor_token"]
    sent = client.post(
        "/api/widget/messages",
        json={"visitor_token": owner_token, "name": "Owner", "body": "Hello"},
    ).json()
    conv_id = sent["conversation_id"]

    # Spoofed visitor_token MUST be rejected on /ws/widget
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/widget?visitor_token=spoofed_token_999&conversation_id={conv_id}"
        ) as ws:
            ws.receive_json()

    # Real owner connects cleanly
    with client.websocket_connect(
        f"/ws/widget?visitor_token={owner_token}&conversation_id={conv_id}"
    ) as ws:
        assert ws.receive_json()["type"] == "connected"

    # Trigger sliding-window rate limit (>30 msgs / 60s)
    status_codes = [
        client.post(
            "/api/widget/messages",
            json={"visitor_token": owner_token, "body": f"msg {i}"},
        ).status_code
        for i in range(31)
    ]
    assert 429 in status_codes
