"""Helpers that build real Phase 2 rows for integration and concurrency tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    CampaignTargetType,
    LedgerOperationType,
    StarOrderStatus,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    VerifierMode,
    WaiverStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
    Campaign,
    CampaignCountry,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.payment import FeeWaiver, StarOrder
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
)


class FixedClock:
    """Deterministic test clock. Production never imports this helper."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    async def now(self, session: AsyncSession) -> datetime:
        return self.moment


async def make_user(
    session: AsyncSession,
    telegram_id: int,
    *,
    referral_code: str | None = None,
    referred_by_user_id: int | None = None,
    country_code: str | None = None,
    is_premium: bool = False,
    locale: str = "ru",
) -> User:
    user = User(
        telegram_id=telegram_id,
        locale=locale,
        referral_code=referral_code or f"test-{telegram_id}",
        referred_by_user_id=referred_by_user_id,
        country_code=country_code,
        is_premium=is_premium,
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


async def make_campaign_task(
    session: AsyncSession,
    *,
    owner: User,
    task_type: TaskType = TaskType.SUBSCRIBE_CHANNEL,
    gross: int = 100,
    max_completions: int = 3,
    fee_bps: int = 1000,
    status: CampaignStatus = CampaignStatus.ACTIVE,
    task_status: TaskStatus = TaskStatus.ACTIVE,
    chat_id: int = -1001234567890,
    country_codes: tuple[str, ...] = (),
    premium_only: bool = False,
    retention_days: int | None = None,
    title: str | None = "Test channel",
    target_url: str | None = None,
    message_id: int = 123,
    verifier_config: dict[str, object] | None = None,
    verifier_mode: VerifierMode | None = None,
    target_bot_username: str | None = None,
    web_app_url: str | None = None,
    fund: bool = True,
) -> tuple[Campaign, Task]:
    """Create a funded active campaign and its single manual task."""
    defaults = {
        TaskType.VIEW_POST: VerifierMode.TIMED_CONFIRMATION,
        TaskType.BOT_ACTION: VerifierMode.MANUAL,
        TaskType.REACTION: VerifierMode.AUTOMATIC,
        TaskType.WEB_APP: VerifierMode.MANUAL,
        TaskType.PREMIUM_BOOST: VerifierMode.AUTOMATIC,
    }
    mode = verifier_mode or defaults.get(task_type, VerifierMode.AUTOMATIC)
    if task_type is TaskType.REACTION:
        target_type = CampaignTargetType.CHANNEL
    elif task_type is TaskType.BOT_ACTION:
        target_type = CampaignTargetType.BOT
    elif task_type is TaskType.WEB_APP:
        target_type = CampaignTargetType.WEB_APP
    elif task_type is TaskType.SUBSCRIBE_GROUP:
        target_type = CampaignTargetType.GROUP
    elif task_type is TaskType.VIEW_POST:
        target_type = CampaignTargetType.POST
    else:
        target_type = CampaignTargetType.CHANNEL
    if target_url is None:
        if task_type is TaskType.VIEW_POST or task_type is TaskType.REACTION:
            target_url = f"https://t.me/test_channel/{message_id}"
        elif task_type is TaskType.BOT_ACTION:
            target_url = "https://t.me/test_action_bot"
        elif task_type is TaskType.WEB_APP:
            target_url = "https://example.com/mini-app"
        else:
            target_url = "https://t.me/test_channel"
    if target_bot_username is None and task_type is TaskType.BOT_ACTION:
        target_bot_username = "test_action_bot"
    if web_app_url is None and task_type is TaskType.WEB_APP:
        web_app_url = target_url
    needs_message = task_type in {TaskType.VIEW_POST, TaskType.REACTION}
    budget = gross * max_completions
    campaign = Campaign(
        owner_id=owner.id,
        title=title,
        task_type=task_type,
        target_type=target_type,
        target_chat_id=chat_id,
        target_message_id=message_id if needs_message else None,
        target_url=target_url,
        verification_mode=mode,
        budget_total=budget,
        gross_cost_per_completion=gross,
        max_completions=max_completions,
        fee_rate_bps=fee_bps,
        performer_share_bps=10_000 - fee_bps,
        fee_policy_snapshot={"rounding_version": 1},
        content_locale="ru",
        instructions="Follow the target.",
        premium_only=premium_only,
        retention_days=retention_days,
        status=status,
        activated_at=datetime.now(UTC),
    )
    session.add(campaign)
    await session.flush()

    task = Task(
        campaign_id=campaign.id,
        source_kind=TaskSourceKind.MANUAL,
        task_type=task_type,
        target_chat_id=chat_id,
        target_message_id=message_id if needs_message else None,
        target_bot_username=target_bot_username,
        web_app_url=web_app_url,
        verifier_mode=mode,
        verifier_config=dict(verifier_config or {}),
        instructions="Follow the target.",
        content_locale="ru",
        max_completions=max_completions,
        retention_days=retention_days,
        status=task_status,
        activated_at=datetime.now(UTC),
    )
    session.add(task)
    await session.flush()

    for code in country_codes:
        session.add(CampaignCountry(campaign_id=campaign.id, country_code=code))
    await session.flush()

    if fund:
        escrow = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign.id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        await fund_from_clearing(
            session, escrow.id, budget, key=f"test_campaign_fund:{campaign.id}"
        )
    return campaign, task


async def make_fee_waiver(
    session: AsyncSession,
    user: User,
    *,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    status: WaiverStatus = WaiverStatus.ACTIVE,
) -> FeeWaiver:
    now = datetime.now(UTC)
    order = StarOrder(
        user_id=user.id,
        payload=f"test-waiver-{user.id}-{now.timestamp()}",
        stars_amount=1,
        points_amount=1,
        status=StarOrderStatus.PAID,
        expires_at=now + timedelta(days=30),
        paid_at=now,
    )
    session.add(order)
    await session.flush()
    waiver = FeeWaiver(
        user_id=user.id,
        source_order_id=order.id,
        starts_at=starts_at or now - timedelta(hours=1),
        ends_at=ends_at or now + timedelta(days=1),
        status=status,
    )
    session.add(waiver)
    await session.flush()
    return waiver
