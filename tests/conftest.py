"""Shared test fixtures.

Every test runs with a clean environment and a temporary working directory so
a developer's real ``.env`` can never influence assertions.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator

import pytest

SETTINGS_ENV_VARS = (
    "ENVIRONMENT",
    "BOT_TOKEN",
    "DATABASE_URL",
    "REDIS_URL",
    "LOG_LEVEL",
    "LOG_JSON",
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "DB_POOL_SIZE",
    "DB_MAX_OVERFLOW",
    "DB_POOL_TIMEOUT_SECONDS",
    "REDIS_MAX_CONNECTIONS",
    "STARTUP_TIMEOUT_SECONDS",
    "POLLING_TIMEOUT_SECONDS",
    "WORKER_HEARTBEAT_SECONDS",
    "WORKER_HEARTBEAT_TTL_SECONDS",
    "HEALTH_HOST",
    "HEALTH_PORT",
    "PR_POINT_TEST_DATABASE_URL",
    "PR_POINT_TEST_REDIS_URL",
)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[None]:
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    yield


@pytest.fixture
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def fake_token() -> str:
    """Syntactically valid but unusable token; never sent to Telegram."""
    return "123456789:" + "A" * 35
