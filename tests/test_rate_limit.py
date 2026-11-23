"""Rate-limiter tests: fixed windows, fail-closed behavior, and real Redis."""

from __future__ import annotations

import os
import uuid

import pytest

from pr_point.core.config import Settings
from pr_point.infrastructure.rate_limit import DisabledRateLimiter, RateLimiter
from pr_point.infrastructure.redis import RedisClient

REDIS_URL = os.environ.get("PR_POINT_TEST_REDIS_URL")

requires_redis = pytest.mark.skipif(
    not REDIS_URL,
    reason="PR_POINT_TEST_REDIS_URL is not set; start Compose services to run this test",
)


class FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.expires: dict[str, int] = {}
        self.fail = False

    async def incr(self, key: str) -> int:
        if self.fail:
            raise ConnectionError("redis down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> bool:
        if self.fail:
            raise ConnectionError("redis down")
        self.expires[key] = seconds
        return True


async def test_fixed_window_allows_limit_then_blocks() -> None:
    redis = FakeRedis()
    limiter = RateLimiter(redis)
    results = [
        await limiter.check(scope="start", subject=7, limit=2, window_seconds=60) for _ in range(3)
    ]
    assert [result.allowed for result in results] == [True, True, False]
    assert results[2].retry_after == 60
    assert results[2].unavailable is False
    assert redis.expires["pr_point:rl:start:7"] == 60


async def test_scopes_and_subjects_are_isolated() -> None:
    limiter = RateLimiter(FakeRedis())
    assert (await limiter.check(scope="start", subject=1, limit=1, window_seconds=60)).allowed
    assert not (await limiter.check(scope="start", subject=1, limit=1, window_seconds=60)).allowed
    assert (await limiter.check(scope="verify", subject=1, limit=1, window_seconds=60)).allowed
    assert (await limiter.check(scope="start", subject=2, limit=1, window_seconds=60)).allowed


async def test_redis_failure_fails_closed() -> None:
    redis = FakeRedis()
    redis.fail = True
    result = await RateLimiter(redis).check(scope="start", subject=1, limit=10, window_seconds=30)
    assert not result.allowed
    assert result.unavailable
    assert result.retry_after == 30


async def test_missing_redis_fails_closed() -> None:
    result = await RateLimiter(None).check(scope="start", subject=1, limit=10, window_seconds=30)
    assert not result.allowed and result.unavailable


async def test_disabled_limiter_is_explicitly_permissive() -> None:
    result = await DisabledRateLimiter().check(
        scope="start", subject=1, limit=10, window_seconds=30
    )
    assert result.allowed


def test_rate_limits_are_configurable() -> None:
    custom = Settings(
        _env_file=None,
        rate_limit_start_per_minute=3,
        rate_limit_verify_per_minute=4,
        rate_limit_confirm_per_minute=8,
        rate_limit_report_per_hour=5,
        rate_limit_hide_per_minute=6,
        rate_limit_callback_per_minute=7,
        view_post_confirm_delay_seconds=12,
    )
    assert custom.rate_limit_start_per_minute == 3
    assert custom.rate_limit_verify_per_minute == 4
    assert custom.rate_limit_confirm_per_minute == 8
    assert custom.rate_limit_report_per_hour == 5
    assert custom.rate_limit_hide_per_minute == 6
    assert custom.rate_limit_callback_per_minute == 7
    assert custom.view_post_confirm_delay_seconds == 12


@requires_redis
async def test_real_redis_enforces_window() -> None:
    settings = Settings(_env_file=None, redis_url=REDIS_URL)
    client = RedisClient(settings)
    scope = f"test:{uuid.uuid4().hex}"
    try:
        limiter = RateLimiter(client.client)
        first = await limiter.check(scope=scope, subject=1, limit=2, window_seconds=30)
        second = await limiter.check(scope=scope, subject=1, limit=2, window_seconds=30)
        third = await limiter.check(scope=scope, subject=1, limit=2, window_seconds=30)
        assert first.allowed and second.allowed
        assert not third.allowed
        assert third.retry_after == 30
    finally:
        keys = [key async for key in client.client.scan_iter(match=f"pr_point:rl:{scope}:*")]
        if keys:
            await client.client.delete(*keys)
        await client.close()


@requires_redis
async def test_real_redis_enforces_confirm_scope() -> None:
    settings = Settings(_env_file=None, redis_url=REDIS_URL)
    client = RedisClient(settings)
    scope = f"confirm-test:{uuid.uuid4().hex}"
    try:
        limiter = RateLimiter(client.client)
        assert (await limiter.check(scope=scope, subject=5, limit=1, window_seconds=30)).allowed
        blocked = await limiter.check(scope=scope, subject=5, limit=1, window_seconds=30)
        assert not blocked.allowed and not blocked.unavailable
    finally:
        keys = [key async for key in client.client.scan_iter(match=f"pr_point:rl:{scope}:*")]
        if keys:
            await client.client.delete(*keys)
        await client.close()
