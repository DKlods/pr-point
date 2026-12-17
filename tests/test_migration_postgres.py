"""Migration tests against a genuinely empty PostgreSQL database."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

PROJECT_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "alembic_version",
    "admin_audit_logs",
    "admin_operations",
    "auto_campaign_posts",
    "auto_campaign_work",
    "auto_campaigns",
    "auto_source_connections",
    "auto_source_posts",
    "auto_source_requests",
    "campaign_countries",
    "campaign_funding_operations",
    "campaign_refund_operations",
    "campaigns",
    "cheque_claims",
    "cheques",
    "fee_waivers",
    "levels",
    "ledger_entries",
    "ledger_transactions",
    "managed_chats",
    "mandatory_subscription_check_runs",
    "mandatory_subscription_configs",
    "mandatory_subscription_items",
    "notification_outbox",
    "payment_events",
    "processed_updates",
    "referral_carries",
    "referral_rewards",
    "reports",
    "settings",
    "setting_history",
    "star_orders",
    "star_packages",
    "star_refund_operations",
    "support_tickets",
    "task_attempts",
    "task_completions",
    "task_submissions",
    "tasks",
    "telegram_update_inbox",
    "user_hidden_tasks",
    "user_preferences",
    "users",
    "wallet_accounts",
}

EXPECTED_TRIGGERS = {
    "admin_audit_logs_append_only",
    "ledger_entries_draft_only",
    "ledger_entries_immutable",
    "ledger_posted_immutable",
    "ledger_transaction_posted_valid",
    "ledger_transaction_shape",
}


def _run_alembic(database_url: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_success(completed: subprocess.CompletedProcess[str]) -> None:
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr


@pytest.mark.parametrize("roundtrip", [True])
async def test_migration_from_empty_database(test_database_url: str, roundtrip: bool) -> None:
    url = make_url(test_database_url)
    database_name = f"prpoint_migration_{uuid4().hex[:12]}"
    admin_engine = create_async_engine(
        url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )

    async with admin_engine.connect() as connection:
        await connection.execute(text(f'CREATE DATABASE "{database_name}"'))

    try:
        fresh_url = url.set(database=database_name).render_as_string(hide_password=False)
        _assert_success(_run_alembic(fresh_url, "upgrade", "head"))

        engine = create_async_engine(fresh_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                tables = {
                    row[0]
                    for row in await connection.execute(
                        text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                        )
                    )
                }
                triggers = {
                    row[0]
                    for row in await connection.execute(
                        text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
                    )
                }
                foreign_keys = {
                    row[0]
                    for row in await connection.execute(
                        text("SELECT conname FROM pg_constraint WHERE contype = 'f'")
                    )
                }
                account_count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM wallet_accounts "
                            "WHERE owner_type = 'system' AND owner_id = 0"
                        )
                    )
                ).scalar_one()
                level_count = (
                    await connection.execute(text("SELECT count(*) FROM levels"))
                ).scalar_one()
                setting_count = (
                    await connection.execute(
                        text("SELECT count(*) FROM settings WHERE key LIKE 'economy.%'")
                    )
                ).scalar_one()
                revision = (
                    await connection.execute(text("SELECT version_num FROM alembic_version"))
                ).scalar_one()
        finally:
            await engine.dispose()

        assert tables == EXPECTED_TABLES
        assert triggers >= EXPECTED_TRIGGERS
        assert "fk_task_completions_fee_waiver_id_fee_waivers" in foreign_keys
        assert account_count == 6
        assert level_count == 5
        assert setting_count == 11
        assert revision

        # Re-running the upgrade is a no-op, and the metadata matches the DB.
        _assert_success(_run_alembic(fresh_url, "upgrade", "head"))
        _assert_success(_run_alembic(fresh_url, "check"))

        if roundtrip:
            _assert_success(_run_alembic(fresh_url, "downgrade", "base"))
            engine = create_async_engine(fresh_url, poolclass=NullPool)
            try:
                async with engine.connect() as connection:
                    remaining = {
                        row[0]
                        for row in await connection.execute(
                            text(
                                "SELECT table_name FROM information_schema.tables "
                                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                            )
                        )
                    }
                    enum_count = (
                        await connection.execute(
                            text(
                                "SELECT count(*) FROM pg_type t "
                                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                                "WHERE n.nspname = 'public' AND t.typtype = 'e'"
                            )
                        )
                    ).scalar_one()
            finally:
                await engine.dispose()

            assert remaining == {"alembic_version"}
            assert enum_count == 0
    finally:
        async with admin_engine.connect() as connection:
            await connection.execute(
                text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')
            )
        await admin_engine.dispose()
