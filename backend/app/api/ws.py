import asyncio
import json

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from app.services.event_bus import event_bus, workspace_topic
from app.services.security import decode_access_token

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/inbox")
async def inbox_websocket(
    websocket: WebSocket,
    ticket: str | None = Query(default=None),
) -> None:
    """Real-time agent inbox WebSocket authenticated via short-lived ticket."""
    payload = decode_access_token(ticket, expected_type="ws_ticket") if ticket else None
    if payload is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    workspace_id = payload["ws"]
    user_id = payload["sub"]
    topic = workspace_topic(workspace_id)

    await websocket.accept()
    queue = event_bus.subscribe_local(topic)
    await websocket.send_json({"type": "connected", "workspace_id": workspace_id, "user_id": user_id})

    async def _sender() -> None:
        while True:
            event = await queue.get()
            await websocket.send_json(event)

    async def _receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            event_type = msg.get("type")
            if event_type in {"typing.started", "typing.stopped", "presence.viewing"}:
                await event_bus.publish(
                    topic,
                    {
                        "type": event_type,
                        "conversation_id": msg.get("conversation_id"),
                        "user_id": user_id,
                    },
                )
            elif event_type == "ping":
                await websocket.send_json({"type": "pong"})

    sender_task = asyncio.create_task(_sender())
    receiver_task = asyncio.create_task(_receiver())
    try:
        done, pending = await asyncio.wait(
            {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        for task in done:
            if not task.cancelled() and isinstance(task.exception(), WebSocketDisconnect):
                break
    except WebSocketDisconnect:
        pass
    finally:
        sender_task.cancel()
        receiver_task.cancel()
        event_bus.unsubscribe_local(topic, queue)
