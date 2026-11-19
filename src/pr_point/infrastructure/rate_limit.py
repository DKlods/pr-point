"""Redis-backed fixed-window rate limiting.

PostgreSQL remains authoritative for money and state. This limiter only protects
Telegram/API entry points. When Redis is unavailable it fails closed, because an
uncontrolled Telegram traffic burst is worse than a temporary retry message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)


class RedisLike(Protocol):
    async def incr(self, key: str) -> int: ...

    async def expire(self, key: str, seconds: int) -> bool: ...


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int = 0
    retry_after: int | None = None
    unavailable: bool = False


class RateLimiter:
    def __init__(self, redis: RedisLike | None) -> None:
        self._redis = redis

    async def check(
        self, *, scope: str, subject: str | int, limit: int, window_seconds: int
    ) -> RateLimitResult:
        if self._redis is None:
            return RateLimitResult(allowed=False, retry_after=window_seconds, unavailable=True)
        key = f"pr_point:rl:{scope}:{subject}"
        try:
            count = await self._redis.incr(key)
            if count == 1:
                await self._redis.expire(key, window_seconds)
        except Exception:
            logger.warning("rate_limit.redis_unavailable scope=%s", scope, exc_info=True)
            return RateLimitResult(allowed=False, retry_after=window_seconds, unavailable=True)
        if count > limit:
            return RateLimitResult(allowed=False, retry_after=window_seconds)
        return RateLimitResult(allowed=True, remaining=max(0, limit - count))


class DisabledRateLimiter:
    """Explicit test/dry-run limiter; production wiring always uses Redis."""

    async def check(
        self, *, scope: str, subject: str | int, limit: int, window_seconds: int
    ) -> RateLimitResult:
        return RateLimitResult(allowed=True, remaining=limit)
