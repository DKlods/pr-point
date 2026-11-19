"""Worker process: heartbeat loop and graceful shutdown.

Phase 1 intentionally has no jobs. Phase 2+ registers outbox/notification
handlers; the loop and shutdown contract stay the same.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pr_point.core.shutdown import install_stop_handlers
from pr_point.infrastructure.db import Database
from pr_point.infrastructure.redis import RedisClient

if TYPE_CHECKING:
    from pr_point.core.config import Settings

logger = logging.getLogger(__name__)

HEARTBEAT_KEY = "pr_point:worker:heartbeat"


class WorkerDependencyError(RuntimeError):
    """PostgreSQL or Redis was not reachable at startup."""


async def _heartbeat(redis_client: RedisClient, ttl: int) -> None:
    await redis_client.client.set(HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=ttl)
    logger.info("worker.heartbeat key=%s ttl=%s", HEARTBEAT_KEY, ttl)


async def _run(settings: Settings, stop_event: asyncio.Event) -> None:
    database = Database(settings)
    redis_client = RedisClient(settings)
    try:
        try:
            await database.ping()
            await redis_client.ping()
        except Exception as exc:
            raise WorkerDependencyError(
                "PostgreSQL or Redis is unreachable. Start the Compose services "
                "and check DATABASE_URL/REDIS_URL."
            ) from exc

        logger.info("worker.started")
        while not stop_event.is_set():
            await _heartbeat(redis_client, settings.worker_heartbeat_ttl_seconds)
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.worker_heartbeat_seconds,
                )
            except TimeoutError:
                continue
    finally:
        await database.close()
        await redis_client.close()
        logger.info("worker.stopped")


async def run_worker(settings: Settings) -> None:
    stop_event = asyncio.Event()
    restore_handlers = install_stop_handlers(stop_event)
    try:
        await _run(settings, stop_event)
    finally:
        restore_handlers()
