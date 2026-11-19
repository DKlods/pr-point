"""Real-PostgreSQL ledger, idempotency, referral, reconciliation, and concurrency tests."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from db_helpers import (
    fund_from_clearing,
    make_settled_completion,
    make_user,
    make_user_account,
    transfer,
)
from pr_point.domain.enums import (
    LedgerOperationType,
    ReferralRewardStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import (
    AccountStateError,
    EntrySpec,
    IdempotencyConflictError,
    InsufficientBalanceError,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.reconciliation import ReconciliationService
from pr_point.infrastructure.db.referral import ReferralService
from pr_point.infrastructure.db.unit_of_work import UnitOfWork


async def _insert_transaction(
    connection,
    *,
    key: str,
    status: str = "posted",
    currency: str = "PTS",
) -> int:
    result = await connection.execute(
        text(
            """
            INSERT INTO ledger_transactions
                (operation_type, idempotency_key, status, currency, reference_type,
                 reference_id, description_code, metadata, posted_at)
            VALUES
                ('admin_adjustment', :key, CAST(:status AS ledger_transaction_status),
                 CAST(:currency AS char(3)), 'test', 1, 'test',
                 '{}'::jsonb,
                 CASE WHEN CAST(:status AS text) = 'posted' THEN now() ELSE NULL END)
            RETURNING id
            """
        ),
        {"key": key, "status": status, "currency": currency},
    )
    return int(result.scalar_one())


async def _insert_entry(connection, transaction_id: int, account_id: int, amount: int) -> None:
    await connection.execute(
        text(
            """
            INSERT INTO ledger_entries (transaction_id, account_id, amount, balance_after)
            VALUES (:transaction_id, :account_id, :amount, :balance_after)
            """
        ),
        {
            "transaction_id": transaction_id,
            "account_id": account_id,
            "amount": amount,
            "balance_after": amount,
        },
    )


async def _set_posted(connection, transaction_id: int) -> None:
    await connection.execute(
        text("UPDATE ledger_transactions SET status = 'posted', posted_at = now() WHERE id = :id"),
        {"id": transaction_id},
    )


async def _two_funded_accounts(
    session_factory: async_sessionmaker,
) -> tuple[int, int]:
    async with session_factory() as session:
        first = await make_user(session, 1001)
        second = await make_user(session, 1002)
        first_account = await make_user_account(session, first.id)
        second_account = await make_user_account(session, second.id)
        await fund_from_clearing(session, first_account, 100, key="test_setup:1001")
        await session.commit()
    return first_account, second_account


async def test_valid_balanced_transaction_posts(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)

    async with session_factory() as session:
        result = await transfer(
            session,
            source_account_id=first_account,
            destination_account_id=second_account,
            amount=40,
            key="test_valid_transfer",
        )
        await session.commit()

    async with session_factory() as session:
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )
        entry_sum = (
            await session.execute(
                text(
                    "SELECT coalesce(sum(amount), 0) FROM ledger_entries WHERE transaction_id = :id"
                ),
                {"id": result},
            )
        ).scalar_one()

    assert balances == {first_account: 60, second_account: 40}
    assert entry_sum == 0


async def test_duplicate_idempotency_key_returns_same_transaction(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)

    async with session_factory() as session:
        first = await transfer(
            session,
            source_account_id=first_account,
            destination_account_id=second_account,
            amount=10,
            key="test_duplicate",
        )
        await session.commit()

    async with session_factory() as session:
        second = await transfer(
            session,
            source_account_id=first_account,
            destination_account_id=second_account,
            amount=10,
            key="test_duplicate",
        )
        await session.commit()

    async with session_factory() as session:
        count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_duplicate'"
                )
            )
        ).scalar_one()
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )

    assert first == second
    assert count == 1
    assert balances == {first_account: 90, second_account: 10}


async def test_idempotency_key_reused_for_a_different_plan_is_rejected(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)

    async with session_factory() as session:
        await transfer(
            session,
            source_account_id=first_account,
            destination_account_id=second_account,
            amount=10,
            key="test_conflicting_key",
        )
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(IdempotencyConflictError):
            await transfer(
                session,
                source_account_id=first_account,
                destination_account_id=second_account,
                amount=11,
                key="test_conflicting_key",
            )
        await session.rollback()

    async with session_factory() as session:
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )
        postings = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_conflicting_key'"
                )
            )
        ).scalar_one()

    assert postings == 1
    assert balances == {first_account: 90, second_account: 10}


async def test_insufficient_balance_is_rejected_without_partial_state(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)
    async with session_factory() as session:
        await session.execute(
            text("UPDATE wallet_accounts SET balance = 50 WHERE id = :id"),
            {"id": first_account},
        )
        await session.commit()

    async with session_factory() as session:
        ledger = WalletLedgerService(session)
        with pytest.raises(InsufficientBalanceError):
            await ledger.post(
                operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                idempotency_key="test_insufficient",
                reference_type="test",
                reference_id=1,
                description_code="test.insufficient",
                entries=(
                    EntrySpec(account_id=first_account, amount=-60),
                    EntrySpec(account_id=second_account, amount=60),
                ),
            )
        await session.rollback()

    async with session_factory() as session:
        transactions = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_insufficient'"
                )
            )
        ).scalar_one()
        balance = (
            await session.execute(
                text("SELECT balance FROM wallet_accounts WHERE id = :id"),
                {"id": first_account},
            )
        ).scalar_one()

    assert transactions == 0
    assert balance == 50


async def test_database_rejects_posted_transaction_without_entries(
    clean_db: None, db_engine: AsyncEngine
) -> None:
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await _insert_transaction(connection, key="test_no_entries")


async def test_draft_transaction_can_be_posted_in_a_second_transaction(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, second = await _two_funded_accounts(session_factory)

    async with db_engine.begin() as connection:
        transaction_id = await _insert_transaction(
            connection, key="test_draft_lifecycle", status="draft"
        )
        await _insert_entry(connection, transaction_id, first, -5)
        await _insert_entry(connection, transaction_id, second, 5)
        await connection.execute(
            text("UPDATE wallet_accounts SET balance = balance - 5 WHERE id = :id"),
            {"id": first},
        )
        await connection.execute(
            text("UPDATE wallet_accounts SET balance = balance + 5 WHERE id = :id"),
            {"id": second},
        )

    async with db_engine.begin() as connection:
        status = (
            await connection.execute(
                text("SELECT status FROM ledger_transactions WHERE id = :id"),
                {"id": transaction_id},
            )
        ).scalar_one()
        assert status == "draft"
        await _set_posted(connection, transaction_id)

    async with session_factory() as session:
        status = (
            await session.execute(
                text("SELECT status FROM ledger_transactions WHERE id = :id"),
                {"id": transaction_id},
            )
        ).scalar_one()
    assert status == "posted"


async def test_database_rejects_entries_added_to_a_posted_transaction(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, second = await _two_funded_accounts(session_factory)
    async with session_factory() as session:
        transaction_id = await transfer(
            session,
            source_account_id=first,
            destination_account_id=second,
            amount=7,
            key="test_posted_entry_insert",
        )
        await session.commit()

    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await _insert_entry(connection, transaction_id, first, -7)


async def test_database_rejects_single_entry(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, _ = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            transaction_id = await _insert_transaction(
                connection, key="test_one_entry", status="draft"
            )
            await _insert_entry(connection, transaction_id, first, -10)
            await _set_posted(connection, transaction_id)


async def test_database_rejects_zero_amount_entry(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, _ = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            transaction_id = await _insert_transaction(
                connection, key="test_zero_amount", status="draft"
            )
            await _insert_entry(connection, transaction_id, first, 0)
            await _set_posted(connection, transaction_id)


async def test_database_rejects_one_nonzero_plus_zero(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, second = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            transaction_id = await _insert_transaction(
                connection, key="test_nonzero_plus_zero", status="draft"
            )
            await _insert_entry(connection, transaction_id, first, -10)
            await _insert_entry(connection, transaction_id, second, 0)
            await _set_posted(connection, transaction_id)


async def test_database_rejects_unbalanced_entries(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, second = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            transaction_id = await _insert_transaction(
                connection, key="test_unbalanced", status="draft"
            )
            await _insert_entry(connection, transaction_id, first, -10)
            await _insert_entry(connection, transaction_id, second, 9)
            await _set_posted(connection, transaction_id)


async def test_database_rejects_mixed_currencies(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, _ = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE wallet_accounts DROP CONSTRAINT ck_wallet_accounts_currency_pts")
            )
            foreign = (
                await connection.execute(
                    text(
                        """
                        INSERT INTO wallet_accounts
                            (owner_type, owner_id, account_type, currency, balance, status)
                        VALUES ('user', 999999, 'user_available', 'USD', 10, 'active')
                        RETURNING id
                        """
                    )
                )
            ).scalar_one()
            transaction_id = await _insert_transaction(
                connection, key="test_mixed_currency", status="draft"
            )
            await _insert_entry(connection, transaction_id, first, -10)
            await _insert_entry(connection, transaction_id, foreign, 10)
            await _set_posted(connection, transaction_id)


async def test_non_pts_account_is_rejected(clean_db: None, db_engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    INSERT INTO wallet_accounts
                        (owner_type, owner_id, account_type, currency, balance, status)
                    VALUES ('user', 999999, 'user_available', 'USD', 0, 'active')
                    """
                )
            )


