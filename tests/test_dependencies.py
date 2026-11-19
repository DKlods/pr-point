"""Live dependency smoke tests.

These are skipped, not faked, when no test URLs are configured. CI supplies
the Compose services; a developer can do the same with ``docker compose up -d
postgres redis``.
"""

from __future__ import annotations

import os

import pytest

from pr_point.core.config import Settings
from pr_point.infrastructure.db import Database
from pr_point.infrastructure.redis import RedisClient

DATABASE_URL = os.environ.get("PR_POINT_TEST_DATABASE_URL")
REDIS_URL = os.environ.get("PR_POINT_TEST_REDIS_URL")

requires_postgres = pytest.mark.skipif(
    not DATABASE_URL,
    reason="PR_POINT_TEST_DATABASE_URL is not set; start Compose services to run this test",
)
requires_redis = pytest.mark.skipif(
    not REDIS_URL,
    reason="PR_POINT_TEST_REDIS_URL is not set; start Compose services to run this test",
)


@requires_postgres
async def test_postgres_ping() -> None:
    settings = Settings(_env_file=None, database_url=DATABASE_URL)
    database = Database(settings)
    try:
        await database.ping()
    finally:
        await database.close()


@requires_redis
async def test_redis_ping() -> None:
    settings = Settings(_env_file=None, redis_url=REDIS_URL)
    client = RedisClient(settings)
    try:
        await client.ping()
        await client.client.set("pr_point:test:smoke", "ok", ex=30)
        assert await client.client.get("pr_point:test:smoke") == "ok"
    finally:
        await client.close()
