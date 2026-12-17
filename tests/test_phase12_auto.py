"""Phase 12: auto sources, ingestion, queue, worker, and finance invariants."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from db_helpers import FixedClock, fund_from_clearing, make_user, make_user_account
from pr_point.application.auto_campaigns import (
    AutoCampaignDraft,
    AutoCampaignError,
    AutoCampaignService,
)
from pr_point.application.auto_sources import AutoSourceError, AutoSourceService
from pr_point.application.auto_worker import (
    expire_deferred_work,
    process_due_auto_work,
    record_work_failure,
    sweep_auto_work,
)
from pr_point.application.campaigns import CampaignService
from pr_point.application.clock import DatabaseClock
from pr_point.application.earn import EarnService, TaskNotAvailableError
from pr_point.application.ingestion import (
    ChannelPostEvent,
    MembershipEvent,
    claim_inbox,
    ingest_channel_post,
    ingest_edited_channel_post,
    ingest_membership,
)
from pr_point.application.settlement import SettlementService
from pr_point.domain.enums import (
    AttemptStatus,
    AutoSourceStatus,
    AutoWorkStatus,
    CampaignStatus,
    PauseReason,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourcePost,
    Campaign,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.platform_tables import (
    NotificationOutbox,
    TelegramUpdateInbox,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

SOURCE_CHAT_ID = -1009876543210
SOURCE_USERNAME = "auto_channel"


async def make_source(
    session,
    owner_id: int,
    *,
    chat_id: int = SOURCE_CHAT_ID,
    username: str = SOURCE_USERNAME,
    status: AutoSourceStatus = AutoSourceStatus.ACTIVE,
    ingestion: bool = True,
    member: bool = True,
) -> AutoSourceConnection:
    connection = AutoSourceConnection(
        owner_id=owner_id,
        telegram_chat_id=chat_id,
        username=username,
        title="Auto channel",
        status=status,
        ingestion_enabled=ingestion,
        bot_member_status="member" if member else "left",
        bot_is_member=member,
        membership_observed_at=datetime.now(UTC),
    )
    session.add(connection)
    await session.flush()
    return connection


async def funded_owner(session, telegram_id: int, amount: int = 1000):
    owner = await make_user(session, telegram_id)
    account_id = await make_user_account(session, owner.id)
    await fund_from_clearing(session, account_id, amount, key=f"p12_topup:{telegram_id}")
    return owner, account_id


def auto_draft(
    *, budget: int = 300, gross: int = 100, title: str = "Auto post"
) -> AutoCampaignDraft:
    return AutoCampaignDraft(
        title=title,
        budget_total=budget,
        gross_cost_per_completion=gross,
        instructions="Open the post and confirm.",
        content_locale="ru",
    )


async def create_auto_campaign(
    session, owner_id: int, source_id: int, *, key: str, budget: int = 300, gross: int = 100
) -> Campaign:
    return await AutoCampaignService(session).create_and_fund(
        owner_id, source_id, auto_draft(budget=budget, gross=gross), creation_key=key
    )


def post_event(message_id: int = 1, *, update_id: int = 10, occurred: datetime | None = None):
    return ChannelPostEvent(
        chat_id=SOURCE_CHAT_ID,
        message_id=message_id,
        chat_username=SOURCE_USERNAME,
        chat_title="Auto channel",
        occurred_at=occurred or datetime.now(UTC),
        update_id=update_id,
    )


# ------------------------------------------------------------------ sources


async def test_chat_shared_selection_is_single_use_and_owner_bound(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30001)
        other = await make_user(uow.session, 30002)
        service = AutoSourceService(uow.session)
        request = await service.create_request(
            owner_id=owner.id, telegram_user_id=owner.telegram_id, bot_id=777
        )
        request_id = request.request_id
        owner_id, owner_tg, other_tg = owner.id, owner.telegram_id, other.telegram_id

    with pytest.raises(AutoSourceError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await AutoSourceService(uow.session).consume_chat_shared(
                bot_id=777,
                telegram_user_id=other_tg,
                request_id=request_id,
                chat_id=SOURCE_CHAT_ID,
                username=SOURCE_USERNAME,
                title="Auto channel",
                update_id=11,
            )
    assert exc.value.code == "request_not_owned"

    with pytest.raises(AutoSourceError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await AutoSourceService(uow.session).consume_chat_shared(
                bot_id=777,
                telegram_user_id=owner_tg,
                request_id=request_id,
                chat_id=-100123,
                username="bad name",
                title="x",
                update_id=12,
            )
    assert exc.value.code == "source_not_public"

    async with UnitOfWork(session_factory) as uow:
        connection = await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username=SOURCE_USERNAME,
            title="Auto channel",
            update_id=13,
        )
        assert connection.status is AutoSourceStatus.ACTIVE
        assert connection.ingestion_enabled
        connection_id = connection.id

    with pytest.raises(AutoSourceError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await AutoSourceService(uow.session).consume_chat_shared(
                bot_id=777,
                telegram_user_id=owner_tg,
                request_id=request_id,
                chat_id=SOURCE_CHAT_ID,
                username=SOURCE_USERNAME,
                title="Auto channel",
                update_id=14,
            )
    assert exc.value.code == "request_already_used"

    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(AutoSourceConnection))
        ).scalar_one() == 1
        assert (
            await session.execute(
                select(AutoSourceConnection.id).where(
                    AutoSourceConnection.id == connection_id,
                    AutoSourceConnection.owner_id == owner_id,
                )
            )
        ).scalar_one() == connection_id


async def test_stale_chat_shared_cannot_overwrite_membership_loss(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30003)
        source = await make_source(uow.session, owner.id)
        source_id = source.id
        owner_id, owner_tg = owner.id, owner.telegram_id
    async with UnitOfWork(session_factory) as uow:
        await AutoSourceService(uow.session).observe_membership(
            chat_id=SOURCE_CHAT_ID,
            chat_type="channel",
            member_status="left",
            update_id=500,
        )
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    with pytest.raises(AutoSourceError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await AutoSourceService(uow.session).consume_chat_shared(
                bot_id=777,
                telegram_user_id=owner_tg,
                request_id=request_id,
                chat_id=SOURCE_CHAT_ID,
                username=SOURCE_USERNAME,
                title="Auto channel",
                update_id=400,
            )
    assert exc.value.code == "selection_stale"
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None
        assert source.ingestion_enabled is False
        assert source.bot_is_member is False


# ---------------------------------------------------------------- ingestion


async def test_channel_post_creates_one_work_row_and_duplicates_are_safe(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30010)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="ingest-1")
        campaign_id = (
            await uow.session.execute(
                select(AutoCampaign.campaign_id).where(
                    AutoCampaign.source_connection_id == source.id
                )
            )
        ).scalar_one()
        await ingest_channel_post(uow.session, event=post_event(), max_queue_rows=100)
    async with UnitOfWork(session_factory) as uow:
        # At-least-once redelivery with a different update id must not duplicate.
        await ingest_channel_post(uow.session, event=post_event(update_id=11), max_queue_rows=100)
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(AutoSourcePost))
        ).scalar_one() == 1
        work = (
            await session.execute(
                select(AutoCampaignWork).where(
                    AutoCampaignWork.auto_campaign_id
                    == select(AutoCampaign.id)
                    .where(AutoCampaign.campaign_id == campaign_id)
                    .scalar_subquery()
                )
            )
        ).scalar_one()
        assert work.status is AutoWorkStatus.PENDING
        assert work.task_id is None


async def test_queue_cap_creates_tombstone_and_rate_limited_notice(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30011)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="cap-1")
        await ingest_channel_post(uow.session, event=post_event(1, update_id=20), max_queue_rows=1)
        await ingest_channel_post(uow.session, event=post_event(2, update_id=21), max_queue_rows=1)
        await ingest_channel_post(uow.session, event=post_event(3, update_id=22), max_queue_rows=1)
        auto = (await uow.session.execute(select(AutoCampaign))).scalar_one()
        assert auto.capacity_dropped_total == 2
        assert auto.capacity_notice_last_at is not None
    async with session_factory() as session:
        dropped = (
            (
                await session.execute(
                    select(AutoCampaignWork).where(
                        AutoCampaignWork.status == AutoWorkStatus.DEFERRED_QUEUE_FULL
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(dropped) == 2
        assert all(row.terminal_at is not None for row in dropped)
        notices = (
            await session.execute(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.event_type == "auto_campaign.queue_full")
            )
        ).scalar_one()
        assert notices == 1


async def test_edit_cancels_pending_work_and_blocks_stale_start(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30012)
        worker = await make_user(uow.session, 30013)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="edit-1", budget=100, gross=100
        )
        campaign_id, worker_id = campaign.id, worker.id
        await ingest_channel_post(uow.session, event=post_event(5), max_queue_rows=100)
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
        assert task.status is TaskStatus.ACTIVE
        assert task.target_url == f"https://t.me/{SOURCE_USERNAME}/5"
        assert task.source_chat_id == SOURCE_CHAT_ID
        assert task.source_message_id == 5
    async with UnitOfWork(session_factory) as uow:
        await ingest_edited_channel_post(uow.session, event=post_event(5, update_id=31))
    async with session_factory() as session:
        post = (
            await session.execute(
                select(AutoSourcePost).where(AutoSourcePost.source_message_id == 5)
            )
        ).scalar_one()
        assert post.revision == 2
        task = await session.get(Task, task_id)
        assert task is not None
        # No live attempt existed, so the task is closed immediately.
        assert task.status is TaskStatus.CANCELLED
    with pytest.raises(TaskNotAvailableError):
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
                worker_id, task_id, ttl_minutes=30
            )


async def test_edit_with_live_attempt_keeps_attempt_settleable(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30014)
        worker = await make_user(uow.session, 30015)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="edit-live", budget=100, gross=100
        )
        campaign_id, worker_id = campaign.id, worker.id
        await ingest_channel_post(uow.session, event=post_event(7), max_queue_rows=100)
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        task_id = (
            await uow.session.execute(select(Task.id).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        await ingest_edited_channel_post(uow.session, event=post_event(7, update_id=41))
    async with UnitOfWork(session_factory) as uow:
        # The already-started attempt is not penalized for the later edit.
        outcome = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_id, user_id=worker_id, verifier_result={"method": "timed_confirmation"}
        )
        assert outcome.status == AttemptStatus.SETTLED.value


async def test_membership_loss_disables_source_and_pauses_campaign_without_auto_resume(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30016)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(uow.session, owner.id, source.id, key="member-1")
        source_id, campaign_id = source.id, campaign.id
        await ingest_channel_post(uow.session, event=post_event(9), max_queue_rows=100)
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
    async with UnitOfWork(session_factory) as uow:
        await ingest_membership(
            uow.session,
            event=MembershipEvent(
                chat_id=SOURCE_CHAT_ID,
                chat_type="channel",
                chat_title="Auto channel",
                member_status="left",
                update_id=60,
                occurred_at=datetime.now(UTC),
            ),
        )
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None
        assert source.ingestion_enabled is False
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.TARGET_UNAVAILABLE
        work = (await session.execute(select(AutoCampaignWork))).scalar_one()
        assert work.status is AutoWorkStatus.CANCELLED
        assert work.failure_code == "source_unavailable"
    async with UnitOfWork(session_factory) as uow:
        await AutoSourceService(uow.session).observe_membership(
            chat_id=SOURCE_CHAT_ID,
            chat_type="channel",
            member_status="member",
            update_id=61,
        )
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        campaign = await session.get(Campaign, campaign_id)
        assert source is not None and source.ingestion_enabled is False
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED


async def test_one_active_auto_campaign_per_source_is_enforced(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30017, amount=2000)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="one-a")
        owner_id, source_id = owner.id, source.id
    with pytest.raises(AutoCampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await create_auto_campaign(uow.session, owner_id, source_id, key="one-b")
    assert exc.value.code.startswith("active_auto_exists")

    async with session_factory() as session:
        with pytest.raises(IntegrityError):
            session.add(
                AutoCampaign(
                    campaign_id=999_999,
                    source_connection_id=None,
                    source_chat_id=SOURCE_CHAT_ID,
                    is_active=True,
                    queue_epoch=0,
                    capacity_dropped_total=0,
                )
            )
            await session.commit()


# ------------------------------------------------------------------- worker


async def test_worker_respects_epoch_capacity_and_deferral(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30020)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="worker-1", budget=100, gross=100
        )
        campaign_id = campaign.id
        await ingest_channel_post(uow.session, event=post_event(11), max_queue_rows=100)
    # A pause/resume boundary invalidates the old work row.
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).pause(owner.id, campaign_id)
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).resume(owner.id, campaign_id)
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        work = (await session.execute(select(AutoCampaignWork))).scalar_one()
        assert work.status is AutoWorkStatus.CANCELLED
        assert work.failure_code == "stale_epoch"
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0


async def test_worker_capacity_reached_skips_without_task(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30021)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="worker-cap", budget=100, gross=100
        )
        campaign_id = campaign.id
        await ingest_channel_post(uow.session, event=post_event(13), max_queue_rows=100)
        # Simulate the campaign already having reached its completion bound.
        uow.session.add(
            Task(
                campaign_id=campaign_id,
                source_kind=TaskSourceKind.AUTO,
                task_type=TaskType.VIEW_POST,
                verifier_mode=VerifierMode.TIMED_CONFIRMATION,
                instructions="earlier post",
                content_locale="ru",
                max_completions=1,
                completed_count=1,
                status=TaskStatus.COMPLETED,
            )
        )
        await uow.session.flush()
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        work = (await session.execute(select(AutoCampaignWork))).scalar_one()
        assert work.status is AutoWorkStatus.SKIPPED
        assert work.failure_code == "capacity_reached"


async def test_deferral_expiry_and_retry_backoff(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30022)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="retry-1")
        await ingest_channel_post(uow.session, event=post_event(15), max_queue_rows=100)
        work = (await uow.session.execute(select(AutoCampaignWork))).scalar_one()
        work.deferral_origin_at = datetime.now(UTC) - timedelta(hours=25)
        work_id = work.id
    expired = await expire_deferred_work(session_factory, max_deferral_hours=24)
    assert expired == 1
    async with session_factory() as session:
        work = await session.get(AutoCampaignWork, work_id)
        assert work is not None
        assert work.status is AutoWorkStatus.EXPIRED


# ------------------------------------------------------------------ finance


async def test_completion_remainder_refunded_once(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30030, amount=500)
        worker = await make_user(uow.session, 30031)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="remainder", budget=105, gross=50
        )
        campaign_id, worker_id = campaign.id, worker.id
        assert campaign.max_completions == 2
        await ingest_channel_post(uow.session, event=post_event(21), max_queue_rows=100)
        await ingest_channel_post(uow.session, event=post_event(22), max_queue_rows=100)
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with session_factory() as session:
        task_ids = list(
            (
                await session.execute(
                    select(Task.id).where(Task.campaign_id == campaign_id).order_by(Task.id)
                )
            ).scalars()
        )
    assert len(task_ids) == 2
    for index, task_id in enumerate(task_ids):
        async with UnitOfWork(session_factory) as uow:
            start = await EarnService(
                uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
            ).create_attempt(worker_id, task_id, ttl_minutes=30)
            attempt_id = start.attempt_id
        async with UnitOfWork(session_factory) as uow:
            await SettlementService(
                uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
            ).settle_attempt(
                attempt_id,
                user_id=worker_id,
                verifier_result={"method": "timed_confirmation"},
            )
        _ = index
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.COMPLETED
        escrow = (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id == campaign_id,
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                )
            )
        ).scalar_one()
        assert escrow == 0
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500 - 105 + 5
        refunds = (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one()
        assert refunds == 1
    # Repeated finalization must not refund twice.
    async with UnitOfWork(session_factory) as uow:
        await SettlementService(uow.session).release_attempt(
            attempt_id, status=AttemptStatus.FAILED, failure_code="late", user_id=worker_id
        )
    async with session_factory() as session:
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500 - 105 + 5


async def test_cancel_refunds_unreserved_and_keeps_active_attempt(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30032, amount=500)
        worker = await make_user(uow.session, 30033)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="cancel-auto", budget=200, gross=100
        )
        campaign_id, worker_id, owner_id = campaign.id, worker.id, owner.id
        await ingest_channel_post(uow.session, event=post_event(31), max_queue_rows=100)
        await ingest_channel_post(uow.session, event=post_event(32), max_queue_rows=100)
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        task_id = (
            await uow.session.execute(
                select(Task.id).where(Task.campaign_id == campaign_id).order_by(Task.id).limit(1)
            )
        ).scalar_one()
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).cancel(owner_id, campaign_id)
        assert result.pending is True
        assert result.refunded == 100
        campaign = await uow.session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.DRAINING
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
    async with UnitOfWork(session_factory) as uow:
        await SettlementService(uow.session).release_attempt(
            attempt_id, status=AttemptStatus.FAILED, failure_code="cancelled", user_id=worker_id
        )
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.CANCELLED
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500


# ------------------------------------------------------------------ polling


async def test_inbox_claim_is_at_least_once_idempotent(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        first = await claim_inbox(uow.session, bot_id=1, update_id=42, update_type="channel_post")
        second = await claim_inbox(uow.session, bot_id=1, update_id=42, update_type="channel_post")
        same_id_other_bot = await claim_inbox(
            uow.session, bot_id=2, update_id=42, update_type="channel_post"
        )
        assert first is True
        assert second is False
        assert same_id_other_bot is True
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(TelegramUpdateInbox))
        ).scalar_one() == 2


async def test_concurrent_inbox_claim_accepts_exactly_one(clean_db, session_factory) -> None:
    async def claim():
        async with UnitOfWork(session_factory) as uow:
            return await claim_inbox(
                uow.session, bot_id=9, update_id=7, update_type="my_chat_member"
            )

    results = await asyncio.gather(claim(), claim(), claim())
    assert sum(1 for value in results if value) == 1


async def test_concurrent_ingest_creates_one_work_row(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30040)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="race-ingest")
        owner_id = owner.id

    async def ingest(update_id: int):
        async with UnitOfWork(session_factory) as uow:
            return await ingest_channel_post(
                uow.session, event=post_event(100, update_id=update_id), max_queue_rows=100
            )

    await asyncio.gather(*[ingest(1000 + index) for index in range(4)])
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(AutoSourcePost))
        ).scalar_one() == 1
        assert (
            await session.execute(select(func.count()).select_from(AutoCampaignWork))
        ).scalar_one() == 1
        _ = owner_id


# ------------------------------------------------------- retry and cleanup


async def test_record_work_failure_backs_off_then_exhausts(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30050)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="retry-2")
        await ingest_channel_post(uow.session, event=post_event(51), max_queue_rows=100)
        work = (await uow.session.execute(select(AutoCampaignWork))).scalar_one()
        work.status = AutoWorkStatus.PROCESSING
        work.lease_owner = "worker-a"
        work.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        work_id = work.id
    await record_work_failure(
        session_factory,
        work_id=work_id,
        lease_owner="worker-a",
        clock=DatabaseClock(),
        max_deferral_hours=24,
    )
    async with session_factory() as session:
        work = await session.get(AutoCampaignWork, work_id)
        assert work is not None
        assert work.status is AutoWorkStatus.PENDING
        assert work.attempt_count == 1
        assert work.next_attempt_at > datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        work = await uow.session.get(AutoCampaignWork, work_id)
        work.attempt_count = 7
        work.status = AutoWorkStatus.PROCESSING
        work.lease_owner = "worker-a"
        work.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
    await record_work_failure(
        session_factory,
        work_id=work_id,
        lease_owner="worker-a",
        clock=DatabaseClock(),
        max_deferral_hours=24,
    )
    async with session_factory() as session:
        work = await session.get(AutoCampaignWork, work_id)
        assert work is not None
        assert work.status is AutoWorkStatus.FAILED
        assert work.failure_code == "retry_exhausted"
        assert work.terminal_at is not None


async def test_sweep_cancels_residual_work_after_pause(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30051)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(uow.session, owner.id, source.id, key="sweep-1")
        campaign_id = campaign.id
        await ingest_channel_post(uow.session, event=post_event(52), max_queue_rows=100)
        await CampaignService(uow.session).pause(owner.id, campaign_id)
    cancelled = await sweep_auto_work(session_factory)
    assert cancelled == 1
    async with session_factory() as session:
        work = (await session.execute(select(AutoCampaignWork))).scalar_one()
        assert work.status is AutoWorkStatus.CANCELLED
        assert work.failure_code == "campaign_inactive"


# ----------------------------------------------------------------- polling


async def test_polling_singleton_lock_is_exclusive(test_database_url: str) -> None:
    from pr_point.bot.polling import (
        PollingSingletonError,
        _lock_is_alive,
        acquire_polling_singleton,
    )

    engine_a, connection_a = await acquire_polling_singleton(test_database_url, "token-exclusive-a")
    try:
        assert await _lock_is_alive(connection_a)
        with pytest.raises(PollingSingletonError):
            await acquire_polling_singleton(test_database_url, "token-exclusive-a")
        # A different bot token has an independent lock.
        engine_b, connection_b = await acquire_polling_singleton(
            test_database_url, "token-exclusive-b"
        )
        await connection_b.close()
        await engine_b.dispose()
    finally:
        await connection_a.close()
        await engine_a.dispose()
    engine_c, connection_c = await acquire_polling_singleton(test_database_url, "token-exclusive-a")
    await connection_c.close()
    await engine_c.dispose()


async def test_polling_critical_update_is_durable_and_failure_rolls_back_inbox(
    clean_db, session_factory, monkeypatch
) -> None:
    from types import SimpleNamespace

    from pr_point.bot import polling

    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30060)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="poll-1")

    def fake_update(update_id: int, message_id: int):
        post = SimpleNamespace(
            chat=SimpleNamespace(id=SOURCE_CHAT_ID, username=SOURCE_USERNAME, title="Auto channel"),
            message_id=message_id,
            date=datetime.now(UTC),
        )
        return SimpleNamespace(update_id=update_id, channel_post=post)

    settings = SimpleNamespace(auto_queue_max_rows=100)
    assert await polling._process_critical_update(
        session_factory=session_factory,
        bot_id=1,
        update=fake_update(900, 1),
        update_type="channel_post",
        settings=settings,
    )
    # At-least-once redelivery must be a no-op.
    assert await polling._process_critical_update(
        session_factory=session_factory,
        bot_id=1,
        update=fake_update(900, 1),
        update_type="channel_post",
        settings=settings,
    )
    async with session_factory() as session:
        inbox = await session.get(TelegramUpdateInbox, (1, 900))
        assert inbox is not None
        assert inbox.status == "processed"
        assert (
            await session.execute(select(func.count()).select_from(AutoCampaignWork))
        ).scalar_one() == 1

    async def boom(*args, **kwargs):
        raise RuntimeError("simulated database failure")

    monkeypatch.setattr(polling, "ingest_channel_post", boom)
    assert not await polling._process_critical_update(
        session_factory=session_factory,
        bot_id=1,
        update=fake_update(901, 2),
        update_type="channel_post",
        settings=settings,
    )
    async with session_factory() as session:
        assert await session.get(TelegramUpdateInbox, (1, 901)) is None
        assert (
            await session.execute(select(func.count()).select_from(AutoCampaignWork))
        ).scalar_one() == 1


async def test_polling_rejected_chat_shared_is_consumed_without_blocking_offset(
    clean_db, session_factory
) -> None:
    from types import SimpleNamespace

    from pr_point.bot import polling

    shared = SimpleNamespace(request_id=123, chat_id=-100555, username="chan", title="Chan")
    update = SimpleNamespace(
        update_id=990,
        message=SimpleNamespace(chat_shared=shared, from_user=SimpleNamespace(id=555)),
    )
    settings = SimpleNamespace(auto_queue_max_rows=100)
    assert await polling._process_critical_update(
        session_factory=session_factory,
        bot_id=1,
        update=update,
        update_type="chat_shared",
        settings=settings,
    )
    async with session_factory() as session:
        inbox = await session.get(TelegramUpdateInbox, (1, 990))
        assert inbox is not None
        assert inbox.status == "processed"