async def test_non_pts_transaction_is_rejected(clean_db: None, db_engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await _insert_transaction(connection, key="test_usd_transaction", currency="USD")


async def test_posted_transaction_and_entries_are_immutable(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, second = await _two_funded_accounts(session_factory)
    async with session_factory() as session:
        transaction_id = await transfer(
            session,
            source_account_id=first,
            destination_account_id=second,
            amount=10,
            key="test_immutable",
        )
        await session.commit()

    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("UPDATE ledger_entries SET amount = amount + 1 WHERE transaction_id = :id"),
                {"id": transaction_id},
            )

    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM ledger_entries WHERE transaction_id = :id"),
                {"id": transaction_id},
            )

    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("UPDATE ledger_transactions SET description_code = 'changed' WHERE id = :id"),
                {"id": transaction_id},
            )

    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM ledger_transactions WHERE id = :id"),
                {"id": transaction_id},
            )


async def test_concurrent_debits_against_one_account(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)
    barrier = asyncio.Barrier(2)

    async def debit(index: int) -> str:
        async with session_factory() as session:
            ledger = WalletLedgerService(session)
            await barrier.wait()
            try:
                await ledger.post(
                    operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                    idempotency_key=f"test_concurrent_debit:{index}",
                    reference_type="test",
                    reference_id=index,
                    description_code="test.concurrent",
                    entries=(
                        EntrySpec(account_id=first_account, amount=-60),
                        EntrySpec(account_id=second_account, amount=60),
                    ),
                )
                await session.commit()
                return "posted"
            except InsufficientBalanceError:
                await session.rollback()
                return "insufficient"

    results = await asyncio.gather(debit(0), debit(1))

    async with session_factory() as session:
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )
        posted = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key LIKE 'test_concurrent_debit:%'"
                )
            )
        ).scalar_one()

    assert sorted(results) == ["insufficient", "posted"]
    assert posted == 1
    assert balances == {first_account: 40, second_account: 60}


