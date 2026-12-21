"""Shared test fixtures.

Every test runs with a clean environment and a temporary working directory so
a developer's real ``.env`` can never influence assertions.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Read before the autouse fixture removes settings-related variables.
TEST_DATABASE_URL = os.environ.get("PR_POINT_TEST_DATABASE_URL")
TEST_REDIS_URL = os.environ.get("PR_POINT_TEST_REDIS_URL")

SETTINGS_ENV_VARS = (
    "ENVIRONMENT",
    "BOT_TOKEN",
    "VIEW_CONFIRM_SECRET",
    "CHEQUE_SECRET",
    "CHEQUE_KEYS",
    "CHEQUE_ACTIVE_KEY_VERSION",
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
    "TASK_ATTEMPT_TTL_MINUTES",
    "VIEW_POST_CONFIRM_DELAY_SECONDS",
    "REPORT_COMMENT_MAX_LENGTH",
    "REPORT_DUPLICATE_WINDOW_MINUTES",
    "RATE_LIMIT_START_PER_MINUTE",
    "RATE_LIMIT_VERIFY_PER_MINUTE",
    "RATE_LIMIT_CONFIRM_PER_MINUTE",
    "RATE_LIMIT_REPORT_PER_HOUR",
    "RATE_LIMIT_HIDE_PER_MINUTE",
    "RATE_LIMIT_CALLBACK_PER_MINUTE",
    "RATE_LIMIT_SCREENSHOT_PER_HOUR",
    "RATE_LIMIT_CHEQUE_CLAIM_PER_MINUTE",
    "RATE_LIMIT_MANDATORY_VERIFY_PER_MINUTE",
    "RATE_LIMIT_MANDATORY_ADD_PER_MINUTE",
    "RATE_LIMIT_MANDATORY_CHECK_PER_MINUTE",
    "RATE_LIMIT_MANDATORY_CONFIG_PER_MINUTE",
    "RATE_LIMIT_MANDATORY_CALLBACK_PER_MINUTE",
    "MANDATORY_GLOBAL_CONFIG_ID",
    "WEB_APP_AUTH_MAX_AGE_SECONDS",
    "WEB_APP_NONCE_TTL_SECONDS",
    "WEB_APP_ATTESTATION_SECRET",
    "WEB_APP_ATTESTATION_TTL_SECONDS",
    "MANUAL_CAPTION_MAX_LENGTH",
    "AUTO_QUEUE_MAX_ROWS",
    "AUTO_DEFERRAL_MAX_AGE_HOURS",
    "AUTO_WORK_LEASE_SECONDS",
    "TELEGRAM_ALLOWED_UPDATES",
    "WEB_APP_ENABLED",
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


@pytest.fixture(scope="session")
def test_database_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("PR_POINT_TEST_DATABASE_URL is not set")
    env = os.environ.copy()
    env["DATABASE_URL"] = TEST_DATABASE_URL
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(
            "alembic upgrade head failed for the test database:\n"
            + completed.stdout
            + "\n"
            + completed.stderr
        )
    return TEST_DATABASE_URL


@pytest_asyncio.fixture
async def db_engine(test_database_url: str) -> AsyncEngine:
    engine = create_async_engine(test_database_url, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(
    db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)


@pytest_asyncio.fixture
async def clean_db(db_engine: AsyncEngine) -> None:
    """Disposable per-test state; system accounts are re-seeded."""
    async with db_engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE TABLE users, wallet_accounts, ledger_transactions, "
                "ledger_entries, referral_rewards, referral_carries, "
                "campaigns, campaign_countries, campaign_funding_operations, "
                "campaign_refund_operations, tasks, task_attempts, task_completions, "
                "task_submissions, user_hidden_tasks, reports, notification_outbox, "
                "cheques, cheque_claims, "
                "fee_waivers, managed_chats, processed_updates, "
                "admin_audit_logs, support_tickets, "
                "auto_campaigns, auto_campaign_posts, "
                "auto_campaign_work, auto_source_posts, auto_source_requests, "
                "auto_source_connections, telegram_update_inbox "
                "RESTART IDENTITY CASCADE"
            )
        )
        await connection.execute(
            text(
                "INSERT INTO wallet_accounts "
                "(owner_type, owner_id, account_type, currency, balance, status) VALUES "
                "('system', 0, 'platform_fee_revenue', 'PTS', 0, 'active'),"
                "('system', 0, 'marketing_budget', 'PTS', 0, 'active'),"
                "('system', 0, 'referral_payable', 'PTS', 0, 'active'),"
                "('system', 0, 'referral_expense', 'PTS', 0, 'active'),"
                "('system', 0, 'platform_adjustment', 'PTS', 0, 'active'),"
                "('system', 0, 'payment_clearing', 'PTS', 0, 'active')"
            )
        )


@pytest_asyncio.fixture
async def db_session(
    clean_db: None,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncSession:
    async with session_factory() as session:
        yield session
