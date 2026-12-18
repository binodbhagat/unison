import asyncio
import json
import logging
import uuid
from collections import defaultdict
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)


class EventBus:
    """
    Pub/Sub abstraction supporting multi-worker Redis Pub/Sub in production
    and zero-dependency asyncio in-memory fan-out in local dev.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._redis = None
        self._pubsub = None
        self._listener_task: asyncio.Task | None = None
        self._redis_enabled = False
        self._instance_id = uuid.uuid4().hex[:8]

    async def start(self) -> None:
        redis_url = get_settings().redis_url
        if not redis_url:
            logger.info("REDIS_URL not configured — using in-memory EventBus")
            return
        try:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(redis_url, decode_responses=True)
            await self._redis.ping()
            self._pubsub = self._redis.pubsub()
            await self._pubsub.psubscribe("inbox:ws:*", "widget:conv:*")
            self._listener_task = asyncio.create_task(self._redis_listen_loop())
            self._redis_enabled = True
            logger.info("EventBus connected to Redis Pub/Sub at %s", redis_url)
        except Exception as exc:
            logger.warning("Redis unavailable (%s) — falling back to in-memory EventBus", exc)
            self._redis = None
            self._pubsub = None
            self._redis_enabled = False

    async def _redis_listen_loop(self) -> None:
        assert self._pubsub is not None
        try:
            async for message in self._pubsub.listen():
                if message.get("type") != "pmessage":
                    continue
                topic = message.get("channel")
                raw = message.get("data")
                if not topic or not isinstance(raw, str):
                    continue
                try:
                    envelope = json.loads(raw)
                except ValueError:
                    continue
                # Skip messages we already fanned out locally in this process
                if envelope.get("_origin") == self._instance_id:
                    continue
                payload = envelope.get("event")
                if isinstance(payload, dict):
                    self._fanout_local(topic, payload)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Redis Pub/Sub listener loop terminated unexpectedly")

    async def stop(self) -> None:
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
            self._listener_task = None
        if self._pubsub is not None:
            await self._pubsub.aclose()
            self._pubsub = None
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None
        self._redis_enabled = False

    @property
    def backend(self) -> str:
        return "redis" if self._redis_enabled else "memory"

    def _fanout_local(self, topic: str, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for queue in list(self._subscribers.get(topic, set())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                dead.append(queue)
        for queue in dead:
            self._subscribers[topic].discard(queue)

    async def publish(self, topic: str, event: dict[str, Any]) -> None:
        self._fanout_local(topic, event)
        if self._redis_enabled and self._redis is not None:
            envelope = {"_origin": self._instance_id, "event": event}
            await self._redis.publish(topic, json.dumps(envelope, default=str))

    def subscribe_local(self, topic: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._subscribers[topic].add(queue)
        return queue

    def unsubscribe_local(self, topic: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers[topic].discard(queue)
        if not self._subscribers[topic]:
            self._subscribers.pop(topic, None)


event_bus = EventBus()


def workspace_topic(workspace_id: str) -> str:
    return f"inbox:ws:{workspace_id}"


def widget_topic(conversation_id: str) -> str:
    return f"widget:conv:{conversation_id}"