async def test_concurrent_reservations_against_one_escrow(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        ledger = WalletLedgerService(session)
        campaign = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=777,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        attempt_one = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=8801,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        attempt_two = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=8802,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        await fund_from_clearing(session, campaign.id, 100, key="test_reserve_funding")
        await session.commit()

    barrier = asyncio.Barrier(2)

    async def reserve(attempt_id: int, account_id: int) -> str:
        async with session_factory() as session:
            ledger = WalletLedgerService(session)
            await barrier.wait()
            try:
                await ledger.post(
                    operation_type=LedgerOperationType.ATTEMPT_RESERVE,
                    idempotency_key=f"task_attempt_reserve:{attempt_id}",
                    reference_type="task_attempt",
                    reference_id=attempt_id,
                    description_code="test.reserve",
                    entries=(
                        EntrySpec(account_id=campaign.id, amount=-100),
                        EntrySpec(account_id=account_id, amount=100),
                    ),
                )
                await session.commit()
                return "reserved"
            except InsufficientBalanceError:
                await session.rollback()
                return "no_capacity"

    results = await asyncio.gather(reserve(8801, attempt_one.id), reserve(8802, attempt_two.id))

    async with session_factory() as session:
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b, :c)"),
                    {"a": campaign.id, "b": attempt_one.id, "c": attempt_two.id},
                )
            ).all()
        )

    assert sorted(results) == ["no_capacity", "reserved"]
    assert balances[campaign.id] == 0
    assert sorted([balances[attempt_one.id], balances[attempt_two.id]]) == [0, 100]


async def test_referral_funded_then_accrued_then_settled(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 2001)
        referrer = await make_user(session, 2002)
        referred = await make_user(session, 2003)
        referrer_account = await make_user_account(session, referrer.id)
        budget = await WalletLedgerService(session).get_system_account(
            WalletAccountType.MARKETING_BUDGET
        )
        await fund_from_clearing(session, budget.id, 10, key="test_marketing_seed")

        first_completion = await make_settled_completion(
            session, owner=owner, performer=referred, task_number=1
        )
        second_completion = await make_settled_completion(
            session, owner=owner, performer=referred, task_number=2
        )

        referrals = ReferralService(session)
        first_reward = await referrals.create_reward(
            completion_id=first_completion.id,
            referrer_id=referrer.id,
            referred_user_id=referred.id,
            base_reward=90,
            rate_bps=1000,
        )
        second_reward = await referrals.create_reward(
            completion_id=second_completion.id,
            referrer_id=referrer.id,
            referred_user_id=referred.id,
            base_reward=90,
            rate_bps=1000,
        )
        await session.commit()

        assert first_reward.status is ReferralRewardStatus.PAID
        assert first_reward.reward_amount == 9
        assert second_reward.status is ReferralRewardStatus.ACCRUED
        assert second_reward.reward_amount == 9

    async with session_factory() as session:
        referrer_balance = (
            await session.execute(
                text("SELECT balance FROM wallet_accounts WHERE id = :id"),
                {"id": referrer_account},
            )
        ).scalar_one()
        payable = (
            await session.execute(
                text(
                    "SELECT balance FROM wallet_accounts "
                    "WHERE owner_type = 'system' AND owner_id = 0 "
                    "AND account_type = 'referral_payable'"
                )
            )
        ).scalar_one()
        expense = (
            await session.execute(
                text(
                    "SELECT balance FROM wallet_accounts "
                    "WHERE owner_type = 'system' AND owner_id = 0 "
                    "AND account_type = 'referral_expense'"
                )
            )
        ).scalar_one()
        assert referrer_balance == 9
        assert payable == 9
        assert expense == -9

        budget_account = (
            await session.execute(
                text(
                    "SELECT id, balance FROM wallet_accounts "
                    "WHERE owner_type = 'system' AND owner_id = 0 "
                    "AND account_type = 'marketing_budget'"
                )
            )
        ).one()
        await fund_from_clearing(session, budget_account.id, 20, key="test_marketing_topup")
        await ReferralService(session).settle_accrued(reward_id=second_reward.id)
        await session.commit()

    async with session_factory() as session:
        wallet = dict(
            (
                await session.execute(
                    text(
                        "SELECT account_type, balance FROM wallet_accounts "
                        "WHERE owner_type = 'system' AND owner_id = 0"
                    )
                )
            ).all()
        )
        referrer_balance = (
            await session.execute(
                text("SELECT balance FROM wallet_accounts WHERE id = :id"),
                {"id": referrer_account},
            )
        ).scalar_one()
        status = (
            await session.execute(
                text("SELECT status FROM referral_rewards WHERE id = :id"),
                {"id": second_reward.id},
            )
        ).scalar_one()

    assert referrer_balance == 18
    assert wallet["marketing_budget"] == 12
    assert wallet["referral_payable"] == 0
    assert wallet["referral_expense"] == 0
    assert status == "paid"


