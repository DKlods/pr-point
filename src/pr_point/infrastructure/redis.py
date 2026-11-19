"""Redis client lifecycle.

Redis is used for FSM state, caches, rate limits, and worker locks. It is never
a source of truth for Points.
"""

from __future__ import annotations

import logging

from redis.asyncio import Redis

from pr_point.core.config import Settings

logger = logging.getLogger(__name__)


class RedisClient:
    def __init__(self, settings: Settings) -> None:
        self._client: Redis = Redis.from_url(
            settings.redis_url.get_secret_value(),
            max_connections=settings.redis_max_connections,
            socket_connect_timeout=settings.startup_timeout_seconds,
            socket_timeout=settings.startup_timeout_seconds,
            decode_responses=True,
        )

    @property
    def client(self) -> Redis:
        return self._client

    async def ping(self) -> None:
        await self._client.ping()

    async def close(self) -> None:
        await self._client.aclose()
        logger.info("redis.closed")
