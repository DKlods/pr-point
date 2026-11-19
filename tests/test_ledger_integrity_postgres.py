"""Phase 2 review tests: carry concurrency, ownership integrity, balance_after, idempotency."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import (
    fund_from_clearing,
    make_settled_completion,
    make_user,
    make_user_account,
    transfer,
)
from pr_point.domain.enums import LedgerOperationType, WalletAccountType, WalletOwnerType
from pr_point.domain.ledger import EntrySpec, IdempotencyConflictError
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.referral import ReferralService


async def _referral_fixture(
    session_factory: async_sessionmaker,
) -> tuple[int, int, int, list[int]]:
    """Create referrer/referred, two settled completions, and a funded budget."""
    async with session_factory() as session:
        owner = await make_user(session, 5001)
        referrer = await make_user(session, 5002)
        referred = await make_user(session, 5003)
        budget = await WalletLedgerService(session).get_system_account(
            WalletAccountType.MARKETING_BUDGET
        )
        await fund_from_clearing(session, budget.id, 100, key="test_carry_budget_funding")
        completion_ids = []
        for index in range(2):
            completion = await make_settled_completion(
                session,
                owner=owner,
                performer=referred,
                task_number=index,
            )
            completion_ids.append(completion.id)
        await session.commit()
    return referrer.id, referred.id, budget.id, completion_ids


async def test_referral_carry_is_created_once_under_concurrency(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    referrer_id, referred_id, _, completion_ids = await _referral_fixture(session_factory)
    rate_bps = 1000
    rewards = (55, 56)
    barrier = asyncio.Barrier(2)

    async def create(completion_id: int, base_reward: int) -> tuple[int, int, int]:
        async with session_factory() as session:
            await barrier.wait()
            reward = await ReferralService(session).create_reward(
                completion_id=completion_id,
                referrer_id=referrer_id,
                referred_user_id=referred_id,
                base_reward=base_reward,
                rate_bps=rate_bps,
            )
            result = (reward.reward_amount, reward.carry_before, reward.carry_after)
            await session.commit()
            return result

    results = await asyncio.gather(
        create(completion_ids[0], rewards[0]),
        create(completion_ids[1], rewards[1]),
    )

    total_raw = sum(base * rate_bps for base in rewards)
    expected_reward = total_raw // 10_000
    expected_carry = total_raw % 10_000

    async with session_factory() as session:
        carry_rows = (
            await session.execute(
                text(
                    "SELECT numerator FROM referral_carries "
                    "WHERE referrer_id = :referrer_id AND rate_bps = :rate_bps"
                ),
                {"referrer_id": referrer_id, "rate_bps": rate_bps},
            )
        ).all()
        carry_before_values = sorted(row[1] for row in results)
        carry_after_values = sorted(row[2] for row in results)

    assert len(carry_rows) == 1
    assert carry_rows[0][0] == expected_carry
    assert sum(row[0] for row in results) == expected_reward
    assert carry_before_values[0] == 0
    first_carry_after = carry_before_values[1]
    assert first_carry_after in {
        (rewards[0] * rate_bps) % 10_000,
        (rewards[1] * rate_bps) % 10_000,
    }
    assert carry_after_values == sorted([first_carry_after, expected_carry])


async def test_referral_carry_existing_row_serializes_concurrent_rewards(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    referrer_id, referred_id, _, completion_ids = await _referral_fixture(session_factory)
    rate_bps = 1000
    initial_carry = 9990
    rewards = (55, 56)

    async with session_factory() as session:
        await session.execute(
            text(
                "INSERT INTO referral_carries (referrer_id, rate_bps, numerator) "
                "VALUES (:referrer_id, :rate_bps, :numerator)"
            ),
            {
                "referrer_id": referrer_id,
                "rate_bps": rate_bps,
                "numerator": initial_carry,
            },
        )
        await session.commit()

    barrier = asyncio.Barrier(2)

    async def create(completion_id: int, base_reward: int) -> tuple[int, int, int]:
        async with session_factory() as session:
            await barrier.wait()
            reward = await ReferralService(session).create_reward(
                completion_id=completion_id,
                referrer_id=referrer_id,
                referred_user_id=referred_id,
                base_reward=base_reward,
                rate_bps=rate_bps,
            )
            result = (reward.reward_amount, reward.carry_before, reward.carry_after)
            await session.commit()
            return result

    results = await asyncio.gather(
        create(completion_ids[0], rewards[0]),
        create(completion_ids[1], rewards[1]),
    )

    total_raw = initial_carry + sum(base * rate_bps for base in rewards)
    expected_reward = total_raw // 10_000
    expected_carry = total_raw % 10_000

    async with session_factory() as session:
        final_carry = (
            await session.execute(
                text(
                    "SELECT numerator FROM referral_carries "
                    "WHERE referrer_id = :referrer_id AND rate_bps = :rate_bps"
                ),
                {"referrer_id": referrer_id, "rate_bps": rate_bps},
            )
        ).scalar_one()
        reward_rows = (
            await session.execute(
                text(
                    "SELECT reward_amount, carry_before, carry_after FROM referral_rewards "
                    "WHERE completion_id IN (:a, :b) ORDER BY carry_before"
                ),
                {"a": completion_ids[0], "b": completion_ids[1]},
            )
        ).all()

    assert final_carry == expected_carry
    assert sum(row[0] for row in results) == expected_reward
    assert [row[1] for row in reward_rows] == sorted(row[1] for row in results)
    assert [row[2] for row in reward_rows] == sorted(row[2] for row in results)

    carry_befores = [row[1] for row in results]
    assert initial_carry in carry_befores
    assert len(set(carry_befores)) == 2
    first = next(row for row in results if row[1] == initial_carry)
    second = next(row for row in results if row[1] != initial_carry)
    assert second[1] == first[2]
    assert second[2] == expected_carry


async def test_wallet_owner_type_is_immutable(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 5101)
        account_id = await make_user_account(session, user.id)
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(DBAPIError):
            await session.execute(
                text("UPDATE wallet_accounts SET owner_type = 'campaign' WHERE id = :id"),
                {"id": account_id},
            )
        await session.rollback()


async def test_wallet_identity_distinguishes_owner_types(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 5201)
        ledger = WalletLedgerService(session)
        user_account = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        campaign_account = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=user.id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        repeated = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        await session.commit()

    assert user_account.id != campaign_account.id
    assert repeated.id == user_account.id


async def test_wallet_service_rejects_cross_type_combination(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        with pytest.raises(DBAPIError):
            await WalletLedgerService(session).get_or_create_account(
                owner_type=WalletOwnerType.USER,
                owner_id=5301,
                account_type=WalletAccountType.PLATFORM_FEE_REVENUE,
            )
        await session.rollback()


async def test_balance_after_matches_running_account_balance(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        first = await make_user(session, 5401)
        second = await make_user(session, 5402)
        first_account = await make_user_account(session, first.id)
        second_account = await make_user_account(session, second.id)
        await fund_from_clearing(session, first_account, 100, key="test_balance_after_fund")
        await transfer(
            session,
            source_account_id=first_account,
            destination_account_id=second_account,
            amount=40,
            key="test_balance_after_1",
        )
        await transfer(
            session,
            source_account_id=second_account,
            destination_account_id=first_account,
            amount=10,
            key="test_balance_after_2",
        )
        await session.commit()

    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT account_id, amount, balance_after FROM ledger_entries "
                    "WHERE account_id IN (:a, :b) ORDER BY id"
                ),
                {"a": first_account, "b": second_account},
            )
        ).all()
        wallet_balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )

    running = {first_account: 0, second_account: 0}
    for account_id, amount, balance_after in rows:
        running[account_id] += amount
        assert balance_after == running[account_id]

    assert running == wallet_balances
    assert wallet_balances == {first_account: 70, second_account: 30}


async def test_concurrent_same_key_same_plan_posts_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        first = await make_user(session, 5501)
        second = await make_user(session, 5502)
        first_account = await make_user_account(session, first.id)
        second_account = await make_user_account(session, second.id)
        await fund_from_clearing(session, first_account, 100, key="test_same_plan_fund")
        await session.commit()

    barrier = asyncio.Barrier(2)

    async def post() -> int:
        async with session_factory() as session:
            ledger = WalletLedgerService(session)
            await barrier.wait()
            result = await ledger.post(
                operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                idempotency_key="test_concurrent_same_key",
                reference_type="test",
                reference_id=1,
                description_code="test.concurrent",
                entries=(
                    EntrySpec(account_id=first_account, amount=-30),
                    EntrySpec(account_id=second_account, amount=30),
                ),
            )
            await session.commit()
            return result.transaction_id

    ids = await asyncio.gather(post(), post())

    async with session_factory() as session:
        transaction_count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_concurrent_same_key'"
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

    assert ids[0] == ids[1]
    assert transaction_count == 1
    assert balances == {first_account: 70, second_account: 30}


async def test_concurrent_same_key_different_plan_has_one_winner(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        first = await make_user(session, 5601)
        second = await make_user(session, 5602)
        first_account = await make_user_account(session, first.id)
        second_account = await make_user_account(session, second.id)
        await fund_from_clearing(session, first_account, 100, key="test_diff_plan_fund")
        await session.commit()

    barrier = asyncio.Barrier(2)

    async def post(amount: int) -> str:
        async with session_factory() as session:
            ledger = WalletLedgerService(session)
            await barrier.wait()
            try:
                await ledger.post(
                    operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                    idempotency_key="test_concurrent_diff_plan",
                    reference_type="test",
                    reference_id=1,
                    description_code="test.concurrent",
                    entries=(
                        EntrySpec(account_id=first_account, amount=-amount),
                        EntrySpec(account_id=second_account, amount=amount),
                    ),
                )
                await session.commit()
                return "posted"
            except IdempotencyConflictError:
                await session.rollback()
                return "conflict"

    results = await asyncio.gather(post(30), post(40))

    async with session_factory() as session:
        transaction_count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM ledger_transactions "
                    "WHERE idempotency_key = 'test_concurrent_diff_plan'"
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

    assert sorted(results) == ["conflict", "posted"]
    assert transaction_count == 1
    assert balances[first_account] in {70, 60}
    assert balances[first_account] + balances[second_account] == 100


async def test_concurrent_different_operation_ids_post_twice(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        first = await make_user(session, 5701)
        second = await make_user(session, 5702)
        first_account = await make_user_account(session, first.id)
        second_account = await make_user_account(session, second.id)
        await fund_from_clearing(session, first_account, 100, key="test_diff_ids_fund")
        await session.commit()

    barrier = asyncio.Barrier(2)

    async def post(operation_id: str) -> int:
        async with session_factory() as session:
            ledger = WalletLedgerService(session)
            await barrier.wait()
            result = await ledger.post(
                operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
                idempotency_key=f"test_different_ids:{operation_id}",
                reference_type="test",
                reference_id=1,
                description_code="test.concurrent",
                entries=(
                    EntrySpec(account_id=first_account, amount=-20),
                    EntrySpec(account_id=second_account, amount=20),
                ),
            )
            await session.commit()
            return result.transaction_id

    ids = await asyncio.gather(post("a"), post("b"))

    async with session_factory() as session:
        balances = dict(
            (
                await session.execute(
                    text("SELECT id, balance FROM wallet_accounts WHERE id IN (:a, :b)"),
                    {"a": first_account, "b": second_account},
                )
            ).all()
        )

    assert ids[0] != ids[1]
    assert balances == {first_account: 60, second_account: 40}