async def test_reconciliation_accepts_correct_state_and_detects_drift(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first, second = await _two_funded_accounts(session_factory)

    async with session_factory() as session:
        await transfer(
            session,
            source_account_id=first,
            destination_account_id=second,
            amount=25,
            key="test_reconcile_valid",
        )
        await session.commit()

    async with session_factory() as session:
        report = await ReconciliationService(session).run()
    assert report.ok, [issue.code for issue in report.issues]

    async with session_factory() as session:
        await session.execute(
            text("UPDATE wallet_accounts SET balance = balance + 1 WHERE id = :id"),
            {"id": first},
        )
        await session.commit()

    async with session_factory() as session:
        report = await ReconciliationService(session).run()
    assert "account_balance_drift" in report.codes()


async def test_reconciliation_checks_unfunded_referral_liability(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 3001)
        referrer = await make_user(session, 3002)
        referred = await make_user(session, 3003)
        completion = await make_settled_completion(session, owner=owner, performer=referred)
        reward = await ReferralService(session).create_reward(
            completion_id=completion.id,
            referrer_id=referrer.id,
            referred_user_id=referred.id,
            base_reward=90,
            rate_bps=1000,
        )
        await session.commit()
        assert reward.status is ReferralRewardStatus.ACCRUED

    async with session_factory() as session:
        report = await ReconciliationService(session).run()
    assert "referral_payable_mismatch" not in report.codes()
    assert "referral_expense_mismatch" not in report.codes()

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE wallet_accounts SET balance = balance + 1 "
                "WHERE account_type = 'referral_payable'"
            )
        )
        await session.commit()

    async with session_factory() as session:
        report = await ReconciliationService(session).run()
    assert "referral_payable_mismatch" in report.codes()


async def test_database_rejects_negative_user_balance(
    clean_db: None, session_factory: async_sessionmaker, db_engine: AsyncEngine
) -> None:
    first, _ = await _two_funded_accounts(session_factory)
    with pytest.raises(DBAPIError):
        async with db_engine.begin() as connection:
            await connection.execute(
                text("UPDATE wallet_accounts SET balance = -1 WHERE id = :id"),
                {"id": first},
            )


async def test_rollback_after_injected_application_failure(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first, second = await _two_funded_accounts(session_factory)

    with pytest.raises(RuntimeError):
        async with UnitOfWork(session_factory) as uow:
            await transfer(
                uow.session,
                source_account_id=first,
                destination_account_id=second,
                amount=30,
                key="test_rollback_application",
            )
            raise RuntimeError("injected failure")

    async with session_factory() as session:
        count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_rollback_application'"
                )
            )
        ).scalar_one()
        balance = (
            await session.execute(
                text("SELECT balance FROM wallet_accounts WHERE id = :id"),
                {"id": first},
            )
        ).scalar_one()

    assert count == 0
    assert balance == 100


