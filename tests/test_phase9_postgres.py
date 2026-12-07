"""Real-PostgreSQL Phase 9 tests: account read model, history, referrals, levels."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import (
    fund_from_clearing,
    make_campaign_task,
    make_user,
)
from pr_point.application.earn import EarnService
from pr_point.application.economy import (
    DEFAULT_REFERRAL_RATE_BPS,
    REFERRAL_PREMIUM_KEY,
    REFERRAL_STANDARD_KEY,
    load_referral_rates,
)
from pr_point.application.history import TransactionHistoryService
from pr_point.application.settlement import SettlementService
from pr_point.application.users import UserService
from pr_point.domain.enums import (
    LedgerOperationType,
    LedgerTransactionStatus,
    ReferralRewardStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.cheque import Cheque
from pr_point.infrastructure.db.models.identity import Level, User
from pr_point.infrastructure.db.models.platform_tables import Setting
from pr_point.infrastructure.db.models.referral import ReferralCarry, ReferralReward
from pr_point.infrastructure.db.models.task_execution import TaskCompletion
from pr_point.infrastructure.db.models.wallet import (
    LedgerEntry,
    LedgerTransaction,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork


async def _start(session_factory, user_id: int, task_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(uow.session).create_attempt(user_id, task_id, ttl_minutes=30)


async def _settle(session_factory, attempt_id: int, user_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await SettlementService(uow.session).settle_attempt(
            attempt_id,
            user_id=user_id,
            verifier_result={"result": "pass"},
        )


async def _set_rate(session_factory, key: str, value: object) -> None:
    async with session_factory() as session:
        await session.execute(
            pg_insert(Setting)
            .values(key=key, value=value, value_type="int", version=1)
            .on_conflict_do_update(index_elements=["key"], set_={"value": value})
        )
        await session.commit()


async def _restore_rates(session_factory) -> None:
    await _set_rate(session_factory, REFERRAL_STANDARD_KEY, DEFAULT_REFERRAL_RATE_BPS)
    await _set_rate(session_factory, REFERRAL_PREMIUM_KEY, DEFAULT_REFERRAL_RATE_BPS)


async def test_profile_aggregates_reserved_points_and_referrals(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 21001, country_code="KZ")
        referred = await make_user(session, 21002, referred_by_user_id=owner.id)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=3
        )
        cheque_escrow = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.CHEQUE,
            owner_id=0,
            account_type=WalletAccountType.CHEQUE_ESCROW,
        )
        cheque = Cheque(
            creator_id=owner.id,
            code_hash=b"phase9-cheque-hash",
            code_ciphertext=b"phase9-cheque-ciphertext",
            amount_total=25,
            activation_limit=5,
            amount_per_activation=5,
            escrow_account_id=cheque_escrow.id,
            expires_at=datetime(2027, 1, 1, tzinfo=UTC),
        )
        session.add(cheque)
        await session.flush()
        cheque_escrow.owner_id = cheque.id
        await session.flush()
        await fund_from_clearing(session, cheque_escrow.id, 25, key="phase9_reserved_cheque")
        owner_id = owner.id
        referred_id = referred.id
        task_id = task.id
        campaign_id = campaign.id
        await session.commit()

    worker = await _start(session_factory, referred_id, task_id)
    assert worker.attempt_id > 0

    async with session_factory() as session:
        profile = await UserService(session).get_profile(owner_id)

    # Campaign escrow keeps 200 of its 300 budget; the running attempt holds
    # 100 in attempt escrow; the creator's cheque escrow holds 25.
    assert profile.balance == 0
    assert profile.reserved_points == 325
    assert profile.campaigns_created == 1
    assert profile.referral_count == 1
    assert profile.country_code == "KZ"
    assert profile.level_code == "starter"
    assert profile.next_level_code == "bronze"
    assert campaign_id > 0


async def test_referral_rates_load_and_validate_settings(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    try:
        async with session_factory() as session:
            rates = await load_referral_rates(session)
        assert rates.standard_bps == DEFAULT_REFERRAL_RATE_BPS
        assert rates.premium_bps == DEFAULT_REFERRAL_RATE_BPS

        await _set_rate(session_factory, REFERRAL_STANDARD_KEY, 1500)
        await _set_rate(session_factory, REFERRAL_PREMIUM_KEY, 2500)
        async with session_factory() as session:
            rates = await load_referral_rates(session)
        assert rates.standard_bps == 1500
        assert rates.premium_bps == 2500
        assert rates.for_premium(True) == 2500
        assert rates.for_premium(False) == 1500

        # Invalid operator values fall back per key instead of leaking into
        # financial calculations.
        await _set_rate(session_factory, REFERRAL_STANDARD_KEY, 20_000)
        await _set_rate(session_factory, REFERRAL_PREMIUM_KEY, "not-a-number")
        async with session_factory() as session:
            rates = await load_referral_rates(session)
        assert rates.standard_bps == DEFAULT_REFERRAL_RATE_BPS
        assert rates.premium_bps == DEFAULT_REFERRAL_RATE_BPS
    finally:
        await _restore_rates(session_factory)


async def test_history_is_posted_paginated_and_per_user(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        first = await make_user(session, 22001)
        second = await make_user(session, 22002)
        first_account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=first.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        second_account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=second.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        for index in range(7):
            await fund_from_clearing(session, first_account.id, 10, key=f"phase9_history_{index}")
        transfer = await WalletLedgerService(session).post(
            operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
            idempotency_key="phase9_history_transfer",
            reference_type="test_transfer",
            reference_id=first_account.id,
            description_code="test.transfer",
            entries=(
                EntrySpec(account_id=first_account.id, amount=-50),
                EntrySpec(account_id=second_account.id, amount=50),
            ),
            metadata={"secret": "must-not-leak"},
        )
        # A draft transaction must never be visible.
        draft = LedgerTransaction(
            operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
            idempotency_key="phase9_history_draft",
            status=LedgerTransactionStatus.DRAFT,
            reference_type="test_draft",
            reference_id=first_account.id,
            description_code="test.draft",
            posted_at=None,
        )
        session.add(draft)
        await session.flush()
        session.add(
            LedgerEntry(
                transaction_id=draft.id,
                account_id=first_account.id,
                amount=1,
                balance_after=1,
            )
        )
        first_id = first.id
        second_id = second.id
        await session.commit()

    async with session_factory() as session:
        page = await TransactionHistoryService(session).list_user_transactions(
            first_id, page=1, page_size=5
        )
    assert page.total == 8
    assert page.pages == 2
    assert len(page.items) == 5
    assert all(item.status == "posted" for item in page.items)
    assert all(not hasattr(item, "metadata_json") for item in page.items)
    ids = [item.transaction_id for item in page.items]
    assert ids == sorted(ids, reverse=True)
    assert any(
        item.operation_type == "admin_adjustment" and item.amount == -50 for item in page.items
    )

    async with session_factory() as session:
        second_page = await TransactionHistoryService(session).list_user_transactions(
            first_id, page=2, page_size=5
        )
        second_user_page = await TransactionHistoryService(session).list_user_transactions(
            second_id, page=1, page_size=5
        )
    assert len(second_page.items) == 3
    assert second_user_page.total == 1
    assert second_user_page.items[0].amount == 50
    assert second_user_page.items[0].transaction_id == transfer.transaction_id

    # The draft transaction has an entry for the same account but is excluded.
    assert all(item.transaction_id != draft.id for item in page.items + second_page.items)


async def test_settlement_selects_premium_rate_and_updates_level(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    try:
        await _set_rate(session_factory, REFERRAL_STANDARD_KEY, 500)
        await _set_rate(session_factory, REFERRAL_PREMIUM_KEY, 2000)
        async with session_factory() as session:
            referrer = await make_user(session, 23001)
            standard = await make_user(session, 23002, referred_by_user_id=referrer.id)
            premium = await make_user(
                session, 23003, referred_by_user_id=referrer.id, is_premium=True
            )
            owner = await make_user(session, 23004)
            _standard_campaign, standard_task = await make_campaign_task(
                session, owner=owner, gross=100, max_completions=3, chat_id=-1002301
            )
            _premium_campaign, premium_task = await make_campaign_task(
                session, owner=owner, gross=100, max_completions=3, chat_id=-1002302
            )
            standard.completed_tasks_count = 9
            referrer_id = referrer.id
            standard_id = standard.id
            premium_id = premium.id
            standard_task_id = standard_task.id
            premium_task_id = premium_task.id
            await session.commit()

        standard_attempt = await _start(session_factory, standard_id, standard_task_id)
        await _settle(session_factory, standard_attempt.attempt_id, standard_id)
        premium_attempt = await _start(session_factory, premium_id, premium_task_id)
        await _settle(session_factory, premium_attempt.attempt_id, premium_id)

        async with session_factory() as session:
            rewards = (
                (await session.execute(select(ReferralReward).order_by(ReferralReward.id)))
                .scalars()
                .all()
            )
            carries = (
                (await session.execute(select(ReferralCarry).order_by(ReferralCarry.rate_bps)))
                .scalars()
                .all()
            )
            standard_user = await session.get(User, standard_id)
            bronze = (
                await session.execute(select(Level).where(Level.code == "bronze"))
            ).scalar_one()

        assert [reward.referred_user_id for reward in rewards] == [standard_id, premium_id]
        assert [reward.rate_bps for reward in rewards] == [500, 2000]
        assert [reward.reward_amount for reward in rewards] == [4, 18]
        assert all(reward.referrer_id == referrer_id for reward in rewards)
        assert rewards[0].status in {
            ReferralRewardStatus.PAID,
            ReferralRewardStatus.ACCRUED,
        }
        assert {carry.rate_bps for carry in carries} == {500, 2000}
        assert standard_user is not None
        assert standard_user.completed_tasks_count == 10
        assert standard_user.current_level_id == bronze.id
    finally:
        await _restore_rates(session_factory)


async def test_concurrent_settlement_same_user_counts_every_task(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 24001)
        worker = await make_user(session, 24002)
        _first_campaign, first_task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=1, chat_id=-1002401
        )
        _second_campaign, second_task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=1, chat_id=-1002402
        )
        worker.completed_tasks_count = 9
        worker_id = worker.id
        first_task_id = first_task.id
        second_task_id = second_task.id
        await session.commit()

    first_attempt = await _start(session_factory, worker_id, first_task_id)
    second_attempt = await _start(session_factory, worker_id, second_task_id)
    results = await asyncio.gather(
        _settle(session_factory, first_attempt.attempt_id, worker_id),
        _settle(session_factory, second_attempt.attempt_id, worker_id),
        return_exceptions=True,
    )
    assert not [result for result in results if isinstance(result, BaseException)]

    async with session_factory() as session:
        stored = await session.get(User, worker_id)
        bronze = (await session.execute(select(Level).where(Level.code == "bronze"))).scalar_one()
        completions = (
            await session.execute(select(func.count()).select_from(TaskCompletion))
        ).scalar_one()

    assert stored is not None
    assert stored.completed_tasks_count == 11
    assert stored.current_level_id == bronze.id
    assert completions == 2


async def test_history_uses_database_time_and_stable_order(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 25001)
        account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        await fund_from_clearing(session, account.id, 5, key="phase9_order")
        user_id = user.id
        await session.commit()

    async with session_factory() as session:
        page = await TransactionHistoryService(session).list_user_transactions(user_id)
    assert page.total == 1
    item = page.items[0]
    assert item.posted_at is not None
    assert item.posted_at.tzinfo is not None
    assert item.posted_at <= datetime.now(UTC)
