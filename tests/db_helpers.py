"""Helpers that build real Phase 2 rows for integration and concurrency tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    CampaignTargetType,
    LedgerOperationType,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
)


async def make_user(
    session: AsyncSession,
    telegram_id: int,
    *,
    referral_code: str | None = None,
    referred_by_user_id: int | None = None,
) -> User:
    user = User(
        telegram_id=telegram_id,
        locale="ru",
        referral_code=referral_code or f"test-{telegram_id}",
        referred_by_user_id=referred_by_user_id,
    )
    session.add(user)
    await session.flush()
    return user


async def make_user_account(session: AsyncSession, user_id: int) -> int:
    account = await WalletLedgerService(session).get_or_create_account(
        owner_type=WalletOwnerType.USER,
        owner_id=user_id,
        account_type=WalletAccountType.USER_AVAILABLE,
    )
    return account.id


async def fund_from_clearing(
    session: AsyncSession,
    account_id: int,
    amount: int,
    *,
    key: str,
) -> int:
    ledger = WalletLedgerService(session)
    clearing = await ledger.get_system_account(WalletAccountType.PAYMENT_CLEARING)
    result = await ledger.post(
        operation_type=LedgerOperationType.STARS_TOPUP,
        idempotency_key=key,
        reference_type="test_funding",
        reference_id=account_id,
        description_code="test.funding",
        entries=(
            EntrySpec(account_id=clearing.id, amount=-amount),
            EntrySpec(account_id=account_id, amount=amount),
        ),
    )
    return result.transaction_id


async def transfer(
    session: AsyncSession,
    *,
    source_account_id: int,
    destination_account_id: int,
    amount: int,
    key: str,
    operation_type: LedgerOperationType = LedgerOperationType.ADMIN_ADJUSTMENT,
) -> int:
    ledger = WalletLedgerService(session)
    result = await ledger.post(
        operation_type=operation_type,
        idempotency_key=key,
        reference_type="test_transfer",
        reference_id=source_account_id,
        description_code="test.transfer",
        entries=(
            EntrySpec(account_id=source_account_id, amount=-amount),
            EntrySpec(account_id=destination_account_id, amount=amount),
        ),
    )
    return result.transaction_id


async def make_settled_completion(
    session: AsyncSession,
    *,
    owner: User,
    performer: User,
    task_number: int = 0,
    gross: int = 100,
    fee_bps: int = 1000,
) -> TaskCompletion:
    """Create the minimum consistent campaign/task/attempt/completion graph."""
    campaign = Campaign(
        owner_id=owner.id,
        task_type=TaskType.SUBSCRIBE_CHANNEL,
        target_type=CampaignTargetType.CHANNEL,
        verification_mode=VerifierMode.AUTOMATIC,
        budget_total=1000,
        gross_cost_per_completion=gross,
        max_completions=1000 // gross,
        fee_rate_bps=fee_bps,
        performer_share_bps=10_000 - fee_bps,
        fee_policy_snapshot={"rounding_version": 1},
        content_locale="ru",
        instructions="test",
        status=CampaignStatus.DRAFT,
    )
    session.add(campaign)
    await session.flush()

    task = Task(
        campaign_id=campaign.id,
        source_kind=TaskSourceKind.MANUAL,
        task_type=TaskType.SUBSCRIBE_CHANNEL,
        verifier_mode=VerifierMode.AUTOMATIC,
        instructions="test",
        content_locale="ru",
        max_completions=1000 // gross,
        status=TaskStatus.DRAFT,
    )
    session.add(task)
    await session.flush()

    escrow = await WalletLedgerService(session).get_or_create_account(
        owner_type=WalletOwnerType.ATTEMPT,
        owner_id=task.id * 1000 + task_number + 1,
        account_type=WalletAccountType.ATTEMPT_ESCROW,
    )
    attempt = TaskAttempt(
        task_id=task.id,
        user_id=performer.id,
        reserved_amount=gross,
        fee_rate_bps=fee_bps,
        performer_share_bps=10_000 - fee_bps,
        fee_policy_snapshot={"rounding_version": 1},
        escrow_account_id=escrow.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    session.add(attempt)
    await session.flush()

    await fund_from_clearing(
        session,
        escrow.id,
        gross,
        key=f"test_attempt_fund:{attempt.id}",
    )

    fee = gross * fee_bps // 10_000
    performer_reward = gross - fee
    platform_fee = await WalletLedgerService(session).get_system_account(
        WalletAccountType.PLATFORM_FEE_REVENUE
    )
    performer_account_id = await make_user_account(session, performer.id)
    settlement = await WalletLedgerService(session).post(
        operation_type=LedgerOperationType.ATTEMPT_SETTLE,
        idempotency_key=f"task_attempt_settlement:{attempt.id}",
        reference_type="task_attempt",
        reference_id=attempt.id,
        description_code="test.settlement",
        entries=(
            EntrySpec(account_id=escrow.id, amount=-gross),
            EntrySpec(account_id=performer_account_id, amount=performer_reward),
            EntrySpec(account_id=platform_fee.id, amount=fee),
        ),
    )
    attempt.status = AttemptStatus.SETTLED
    attempt.settled_at = datetime.now(UTC)

    completion = TaskCompletion(
        task_id=task.id,
        user_id=performer.id,
        attempt_id=attempt.id,
        verifier_type=TaskType.SUBSCRIBE_CHANNEL,
        verifier_result={"result": "pass"},
        gross_cost=gross,
        performer_reward=performer_reward,
        platform_fee=fee,
        fee_rate_bps=fee_bps,
        settlement_transaction_id=settlement.transaction_id,
    )
    session.add(completion)
    await session.flush()
    return completion