async def test_commit_failure_rolls_back_the_whole_unit_of_work(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first, second = await _two_funded_accounts(session_factory)

    with pytest.raises(DBAPIError):
        async with UnitOfWork(session_factory) as uow:
            await transfer(
                uow.session,
                source_account_id=first,
                destination_account_id=second,
                amount=30,
                key="test_rollback_commit",
            )
            await uow.session.execute(
                text(
                    """
                    INSERT INTO ledger_transactions
                        (operation_type, idempotency_key, status, currency,
                         reference_type, reference_id, description_code, metadata, posted_at)
                    VALUES ('admin_adjustment', 'test_invalid_at_commit', 'posted', 'PTS',
                            'test', 1, 'test', '{}'::jsonb, now())
                    """
                )
            )

    async with session_factory() as session:
        count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key IN "
                    "('test_rollback_commit', 'test_invalid_at_commit')"
                )
            )
        ).scalar_one()
        balance = (
            await session.execute(
                text("SELECT balance FROM wallet_accounts WHERE id = :id"),
                {"id": first},
            )
        ).scalar_one()

    assert count == 0
    assert balance == 100


async def test_account_type_must_match_owner_type(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        with pytest.raises(DBAPIError):
            await session.execute(
                text(
                    """
                    INSERT INTO wallet_accounts
                        (owner_type, owner_id, account_type, currency, balance, status)
                    VALUES ('user', 42, 'campaign_escrow', 'PTS', 0, 'active')
                    """
                )
            )
        await session.rollback()


async def test_frozen_account_cannot_post(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    first_account, second_account = await _two_funded_accounts(session_factory)
    async with session_factory() as session:
        await session.execute(
            text("UPDATE wallet_accounts SET status = 'frozen' WHERE id = :id"),
            {"id": first_account},
        )
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(AccountStateError):
            await WalletLedgerService(session).post(
                operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                idempotency_key="test_frozen",
                reference_type="test",
                reference_id=1,
                description_code="test.frozen",
                entries=(
                    EntrySpec(account_id=first_account, amount=-1),
                    EntrySpec(account_id=second_account, amount=1),
                ),
            )
        await session.rollback()


async def test_referral_reversal_of_paid_reward(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 4001)
        referrer = await make_user(session, 4002)
        referred = await make_user(session, 4003)
        budget = await WalletLedgerService(session).get_system_account(
            WalletAccountType.MARKETING_BUDGET
        )
        await fund_from_clearing(session, budget.id, 10, key="test_reverse_seed")
        completion = await make_settled_completion(session, owner=owner, performer=referred)
        reward = await ReferralService(session).create_reward(
            completion_id=completion.id,
            referrer_id=referrer.id,
            referred_user_id=referred.id,
            base_reward=90,
            rate_bps=1000,
        )
        await session.commit()
        assert reward.status is ReferralRewardStatus.PAID

        await ReferralService(session).reverse_reward(reward_id=reward.id)
        await session.commit()

    async with session_factory() as session:
        status = (
            await session.execute(
                text("SELECT status FROM referral_rewards WHERE id = :id"),
                {"id": reward.id},
            )
        ).scalar_one()
        reversal_links = (
            await session.execute(
                text(
                    "SELECT t.reverses_transaction_id = r.payout_transaction_id "
                    "FROM referral_rewards r "
                    "JOIN ledger_transactions t ON t.id = r.reversal_transaction_id "
                    "WHERE r.id = :id"
                ),
                {"id": reward.id},
            )
        ).scalar_one()
        wallet = dict(
            (
                await session.execute(
                    text(
                        "SELECT account_type, balance FROM wallet_accounts "
                        "WHERE owner_type = 'system' AND owner_id = 0"
                    )
                )
            ).all()
        )
        referrer_balance = (
            await session.execute(
                text(
                    "SELECT w.balance FROM wallet_accounts w "
                    "JOIN users u ON u.id = w.owner_id "
                    "WHERE w.owner_type = 'user' AND w.account_type = 'user_available' "
                    "AND u.telegram_id = 4002"
                )
            )
        ).scalar_one()

    assert status == "reversed"
    assert reversal_links is True
    assert wallet["marketing_budget"] == 10
    assert referrer_balance == 0
