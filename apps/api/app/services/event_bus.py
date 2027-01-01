"""Real-time job & worker event bus (Redis Pub/Sub with in-process memory mode for tests)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import redis
import redis.asyncio as aioredis

from app.config import get_settings

logger = logging.getLogger("vlsi.events")


def _channel_for_job(job_id: str) -> str:
    return f"vlsi:job:{job_id}"


def _channel_for_project(project_id: str) -> str:
    return f"vlsi:project:{project_id}"


def _channel_for_org(org_id: str) -> str:
    return f"vlsi:org:{org_id}"


class EventBus:
    def __init__(self) -> None:
        self._memory_subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish_sync(self, channels: list[str], payload: dict[str, Any]) -> None:
        payload.setdefault("timestamp", datetime.now(UTC).isoformat())
        settings = get_settings()

        if settings.event_bus_backend == "redis":
            try:
                client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2)
                encoded = json.dumps(payload, default=str)
                for channel in channels:
                    client.publish(channel, encoded)
                client.close()
                return
            except Exception as exc:
                logger.warning(
                    "Redis event publish failed (%s); falling back to local bus", type(exc).__name__
                )

        # In-process delivery for local dev / tests
        for channel in channels:
            queues = list(self._memory_subscribers.get(channel, ()))
            for queue in queues:
                if self._loop and self._loop.is_running():
                    self._loop.call_soon_threadsafe(self._safe_put, queue, payload)
                else:
                    self._safe_put(queue, payload)

    @staticmethod
    def _safe_put(queue: asyncio.Queue[dict[str, Any]], payload: dict[str, Any]) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(payload)

    async def subscribe(self, channels: list[str]) -> AsyncIterator[dict[str, Any]]:
        self._loop = asyncio.get_running_loop()
        settings = get_settings()

        if settings.event_bus_backend == "redis":
            try:
                client = aioredis.from_url(settings.redis_url, socket_connect_timeout=2)
                pubsub = client.pubsub()
                await pubsub.subscribe(*channels)
                try:
                    async for message in pubsub.listen():
                        if message.get("type") == "message":
                            raw = message.get("data")
                            if isinstance(raw, (bytes, str)):
                                yield json.loads(raw)
                finally:
                    await pubsub.unsubscribe(*channels)
                    await pubsub.close()
                    await client.aclose()
                return
            except Exception as exc:
                logger.warning("Redis subscribe failed (%s); using local bus", type(exc).__name__)

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        for channel in channels:
            self._memory_subscribers[channel].add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            for channel in channels:
                self._memory_subscribers[channel].discard(queue)


event_bus = EventBus()


def emit_job_ws_event(
    *,
    job_id: str,
    org_id: str,
    event: str,
    status: str | None = None,
    sequence_number: int | None = None,
    level: str | None = None,
    message: str | None = None,
    payload: dict[str, Any] | None = None,
    project_id: str | None = None,
) -> None:
    msg: dict[str, Any] = {
        "channel": "job",
        "event": event,
        "job_id": job_id,
        "status": status,
        "sequence_number": sequence_number,
        "level": level,
        "message": message,
        "payload": payload or {},
        "timestamp": datetime.now(UTC).isoformat(),
    }
    channels = [_channel_for_job(job_id)]
    if project_id:
        channels.append(_channel_for_project(project_id))
    else:
        channels.append(_channel_for_org(org_id))
    event_bus.publish_sync(channels, msg)


def emit_worker_ws_event(
    *,
    worker_id: str,
    org_id: str | None,
    event: str,
    status: str,
    payload: dict[str, Any] | None = None,
) -> None:
    msg: dict[str, Any] = {
        "channel": "worker",
        "event": event,
        "worker_id": worker_id,
        "status": status,
        "payload": payload or {},
        "timestamp": datetime.now(UTC).isoformat(),
    }
    channels = [_channel_for_org(org_id)] if org_id else ["vlsi:system:workers"]
    event_bus.publish_sync(channels, msg)


def job_channel(job_id: str) -> str:
    return _channel_for_job(job_id)


def project_channel(project_id: str) -> str:
    return _channel_for_project(project_id)


def org_channel(org_id: str) -> str:
    return _channel_for_org(org_id)
