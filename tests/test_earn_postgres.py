"""Real-PostgreSQL Earn tests: listing, reservations, settlement, release, concurrency."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from db_helpers import (
    FixedClock,
    fund_from_clearing,
    make_campaign_task,
    make_fee_waiver,
    make_user,
)
from pr_point.application.chat_access import BotAccessUpdate, handle_bot_access_change
from pr_point.application.earn import (
    AlreadyActiveError,
    AlreadyCompletedError,
    CampaignExhaustedError,
    DuplicateReportError,
    EarnService,
    TaskNotAvailableError,
    UserNotEligibleError,
)
from pr_point.application.outbox import enqueue_notification, process_due_notifications
from pr_point.application.settlement import SettlementService, expire_due_attempts
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    TaskStatus,
    TaskType,
    WaiverStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.payment import FeeWaiver
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    UserHiddenTask,
)
from pr_point.infrastructure.db.models.trust import Report
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork


async def _account_balance(session_factory, *, owner_type, owner_id, account_type) -> int:
    async with session_factory() as session:
        return (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == owner_type,
                    WalletAccount.owner_id == owner_id,
                    WalletAccount.account_type == account_type,
                )
            )
        ).scalar_one()


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def _start(session_factory, user_id: int, task_id: int, *, ttl: int = 30):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(uow.session).create_attempt(user_id, task_id, ttl_minutes=ttl)


async def _settle(session_factory, attempt_id: int, user_id: int, *, clock=None):
    async with UnitOfWork(session_factory) as uow:
        return await SettlementService(uow.session, clock=clock).settle_attempt(
            attempt_id,
            user_id=user_id,
            verifier_result={"result": "pass"},
        )


async def test_listing_eligibility_counts_hide_and_country(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9001)
        worker = await make_user(session, 9002, country_code="RU")
        premium = await make_user(session, 9003, country_code="RU", is_premium=True)
        _channel, channel_task = await make_campaign_task(session, owner=owner, gross=100)
        group, group_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.SUBSCRIBE_GROUP,
            chat_id=-100555,
            gross=100,
        )
        premium_campaign, _ = await make_campaign_task(
            session, owner=owner, gross=100, premium_only=True, chat_id=-100666
        )
        country_campaign, _ = await make_campaign_task(
            session, owner=owner, gross=100, country_codes=("US",), chat_id=-100777
        )
        self_campaign, _ = await make_campaign_task(
            session, owner=worker, gross=100, chat_id=-100888
        )
        broke_campaign, _ = await make_campaign_task(
            session, owner=owner, gross=100, chat_id=-100999, fund=False
        )
        await session.commit()

    async with session_factory() as session:
        service = EarnService(session)
        page = await service.list_page(worker.id, "channel")
        counts = await service.counts(worker.id)
    ids = {card.task_id for card in page.items}
    assert channel_task.id in ids
    assert group_task.id not in ids
    assert all(
        card.campaign_id
        not in {premium_campaign.id, country_campaign.id, self_campaign.id, broke_campaign.id}
        for card in page.items
    )
    assert counts.channel == 1
    assert counts.group == 1

    async with session_factory() as session:
        premium_page = await EarnService(session).list_page(premium.id, "channel")
    assert premium_campaign.id in {card.campaign_id for card in premium_page.items}

    async with UnitOfWork(session_factory) as uow:
        assert await EarnService(uow.session).hide_task(worker.id, channel_task.id)
    async with UnitOfWork(session_factory) as uow:
        assert not await EarnService(uow.session).hide_task(worker.id, channel_task.id)
    async with session_factory() as session:
        hidden_page = await EarnService(session).list_page(worker.id, "channel")
    assert channel_task.id not in {card.task_id for card in hidden_page.items}
    assert group.id

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).set_country(worker.id, "KZ")
    async with session_factory() as session:
        stored = await session.get(User, worker.id)
        assert stored is not None
        assert stored.country_code == "KZ"
    with pytest.raises(UserNotEligibleError):
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).set_country(worker.id, "ZZ")


async def test_listing_paginates_in_stable_order(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9101)
        worker = await make_user(session, 9102)
        for index in range(7):
            await make_campaign_task(
                session,
                owner=owner,
                gross=100,
                chat_id=-100100 - index,
                title=f"Channel {index}",
            )
        await session.commit()

    async with session_factory() as session:
        service = EarnService(session)
        first = await service.list_page(worker.id, "channel", page=1, page_size=3)
        second = await service.list_page(worker.id, "channel", page=2, page_size=3)
        third = await service.list_page(worker.id, "channel", page=3, page_size=3)
    assert first.total == 7
    assert first.pages == 3
    assert first.has_next and not first.has_previous
    assert not third.has_next
    ids = [card.task_id for card in (*first.items, *second.items, *third.items)]
    assert ids == sorted(ids, reverse=True)
    assert len(set(ids)) == 7


async def test_start_reserves_once_and_repeated_start_is_idempotent(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9201)
        worker = await make_user(session, 9202)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=3
        )
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    result = await _start(session_factory, worker.id, task_id)
    assert not result.already_active
    assert await _count(session_factory, TaskAttempt) == 1
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=result.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )

    repeated = await _start(session_factory, worker.id, task_id)
    assert repeated.already_active
    assert repeated.attempt_id == result.attempt_id
    assert await _count(session_factory, TaskAttempt) == 1
    async with session_factory() as session:
        reserve_count = (
            await session.execute(
                select(func.count())
                .select_from(text("ledger_transactions"))
                .where(text("operation_type = 'attempt_reserve'"))
            )
        ).scalar_one()
    assert reserve_count == 1

    async with session_factory() as session:
        with pytest.raises(AlreadyActiveError):
            await EarnService(session).preflight(worker.id, task_id)


async def test_start_rejects_completed_self_and_unfunded(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9301)
        worker = await make_user(session, 9302)
        campaign, task = await make_campaign_task(session, owner=owner, gross=100)
        self_campaign, self_task = await make_campaign_task(
            session, owner=worker, gross=100, chat_id=-100333
        )
        broke_campaign, broke_task = await make_campaign_task(
            session, owner=owner, gross=100, chat_id=-100444, fund=False
        )
        task_id = task.id
        self_task_id = self_task.id
        broke_task_id = broke_task.id
        campaign_id = campaign.id
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(UserNotEligibleError):
            await EarnService(session).preflight(worker.id, self_task_id)
        with pytest.raises(CampaignExhaustedError):
            await EarnService(session).preflight(worker.id, broke_task_id)

    result = await _start(session_factory, worker.id, task_id)
    await _settle(session_factory, result.attempt_id, worker.id)
    async with session_factory() as session:
        with pytest.raises(AlreadyCompletedError):
            await EarnService(session).preflight(worker.id, task_id)
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )
    assert self_campaign.id and broke_campaign.id


async def test_settlement_is_exactly_once_and_credits_balances(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9401)
        worker = await make_user(session, 9402)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=2, fee_bps=1000
        )
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    result = await _start(session_factory, worker.id, task_id)
    outcome = await _settle(session_factory, result.attempt_id, worker.id)
    assert not outcome.duplicate
    assert outcome.reward_points == 90
    assert outcome.platform_fee_points == 10
    assert await _count(session_factory, TaskCompletion) == 1
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.USER,
            owner_id=worker.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        == 90
    )
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.SYSTEM,
            owner_id=0,
            account_type=WalletAccountType.PLATFORM_FEE_REVENUE,
        )
        == 10
    )
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=result.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 0
    )
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, result.attempt_id)
        stored_task = await session.get(Task, task_id)
        stored_campaign = await session.get(Campaign, campaign_id)
        stored_user = await session.get(User, worker.id)
        assert attempt is not None and attempt.status is AttemptStatus.SETTLED
        assert stored_task is not None and stored_task.completed_count == 1
        assert stored_campaign is not None and stored_campaign.status is CampaignStatus.ACTIVE
        assert stored_user is not None and stored_user.completed_tasks_count == 1
    assert await _count(session_factory, NotificationOutbox) == 2

    duplicate = await _settle(session_factory, result.attempt_id, worker.id)
    assert duplicate.duplicate
    assert await _count(session_factory, TaskCompletion) == 1
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.USER,
            owner_id=worker.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        == 90
    )


async def test_capacity_reached_completes_campaign(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9501)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=1
        )
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    worker = None
    async with session_factory() as session:
        worker = await make_user(session, 9502)
        worker_id = worker.id
        await session.commit()
    result = await _start(session_factory, worker_id, task_id)
    await _settle(session_factory, result.attempt_id, worker_id)
    async with session_factory() as session:
        stored_campaign = await session.get(Campaign, campaign_id)
        stored_task = await session.get(Task, task_id)
        assert stored_campaign is not None
        assert stored_campaign.status is CampaignStatus.COMPLETED
        assert stored_campaign.draining_started_at is None
        assert stored_campaign.closed_at is not None
        assert stored_task is not None and stored_task.status is TaskStatus.COMPLETED

    async with session_factory() as session:
        with pytest.raises(TaskNotAvailableError):
            await EarnService(session).preflight(worker_id, task_id)


async def test_draining_campaign_settles_outstanding_attempt(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9551)
        worker = await make_user(session, 9552)
        campaign, task = await make_campaign_task(session, owner=owner, gross=100)
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    result = await _start(session_factory, worker.id, task_id)
    async with session_factory() as session:
        other = await make_user(session, 9553)
        other_id = other.id
        await session.commit()
    async with UnitOfWork(session_factory) as uow:
        stored = await uow.session.get(Campaign, campaign_id)
        assert stored is not None
        stored.status = CampaignStatus.DRAINING
        stored.draining_started_at = datetime.now(UTC)
    async with session_factory() as session:
        with pytest.raises(TaskNotAvailableError):
            await EarnService(session).preflight(other_id, task_id)
    outcome = await _settle(session_factory, result.attempt_id, worker.id)
    assert outcome.reward_points == 90


async def test_fee_waiver_resolved_at_settlement(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9601)
        worker = await make_user(session, 9602)
        _, task = await make_campaign_task(session, owner=owner, gross=100, fee_bps=1000)
        _, expired_task = await make_campaign_task(
            session, owner=owner, gross=100, fee_bps=1000, chat_id=-100222
        )
        task_id = task.id
        expired_task_id = expired_task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        await make_fee_waiver(uow.session, await uow.session.get(User, worker_id))
    outcome = await _settle(session_factory, result.attempt_id, worker_id)
    assert outcome.fee_rate_bps == 0
    assert outcome.platform_fee_points == 0
    assert outcome.reward_points == 100
    assert outcome.fee_waiver_id is not None
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, result.attempt_id)
        assert attempt is not None and attempt.fee_rate_bps == 1000

    async with UnitOfWork(session_factory) as uow:
        await make_fee_waiver(
            uow.session,
            await uow.session.get(User, worker_id),
            starts_at=datetime.now(UTC) - timedelta(days=2),
            ends_at=datetime.now(UTC) - timedelta(days=1),
            status=WaiverStatus.ACTIVE,
        )
        first_waiver = (
            (
                await uow.session.execute(
                    select(FeeWaiver).where(FeeWaiver.user_id == worker_id).order_by(FeeWaiver.id)
                )
            )
            .scalars()
            .first()
        )
        assert first_waiver is not None
        first_waiver.status = WaiverStatus.REVOKED
    expired_result = await _start(session_factory, worker_id, expired_task_id)
    expired_outcome = await _settle(session_factory, expired_result.attempt_id, worker_id)
    assert expired_outcome.fee_rate_bps == 1000
    assert expired_outcome.platform_fee_points == 10


async def test_referral_reward_funded_and_accrued(clean_db, session_factory) -> None:
    async with session_factory() as session:
        referrer = await make_user(session, 9701)
        performer = await make_user(session, 9702, referred_by_user_id=referrer.id)
        owner = await make_user(session, 9703)
        _, funded_task = await make_campaign_task(session, owner=owner, gross=100)
        _, accrued_task = await make_campaign_task(session, owner=owner, gross=100, chat_id=-100333)
        funded_task_id = funded_task.id
        accrued_task_id = accrued_task.id
        performer_id = performer.id
        await session.commit()

    marketing = None
    async with UnitOfWork(session_factory) as uow:
        marketing = await WalletLedgerService(uow.session).get_system_account(
            WalletAccountType.MARKETING_BUDGET
        )
        await fund_from_clearing(uow.session, marketing.id, 9, key="test_marketing_fund")

    funded = await _start(session_factory, performer_id, funded_task_id)
    await _settle(session_factory, funded.attempt_id, performer_id)
    async with session_factory() as session:
        rewards = (
            await session.execute(
                select(text("status"), func.count())
                .select_from(text("referral_rewards"))
                .group_by(text("status"))
            )
        ).all()
    assert [(row[0], row[1]) for row in rewards] == [("paid", 1)]

    accrued = await _start(session_factory, performer_id, accrued_task_id)
    await _settle(session_factory, accrued.attempt_id, performer_id)
    async with session_factory() as session:
        accrued_rewards = (
            await session.execute(
                select(func.count())
                .select_from(text("referral_rewards"))
                .where(text("status = 'accrued'"))
            )
        ).scalar_one()
    assert accrued_rewards == 1


async def test_release_returns_reservation_exactly_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9801)
        worker = await make_user(session, 9802)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=2
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        first = await SettlementService(uow.session).release_attempt(
            result.attempt_id, status=AttemptStatus.FAILED, failure_code="test"
        )
    assert first.released
    async with UnitOfWork(session_factory) as uow:
        second = await SettlementService(uow.session).release_attempt(
            result.attempt_id, status=AttemptStatus.FAILED, failure_code="test"
        )
    assert not second.released
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )
    assert await _count(session_factory, TaskCompletion) == 0
    assert await _count(session_factory, TaskAttempt) == 1

    expired = await _start(session_factory, worker_id, task_id, ttl=1)
    outcome = await _settle(
        session_factory,
        expired.attempt_id,
        worker_id,
        clock=FixedClock(expired.expires_at + timedelta(seconds=1)),
    )
    assert outcome.expired
    assert outcome.released
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )


async def test_permission_loss_pauses_and_preserves_reservations(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9901)
        worker = await make_user(session, 9902)
        campaign, task = await make_campaign_task(session, owner=owner, gross=100)
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    update = BotAccessUpdate(
        chat_id=-1001234567890,
        chat_type="channel",
        title="Test channel",
        member_status="left",
        update_id=42,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        summary = await handle_bot_access_change(uow.session, update)
    assert summary.campaigns_paused == 1
    assert summary.tasks_paused == 1
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        task = await session.get(Task, task_id)
        attempt = await session.get(TaskAttempt, result.attempt_id)
        outbox = (
            await session.execute(select(func.count()).select_from(NotificationOutbox))
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is not None
        assert campaign.pause_reason.value == "bot_lost_admin"
        assert task is not None and task.status is TaskStatus.PAUSED
        assert attempt is not None and attempt.status in {
            AttemptStatus.STARTED,
            AttemptStatus.WAITING,
        }
        assert outbox >= 1

    async with session_factory() as session:
        other = await make_user(session, 9903)
        other_id = other.id
        await session.commit()
    async with session_factory() as session:
        with pytest.raises(TaskNotAvailableError):
            await EarnService(session).preflight(other_id, task_id)

    restored = BotAccessUpdate(
        chat_id=-1001234567890,
        chat_type="channel",
        title="Test channel",
        member_status="administrator",
        update_id=43,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restored)
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED

    outcome = await _settle(session_factory, result.attempt_id, worker_id)
    assert outcome.reward_points == 90


async def test_outbox_retries_and_dead_letters(clean_db, session_factory) -> None:
    now = datetime.now(UTC) + timedelta(seconds=5)

    class FlakySender:
        def __init__(self, failures: int) -> None:
            self.failures = failures
            self.calls = 0

        async def send(self, notification: NotificationOutbox) -> None:
            self.calls += 1
            if self.calls <= self.failures:
                raise RuntimeError("telegram down")

    async with UnitOfWork(session_factory) as uow:
        await enqueue_notification(
            uow.session,
            event_type="test",
            template_key="notify.task.settled",
            idempotency_key="outbox-test",
        )
        await enqueue_notification(
            uow.session,
            event_type="test",
            template_key="notify.task.settled",
            idempotency_key="outbox-test",
        )
    assert await _count(session_factory, NotificationOutbox) == 1

    sender = FlakySender(failures=2)
    assert await process_due_notifications(session_factory, sender, now=now) == 0
    assert (
        await process_due_notifications(session_factory, sender, now=now + timedelta(seconds=61))
        == 0
    )
    assert (
        await process_due_notifications(session_factory, sender, now=now + timedelta(seconds=122))
        == 1
    )
    async with session_factory() as session:
        row = (await session.execute(select(NotificationOutbox))).scalar_one()
        assert row.status.value == "sent"
        assert row.attempts == 3

    async with UnitOfWork(session_factory) as uow:
        await enqueue_notification(
            uow.session,
            event_type="test",
            template_key="notify.task.settled",
            idempotency_key="outbox-dead",
        )

    class AlwaysFailing:
        async def send(self, notification: NotificationOutbox) -> None:
            raise RuntimeError("telegram down")

    await process_due_notifications(
        session_factory, AlwaysFailing(), now=now + timedelta(minutes=5), max_attempts=1
    )
    async with session_factory() as session:
        dead = (
            await session.execute(
                select(NotificationOutbox).where(
                    NotificationOutbox.idempotency_key == "outbox-dead"
                )
            )
        ).scalar_one()
        assert dead.status.value == "dead"


async def test_language_switch_does_not_corrupt_attempt(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9951)
        worker = await make_user(session, 9952, locale="ru")
        _, task = await make_campaign_task(session, owner=owner, gross=100)
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(User, worker_id)
        assert user is not None
        user.locale = "en"
    outcome = await _settle(session_factory, result.attempt_id, worker_id)
    assert outcome.reward_points == 90
    async with session_factory() as session:
        locale = (
            await session.execute(
                select(NotificationOutbox.locale).where(
                    NotificationOutbox.event_type == "task.settled"
                )
            )
        ).scalar_one()
        attempt = await session.get(TaskAttempt, result.attempt_id)
        assert locale == "en"
        assert attempt is not None and attempt.status is AttemptStatus.SETTLED


async def test_hide_and_report_are_idempotent_and_auditable(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 9961)
        worker = await make_user(session, 9962)
        _, task = await make_campaign_task(session, owner=owner, gross=100)
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        assert await EarnService(uow.session).hide_task(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        assert not await EarnService(uow.session).hide_task(worker_id, task_id)
    assert await _count(session_factory, UserHiddenTask) == 1
    assert await _count(session_factory, TaskAttempt) == 0

    async with UnitOfWork(session_factory) as uow:
        report_id = await EarnService(uow.session).report_task(
            worker_id,
            task_id,
            reason_code="spam",
            comment="  repeated  ",
        )
    async with session_factory() as session:
        report = await session.get(Report, report_id)
        assert report is not None
        assert report.comment == "repeated"
        assert report.reason_code == "spam"
    with pytest.raises(DuplicateReportError):
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).report_task(worker_id, task_id, reason_code="other")
    with pytest.raises(UserNotEligibleError):
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).report_task(worker_id, task_id, reason_code="unknown")


@pytest.mark.parametrize("run", range(5))
async def test_concurrent_same_user_start_reserves_once(
    clean_db, session_factory, run: int
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 10001 + run)
        worker = await make_user(session, 10101 + run)
        _, task = await make_campaign_task(session, owner=owner, gross=100, max_completions=3)
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    results = await asyncio.gather(
        _start(session_factory, worker_id, task_id),
        _start(session_factory, worker_id, task_id),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    assert len(successes) == 2
    assert sum(1 for r in successes if not r.already_active) == 1
    assert await _count(session_factory, TaskAttempt) == 1
    async with session_factory() as session:
        reserve_count = (
            await session.execute(
                select(func.count())
                .select_from(text("ledger_transactions"))
                .where(text("operation_type = 'attempt_reserve'"))
            )
        ).scalar_one()
    assert reserve_count == 1


@pytest.mark.parametrize("run", range(5))
async def test_concurrent_different_users_respect_capacity(
    clean_db, session_factory, run: int
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 11001 + run)
        first = await make_user(session, 11101 + run)
        second = await make_user(session, 11201 + run)
        _, task = await make_campaign_task(session, owner=owner, gross=100, max_completions=1)
        task_id = task.id
        first_id = first.id
        second_id = second.id
        await session.commit()

    results = await asyncio.gather(
        _start(session_factory, first_id, task_id),
        _start(session_factory, second_id, task_id),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    failures = [r for r in results if isinstance(r, BaseException)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], CampaignExhaustedError)
    assert await _count(session_factory, TaskAttempt) == 1


async def test_temporary_verification_leaves_attempt_recoverable(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 13001)
        worker = await make_user(session, 13002)
        _, task = await make_campaign_task(session, owner=owner, gross=100)
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).record_verification(
            result.attempt_id,
            result="temporary_failure",
            member_status=None,
            detail="network",
        )
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, result.attempt_id)
        assert attempt is not None
        assert attempt.status in {AttemptStatus.STARTED, AttemptStatus.WAITING}
        assert attempt.verifier_payload["last_check"]["result"] == "temporary_failure"
    assert await _count(session_factory, TaskCompletion) == 0

    outcome = await _settle(session_factory, result.attempt_id, worker_id)
    assert outcome.reward_points == 90


async def test_unavailable_campaign_releases_reservation_to_escrow(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 13101)
        worker = await make_user(session, 13102)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=2
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        stored = await uow.session.get(Campaign, campaign_id)
        assert stored is not None
        stored.status = CampaignStatus.CANCELLED
    outcome = await _settle(session_factory, result.attempt_id, worker_id)
    assert outcome.released
    assert outcome.completion_id is None
    assert await _count(session_factory, TaskCompletion) == 0
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )


async def test_expire_due_attempts_is_repeatable(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 13201)
        worker = await make_user(session, 13202)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=2
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    result = await _start(session_factory, worker_id, task_id, ttl=1)
    after_expiry = result.expires_at + timedelta(seconds=1)
    clock = FixedClock(after_expiry)
    assert await expire_due_attempts(session_factory, clock=clock) == 1
    assert await expire_due_attempts(session_factory, clock=clock) == 0
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, result.attempt_id)
        assert attempt is not None and attempt.status is AttemptStatus.EXPIRED
    assert (
        await _account_balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )
