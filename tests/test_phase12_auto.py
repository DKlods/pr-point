"""Phase 12: auto sources, ingestion, queue, worker, and finance invariants."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from db_helpers import FixedClock, fund_from_clearing, make_user, make_user_account
from pr_point.application.auto_campaigns import (
    AutoCampaignDraft,
    AutoCampaignError,
    AutoCampaignService,
)
from pr_point.application.auto_sources import (
    AutoSourceError,
    AutoSourceService,
    lock_source_for_update,
    mark_source_username_stale,
    source_username_is_safe,
)
from pr_point.application.auto_worker import (
    expire_deferred_work,
    process_due_auto_work,
    record_work_failure,
    sweep_auto_work,
)
from pr_point.application.campaigns import CampaignError, CampaignService
from pr_point.application.clock import DatabaseClock
from pr_point.application.earn import (
    CampaignExhaustedError,
    EarnService,
    TaskNotAvailableError,
)
from pr_point.application.ingestion import (
    ChannelPostEvent,
    MembershipEvent,
    claim_inbox,
    ingest_channel_post,
    ingest_edited_channel_post,
    ingest_membership,
)
from pr_point.application.settlement import SettlementService
from pr_point.application.users import TelegramIdentity, UserService
from pr_point.domain.enums import (
    AttemptStatus,
    AutoPostStatus,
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
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.platform_tables import (
    NotificationOutbox,
    TelegramUpdateInbox,
)
from pr_point.infrastructure.db.models.task_execution import TaskAttempt
from pr_point.infrastructure.db.models.trust import AdminAuditLog, SupportTicket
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
        verified_username=username,
        username_verified_at=datetime.now(UTC),
        username_stale=False,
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


# ----------------------------------------------- phase 12 corrective tests


async def _campaign_escrow_balance(session, campaign_id: int) -> int:
    return int(
        (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id == campaign_id,
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one()
    )


async def test_reservation_pressure_keeps_campaign_active_and_reopens_after_release(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30070, amount=500)
        worker = await make_user(uow.session, 30071)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="pressure-reopen",
            budget=105,
            gross=50,
        )
        campaign_id, worker_id = campaign.id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(71, update_id=701), max_queue_rows=100
        )
        await ingest_channel_post(
            uow.session, event=post_event(72, update_id=702), max_queue_rows=100
        )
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
        epoch_before = (
            await session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
    assert len(task_ids) == 2
    attempt_ids: list[int] = []
    for index, task_id in enumerate(task_ids):
        async with UnitOfWork(session_factory) as uow:
            start = await EarnService(
                uow.session,
                view_confirm_secret="secret",
                clock=FixedClock(t0 + timedelta(seconds=index)),
            ).create_attempt(worker_id, task_id, ttl_minutes=30)
            attempt_ids.append(start.attempt_id)
    async with session_factory() as session:
        # C=0, A=2, R=5 with B0=105 and G=50.
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_before

    # Settling one of two reservations is temporary pressure, not exhaustion.
    async with UnitOfWork(session_factory) as uow:
        outcome = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_ids[0],
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert outcome.status == AttemptStatus.SETTLED.value
        assert outcome.duplicate is False
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_before
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0

    # A post arriving under reservation pressure is deferred, not exhausted.
    async with UnitOfWork(session_factory) as uow:
        post = await ingest_channel_post(
            uow.session, event=post_event(73, update_id=703), max_queue_rows=100
        )
        assert post is not None
        post_id = post.id
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        work = (
            await session.execute(
                select(AutoCampaignWork).where(AutoCampaignWork.source_post_id == post_id)
            )
        ).scalar_one()
        assert work.status is AutoWorkStatus.PENDING
        assert work.failure_code == "reservation_pressure"
        assert work.attempt_count == 1
        assert work.lease_owner is None
        assert work.next_attempt_at > datetime.now(UTC)
        deferred_due_at = work.next_attempt_at
        assert (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.campaign_id == campaign_id)
            )
        ).scalar_one() == 2
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True and auto.queue_epoch == epoch_before

    # Releasing the remaining reservation returns its Points to escrow and
    # reopens capacity without a premature refund or completion.
    async with UnitOfWork(session_factory) as uow:
        released = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=12))
        ).release_attempt(
            attempt_ids[1],
            status=AttemptStatus.FAILED,
            failure_code="performer_released",
            user_id=worker_id,
        )
        assert released.released is True
        assert released.destination == "campaign_escrow"
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        assert auto.is_active is True and auto.queue_epoch == epoch_before
        assert await _campaign_escrow_balance(session, campaign_id) == 55
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0

    await process_due_auto_work(
        session_factory, clock=FixedClock(deferred_due_at + timedelta(seconds=1))
    )
    async with session_factory() as session:
        work = (
            await session.execute(
                select(AutoCampaignWork).where(AutoCampaignWork.source_post_id == post_id)
            )
        ).scalar_one()
        assert work.status is AutoWorkStatus.TASK_CREATED
        assert work.failure_code is None
        task_ids = list(
            (
                await session.execute(
                    select(Task.id).where(Task.campaign_id == campaign_id).order_by(Task.id)
                )
            ).scalars()
        )
        assert len(task_ids) == 3
        new_task = await session.get(Task, task_ids[2])
        assert new_task is not None
        assert new_task.status is TaskStatus.ACTIVE
        assert new_task.target_url == f"https://t.me/{SOURCE_USERNAME}/73"
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True and auto.queue_epoch == epoch_before

    # The reopened slot can be completed, reaching C=2=M and refunding the
    # 5-Point remainder exactly once.
    new_task_id = task_ids[2]
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session,
            view_confirm_secret="secret",
            clock=FixedClock(t0 + timedelta(seconds=60)),
        ).create_attempt(worker_id, new_task_id, ttl_minutes=30)
        third_attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        outcome = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=71))
        ).settle_attempt(
            third_attempt_id,
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert outcome.status == AttemptStatus.SETTLED.value
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.COMPLETED
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert await _campaign_escrow_balance(session, campaign_id) == 0
        refunds = (await session.execute(select(CampaignRefundOperation))).scalars().all()
        assert len(refunds) == 1
        assert refunds[0].amount == 5
        assert refunds[0].reason_code == "completion_remainder"
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500 - 105 + 5


async def test_reservation_pressure_both_settle_completes_at_capacity_once(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30072, amount=500)
        worker = await make_user(uow.session, 30073)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="pressure-both",
            budget=105,
            gross=50,
        )
        campaign_id, worker_id = campaign.id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(81, update_id=801), max_queue_rows=100
        )
        await ingest_channel_post(
            uow.session, event=post_event(82, update_id=802), max_queue_rows=100
        )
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
        epoch_before = (
            await session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
    assert len(task_ids) == 2
    attempt_ids: list[int] = []
    for index, task_id in enumerate(task_ids):
        async with UnitOfWork(session_factory) as uow:
            start = await EarnService(
                uow.session,
                view_confirm_secret="secret",
                clock=FixedClock(t0 + timedelta(seconds=index)),
            ).create_attempt(worker_id, task_id, ttl_minutes=30)
            attempt_ids.append(start.attempt_id)

    async with UnitOfWork(session_factory) as uow:
        first = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_ids[0],
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert first.status == AttemptStatus.SETTLED.value
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        assert auto.is_active is True and auto.queue_epoch == epoch_before
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0

    async with UnitOfWork(session_factory) as uow:
        second = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=12))
        ).settle_attempt(
            attempt_ids[1],
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert second.status == AttemptStatus.SETTLED.value
        assert second.duplicate is False
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.COMPLETED
        assert campaign.closed_at is not None
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert await _campaign_escrow_balance(session, campaign_id) == 0
        refunds = (await session.execute(select(CampaignRefundOperation))).scalars().all()
        assert len(refunds) == 1
        assert refunds[0].amount == 5
        assert refunds[0].reason_code == "completion_remainder"
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500 - 105 + 5
        assert (
            await session.execute(
                select(func.count())
                .select_from(TaskAttempt)
                .where(
                    TaskAttempt.status.in_(
                        [
                            AttemptStatus.STARTED,
                            AttemptStatus.WAITING,
                            AttemptStatus.SUBMITTED,
                            AttemptStatus.PENDING_RETENTION,
                        ]
                    )
                )
            )
        ).scalar_one() == 0

    # Duplicate settlement and an explicit repeated finalization attempt must
    # not refund or increment again.
    async with UnitOfWork(session_factory) as uow:
        duplicate = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=13))
        ).settle_attempt(
            attempt_ids[1],
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert duplicate.duplicate is True
        released = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=14))
        ).release_attempt(
            attempt_ids[1],
            status=AttemptStatus.FAILED,
            failure_code="late_release",
            user_id=worker_id,
        )
        assert released.released is False
        campaign = await uow.session.get(Campaign, campaign_id)
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        finalized = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=15))
        )._maybe_finalize_capacity_drain(campaign, auto, t0 + timedelta(seconds=15))
        assert finalized is False
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 1
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == 500 - 105 + 5
        assert (
            await session.execute(
                select(func.count())
                .select_from(WalletAccount)
                .where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id == campaign_id,
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                    WalletAccount.balance < 0,
                )
            )
        ).scalar_one() == 0


async def test_channel_post_without_username_marks_source_stale(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30080)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="missing-username"
        )
        source_id, campaign_id, owner_id = source.id, campaign.id, owner.id
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        post = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=81,
                chat_username=None,
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=810,
            ),
            max_queue_rows=100,
        )
        assert post is not None
        assert post.status is AutoPostStatus.SKIPPED
        assert post.source_url is None
        assert post.source_username is None
        assert post.source_chat_id == SOURCE_CHAT_ID
        assert post.source_message_id == 81
    # Redelivery with a different update id and with the old stored username
    # still must not fall back to the stored snapshot.
    async with UnitOfWork(session_factory) as uow:
        again = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=81,
                chat_username=SOURCE_USERNAME,
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=811,
            ),
            max_queue_rows=100,
        )
        assert again is not None
        assert again.id == post.id
        second = await ingest_channel_post(
            uow.session,
            event=post_event(82, update_id=812),
            max_queue_rows=100,
        )
        assert second is not None and second.status is AutoPostStatus.SKIPPED
        assert second.source_url is None
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None
        assert source.username_stale is True
        assert source.ingestion_enabled is False
        assert source.status is AutoSourceStatus.ACTIVE
        assert source.username == SOURCE_USERNAME
        assert source.verified_username == SOURCE_USERNAME
        assert source_username_is_safe(source) is False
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
        assert campaign.pause_detail == "username_stale"
        assert (
            await session.execute(select(func.count()).select_from(AutoCampaignWork))
        ).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0
        assert (
            await session.execute(select(func.count()).select_from(AutoSourcePost))
        ).scalar_one() == 2
        notices = (
            (
                await session.execute(
                    select(NotificationOutbox).where(
                        NotificationOutbox.event_type == "auto_source.username_changed"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(notices) == 1
        assert notices[0].recipient_user_id == owner_id
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).resume(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_resumable"


async def test_username_stale_notifications_use_update_identity_within_same_second(
    clean_db, session_factory
) -> None:
    fixed_moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30092, amount=500)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="stale-notify-key",
            budget=200,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        source_id, campaign_id = source.id, campaign.id

    async with UnitOfWork(session_factory) as uow:
        connection = await lock_source_for_update(uow.session, SOURCE_CHAT_ID)
        assert connection is not None
        assert (
            await mark_source_username_stale(
                uow.session,
                connection,
                observed_username="first_rename",
                update_id=9101,
                moment=fixed_moment,
            )
            is True
        )
        # Repeated observations during the same stale period are no-ops.
        assert (
            await mark_source_username_stale(
                uow.session,
                connection,
                observed_username="second_rename",
                update_id=9102,
                moment=fixed_moment,
            )
            is False
        )

    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        reverified = await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="verified_after_first",
            title="Auto channel",
            update_id=9110,
        )
        assert reverified.id == source_id
        assert reverified.username_stale is False
        assert source_username_is_safe(reverified) is True

    # A second legitimate stale transition at the exact same fixed second but
    # carrying a different Telegram update must produce its own notification.
    async with UnitOfWork(session_factory) as uow:
        connection = await lock_source_for_update(uow.session, SOURCE_CHAT_ID)
        assert connection is not None
        assert (
            await mark_source_username_stale(
                uow.session,
                connection,
                observed_username="third_rename",
                update_id=9103,
                moment=fixed_moment,
            )
            is True
        )

    async with session_factory() as session:
        notices = list(
            (
                await session.execute(
                    select(NotificationOutbox)
                    .where(NotificationOutbox.event_type == "auto_source.username_changed")
                    .order_by(NotificationOutbox.id)
                )
            ).scalars()
        )
        assert len(notices) == 2
        assert [notice.idempotency_key for notice in notices] == [
            f"auto_source_username_stale:{source_id}:9101",
            f"auto_source_username_stale:{source_id}:9103",
        ]
        assert all(notice.recipient_user_id == owner_id for notice in notices)
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None and source.username_stale is True
        assert source.ingestion_enabled is False
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED


async def test_redelivered_username_update_and_stale_observations_do_not_duplicate_notice(
    clean_db, session_factory
) -> None:
    fixed_moment = datetime(2026, 1, 2, 3, 4, 6, tzinfo=UTC)
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30094, amount=500)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="stale-notify-redelivery",
            budget=200,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        source_id, campaign_id = source.id, campaign.id

    original_event = ChannelPostEvent(
        chat_id=SOURCE_CHAT_ID,
        message_id=121,
        chat_username="renamed_once",
        chat_title="Auto channel",
        occurred_at=fixed_moment,
        update_id=9201,
    )
    async with UnitOfWork(session_factory) as uow:
        first = await ingest_channel_post(uow.session, event=original_event, max_queue_rows=100)
        assert first is not None and first.status is AutoPostStatus.SKIPPED
        first_post_id = first.id

    async with UnitOfWork(session_factory) as uow:
        redelivered = await ingest_channel_post(
            uow.session, event=original_event, max_queue_rows=100
        )
        assert redelivered is not None and redelivered.id == first_post_id
        repeated = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=122,
                chat_username="renamed_later",
                chat_title="Auto channel",
                occurred_at=fixed_moment,
                update_id=9202,
            ),
            max_queue_rows=100,
        )
        assert repeated is not None and repeated.status is AutoPostStatus.SKIPPED

    async with session_factory() as session:
        notices = list(
            (
                await session.execute(
                    select(NotificationOutbox).where(
                        NotificationOutbox.event_type == "auto_source.username_changed"
                    )
                )
            ).scalars()
        )
        assert len(notices) == 1
        assert notices[0].idempotency_key == f"auto_source_username_stale:{source_id}:9201"
        assert notices[0].recipient_user_id == owner_id

    # Explicit re-verification clears staleness. A redelivery of the exact same
    # Telegram update can then re-enter stale state, but its notification key is
    # unchanged, so it must not enqueue a second owner notice.
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        reverified = await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="verified_current",
            title="Auto channel",
            update_id=9210,
        )
        assert reverified.username_stale is False
    async with UnitOfWork(session_factory) as uow:
        stale_again = await ingest_channel_post(
            uow.session, event=original_event, max_queue_rows=100
        )
        assert stale_again is not None and stale_again.status is AutoPostStatus.SKIPPED

    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None and source.username_stale is True
        assert (
            await session.execute(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.event_type == "auto_source.username_changed")
            )
        ).scalar_one() == 1
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED


async def test_username_change_keeps_inflight_attempt_and_requires_reverification(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30090, amount=500)
        worker = await make_user(uow.session, 30091)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="reverify-1",
            budget=200,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        source_id, campaign_id, worker_id = source.id, campaign.id, worker.id
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        await ingest_channel_post(
            uow.session, event=post_event(91, update_id=910), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with session_factory() as session:
        task_id = (
            await session.execute(select(Task.id).where(Task.campaign_id == campaign_id))
        ).scalar_one()
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        await ingest_channel_post(
            uow.session, event=post_event(92, update_id=911), max_queue_rows=100
        )

    # An edited post carrying a changed username marks the source stale,
    # cancels queued work, pauses tasks, and leaves the live attempt untouched.
    async with UnitOfWork(session_factory) as uow:
        edited = await ingest_edited_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=91,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=920,
            ),
        )
        assert edited is not None and edited.revision == 2
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None
        assert source.username_stale is True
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
        assert campaign.pause_detail == "username_stale"
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.status is TaskStatus.PAUSED
        assert task.pause_reason is PauseReason.TARGET_UNAVAILABLE
        assert task.pause_detail == "username_stale"
        attempt = await session.get(TaskAttempt, attempt_id)
        assert attempt is not None and attempt.status is AttemptStatus.STARTED
        pending_post = (
            await session.execute(
                select(AutoSourcePost).where(AutoSourcePost.source_message_id == 92)
            )
        ).scalar_one()
        pending_work = (
            await session.execute(
                select(AutoCampaignWork).where(AutoCampaignWork.source_post_id == pending_post.id)
            )
        ).scalar_one()
        assert pending_work.status is AutoWorkStatus.CANCELLED
        assert pending_work.failure_code == "username_stale"
        assert (
            await session.execute(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.event_type == "auto_source.username_changed")
            )
        ).scalar_one() == 1
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).resume(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_resumable"

    # New posts observed while stale remain skipped tombstones.
    async with UnitOfWork(session_factory) as uow:
        while_stale = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=93,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=930,
            ),
            max_queue_rows=100,
        )
        assert while_stale is not None and while_stale.status is AutoPostStatus.SKIPPED
        assert while_stale.source_url is None
    # The already-started attempt can still settle under the paused/stale source.
    async with UnitOfWork(session_factory) as uow:
        settled = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_id,
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert settled.status == AttemptStatus.SETTLED.value

    # Explicit owner re-verification of the same canonical chat id restores
    # the source snapshot; the campaign stays paused until an explicit resume.
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        reverified = await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="renamed_channel",
            title="Auto channel",
            update_id=940,
        )
        assert reverified.id == source_id
        assert reverified.username == "renamed_channel"
        assert reverified.verified_username == "renamed_channel"
        assert reverified.username_stale is False
        assert reverified.ingestion_enabled is True
        assert reverified.status is AutoSourceStatus.ACTIVE
        assert source_username_is_safe(reverified) is True
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert (
            await session.execute(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.event_type == "auto_source.reverified")
            )
        ).scalar_one() == 1
        # The while-stale tombstone cannot be turned into work by redelivery
        # after re-verification.
    async with UnitOfWork(session_factory) as uow:
        redelivered = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=93,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=941,
            ),
            max_queue_rows=100,
        )
        assert redelivered is not None
        assert redelivered.status is AutoPostStatus.SKIPPED
        assert (
            await uow.session.execute(
                select(func.count())
                .select_from(AutoCampaignWork)
                .join(AutoSourcePost, AutoSourcePost.id == AutoCampaignWork.source_post_id)
                .where(AutoSourcePost.source_message_id == 93)
            )
        ).scalar_one() == 0

    async with UnitOfWork(session_factory) as uow:
        resumed = await CampaignService(uow.session).resume(owner_id, campaign_id)
        assert resumed.changed is True
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_before + 2
    # Reusing the old username after re-verification is treated as a changed
    # identity: it becomes a tombstone and marks the source stale again.
    async with UnitOfWork(session_factory) as uow:
        old_name_post = await ingest_channel_post(
            uow.session, event=post_event(94, update_id=942), max_queue_rows=100
        )
        assert old_name_post is not None
        assert old_name_post.status is AutoPostStatus.SKIPPED
        assert old_name_post.source_url is None
        old_name_post_id = old_name_post.id
    async with session_factory() as session:
        work_94 = (
            await session.execute(
                select(AutoCampaignWork).where(AutoCampaignWork.source_post_id == old_name_post_id)
            )
        ).scalar_one_or_none()
        assert work_94 is None
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None and source.username_stale is True
        assert source.ingestion_enabled is False
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_detail == "username_stale"
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 3
        assert (
            await session.execute(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.event_type == "auto_source.username_changed")
            )
        ).scalar_one() == 2

    # Second explicit re-verification and resume; then a new post carrying the
    # verified new username creates a task with the new URL.
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="renamed_channel",
            title="Auto channel",
            update_id=944,
        )
    async with UnitOfWork(session_factory) as uow:
        resumed_again = await CampaignService(uow.session).resume(owner_id, campaign_id)
        assert resumed_again.changed is True
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_before + 4
    async with UnitOfWork(session_factory) as uow:
        new_post = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=95,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=945,
            ),
            max_queue_rows=100,
        )
        assert new_post is not None and new_post.status is AutoPostStatus.DISCOVERED
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        new_task = (
            await session.execute(
                select(Task).where(
                    Task.campaign_id == campaign_id,
                    Task.target_message_id == 95,
                )
            )
        ).scalar_one()
        assert new_task.status is TaskStatus.ACTIVE
        assert new_task.target_url == "https://t.me/renamed_channel/95"
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None and source.username_stale is False
        assert source.verified_username == "renamed_channel"


async def test_username_change_then_valid_new_post_after_reverify_creates_new_url(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30100, amount=500)
        worker = await make_user(uow.session, 30101)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="reverify-new-url",
            budget=200,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        campaign_id = campaign.id
        await ingest_channel_post(
            uow.session, event=post_event(96, update_id=950), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with session_factory() as session:
        task_id = (
            await session.execute(select(Task.id).where(Task.campaign_id == campaign_id))
        ).scalar_one()
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker.id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=97,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=951,
            ),
            max_queue_rows=100,
        )
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="renamed_channel",
            title="Auto channel",
            update_id=952,
        )
    # Settle the already-started old-URL attempt under the new verified name.
    async with UnitOfWork(session_factory) as uow:
        settled = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_id,
            user_id=worker.id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert settled.status == AttemptStatus.SETTLED.value
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).resume(owner_id, campaign_id)
    async with UnitOfWork(session_factory) as uow:
        post = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=98,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=953,
            ),
            max_queue_rows=100,
        )
        assert post is not None
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        new_task = (
            await session.execute(select(Task).where(Task.target_message_id == 98))
        ).scalar_one()
        assert new_task.status is TaskStatus.ACTIVE
        assert new_task.target_url == "https://t.me/renamed_channel/98"
        source = await session.get(AutoSourceConnection, source.id)
        assert source is not None and source.username_stale is False


async def test_old_url_task_is_hidden_and_rejected_after_reverification(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30110, amount=500)
        worker = await make_user(uow.session, 30111)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="old-url-unsafe",
            budget=100,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        source_id, campaign_id, worker_id = source.id, campaign.id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(101, update_id=1001), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        old_task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        old_task_id = old_task.id
        old_work_id = (
            await session.execute(
                select(AutoCampaignWork.id).where(AutoCampaignWork.task_id == old_task_id)
            )
        ).scalar_one()
        assert old_task.target_url == f"https://t.me/{SOURCE_USERNAME}/101"

    # Observed rename marks the source stale and pauses the old task.
    async with UnitOfWork(session_factory) as uow:
        post = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=102,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=1002,
            ),
            max_queue_rows=100,
        )
        assert post is not None and post.status is AutoPostStatus.SKIPPED

    # Explicit re-verification and resume restore the campaign, but never the
    # old task URL snapshot.
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="renamed_channel",
            title="Auto channel",
            update_id=1003,
        )
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).resume(owner_id, campaign_id)
    async with UnitOfWork(session_factory) as uow:
        task = await uow.session.get(Task, old_task_id)
        assert task is not None
        assert task.status is TaskStatus.PAUSED
        assert task.target_url == f"https://t.me/{SOURCE_USERNAME}/101"
        # Force the old task back to ACTIVE and align its work epoch so the
        # identity safety gates themselves are exercised.
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        task.status = TaskStatus.ACTIVE
        task.pause_reason = None
        task.pause_detail = None
        work = await uow.session.get(AutoCampaignWork, old_work_id)
        assert work is not None
        work.queue_epoch = auto.queue_epoch
    async with session_factory() as session:
        service = EarnService(session, view_confirm_secret="secret")
        page = await service.list_page(worker_id, "view_post")
        assert page.total == 0
        assert page.items == ()
        card = await service.get_card(worker_id, old_task_id)
        assert card.task_id == old_task_id
        assert card.target_url is None
        assert card.can_start is False
        assert card.task_status == TaskStatus.ACTIVE.value
    with pytest.raises(TaskNotAvailableError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
                worker_id, old_task_id, ttl_minutes=30
            )
    assert "source username is not verified" in str(exc.value)
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None and source.username_stale is False
        assert source.verified_username == "renamed_channel"


async def test_owner_paused_auto_campaign_cannot_resume_while_source_stale(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30115, amount=500)
        worker = await make_user(uow.session, 30116)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="owner-paused-stale",
            budget=200,
            gross=100,
        )
        owner_id, owner_tg = owner.id, owner.telegram_id
        source_id, campaign_id, worker_id = source.id, campaign.id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(111, update_id=1101), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        old_task_id = (
            await session.execute(select(Task.id).where(Task.campaign_id == campaign_id))
        ).scalar_one()

    # Owner pauses the auto campaign; the task and auto row are paused/disabled.
    async with UnitOfWork(session_factory) as uow:
        paused = await CampaignService(uow.session).pause(owner_id, campaign_id)
        assert paused.changed is True
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.OWNER_PAUSED
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
        epoch_after_pause = auto.queue_epoch
        task = await session.get(Task, old_task_id)
        assert task is not None
        assert task.status is TaskStatus.PAUSED
        assert task.pause_reason is PauseReason.OWNER_PAUSED

    # A rename while the campaign is owned-paused still marks the source stale.
    async with UnitOfWork(session_factory) as uow:
        stale_post = await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=112,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=1102,
            ),
            max_queue_rows=100,
        )
        assert stale_post is not None and stale_post.status is AutoPostStatus.SKIPPED
    async with session_factory() as session:
        source = await session.get(AutoSourceConnection, source_id)
        assert source is not None
        assert source.username_stale is True
        assert source.ingestion_enabled is False

    # Owner-paused resume must fail closed against the stale source even though
    # the campaign has existing tasks (tasks-present resume path).
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).resume(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_resumable"
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_after_pause

    # Explicit re-verification of the same canonical chat id restores readiness.
    async with UnitOfWork(session_factory) as uow:
        request = await AutoSourceService(uow.session).create_request(
            owner_id=owner_id, telegram_user_id=owner_tg, bot_id=777
        )
        request_id = request.request_id
    async with UnitOfWork(session_factory) as uow:
        reverified = await AutoSourceService(uow.session).consume_chat_shared(
            bot_id=777,
            telegram_user_id=owner_tg,
            request_id=request_id,
            chat_id=SOURCE_CHAT_ID,
            username="renamed_channel",
            title="Auto channel",
            update_id=1103,
        )
        assert reverified.id == source_id
        assert reverified.username_stale is False
        assert source_username_is_safe(reverified) is True
    async with UnitOfWork(session_factory) as uow:
        resumed = await CampaignService(uow.session).resume(owner_id, campaign_id)
        assert resumed.changed is True
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_after_pause + 1
        # The reactivated original task retains its old URL snapshot, but the
        # identity guards keep it hidden and unstartable.
        old_task = await session.get(Task, old_task_id)
        assert old_task is not None
        assert old_task.target_url == f"https://t.me/{SOURCE_USERNAME}/111"
        service = EarnService(session, view_confirm_secret="secret")
        card = await service.get_card(worker_id, old_task_id)
        assert card.target_url is None
        assert card.can_start is False
        page = await service.list_page(worker_id, "view_post")
        assert page.total == 0

    # New work after re-verification and resume uses the new verified username.
    async with UnitOfWork(session_factory) as uow:
        await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=SOURCE_CHAT_ID,
                message_id=113,
                chat_username="renamed_channel",
                chat_title="Auto channel",
                occurred_at=datetime.now(UTC),
                update_id=1104,
            ),
            max_queue_rows=100,
        )
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        new_task = (
            await session.execute(select(Task).where(Task.target_message_id == 113))
        ).scalar_one()
        assert new_task.status is TaskStatus.ACTIVE
        assert new_task.target_url == "https://t.me/renamed_channel/113"


async def test_concurrent_auto_settlements_for_same_performer_serialize_user(
    clean_db, session_factory
) -> None:
    chat_a = -1009876543220
    chat_b = -1009876543221
    async with UnitOfWork(session_factory) as uow:
        owner_a, _ = await funded_owner(uow.session, 30120, amount=500)
        owner_b, _ = await funded_owner(uow.session, 30121, amount=500)
        worker = await make_user(uow.session, 30122)
        source_a = await make_source(uow.session, owner_a.id, chat_id=chat_a, username="auto_alpha")
        source_b = await make_source(uow.session, owner_b.id, chat_id=chat_b, username="auto_beta")
        campaign_a = await create_auto_campaign(
            uow.session, owner_a.id, source_a.id, key="concurrent-auto-a", budget=100, gross=100
        )
        campaign_b = await create_auto_campaign(
            uow.session, owner_b.id, source_b.id, key="concurrent-auto-b", budget=100, gross=100
        )
        campaign_ids = [campaign_a.id, campaign_b.id]
        worker_id = worker.id
        await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=chat_a,
                message_id=141,
                chat_username="auto_alpha",
                chat_title="Alpha",
                occurred_at=datetime.now(UTC),
                update_id=1401,
            ),
            max_queue_rows=100,
        )
        await ingest_channel_post(
            uow.session,
            event=ChannelPostEvent(
                chat_id=chat_b,
                message_id=142,
                chat_username="auto_beta",
                chat_title="Beta",
                occurred_at=datetime.now(UTC),
                update_id=1402,
            ),
            max_queue_rows=100,
        )
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(Task.id, Task.campaign_id)
                .where(Task.campaign_id.in_(campaign_ids))
                .order_by(Task.id)
            )
        ).all()
        assert len(rows) == 2
    attempts: dict[int, int] = {}
    for index, (task_id, campaign_id) in enumerate(rows):
        async with UnitOfWork(session_factory) as uow:
            start = await EarnService(
                uow.session,
                view_confirm_secret="secret",
                clock=FixedClock(t0 + timedelta(seconds=index)),
            ).create_attempt(worker_id, int(task_id), ttl_minutes=30)
            attempts[int(campaign_id)] = start.attempt_id
    ready = FixedClock(t0 + timedelta(seconds=11))

    async def settle(campaign_id: int):
        async with UnitOfWork(session_factory) as uow:
            return await SettlementService(uow.session, clock=ready).settle_attempt(
                attempts[campaign_id],
                user_id=worker_id,
                verifier_result={"method": "timed_confirmation"},
            )

    results = await asyncio.gather(
        settle(campaign_ids[0]),
        settle(campaign_ids[1]),
        return_exceptions=True,
    )
    failures = [result for result in results if isinstance(result, BaseException)]
    assert not failures, failures
    assert [result.status for result in results] == [
        AttemptStatus.SETTLED.value,
        AttemptStatus.SETTLED.value,
    ]
    async with session_factory() as session:
        stored = await session.get(User, worker_id)
        assert stored is not None
        assert stored.completed_tasks_count == 2
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 2
        for campaign_id in campaign_ids:
            campaign = await session.get(Campaign, campaign_id)
            auto = (
                await session.execute(
                    select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
                )
            ).scalar_one()
            assert campaign is not None and campaign.status is CampaignStatus.COMPLETED
            assert auto.is_active is False
            assert await _campaign_escrow_balance(session, campaign_id) == 0


async def test_settlement_races_user_registration_without_lost_increment(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30130, amount=500)
        worker = await make_user(uow.session, 30131)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="race-register", budget=100, gross=100
        )
        campaign_id = campaign.id
        worker_id, worker_telegram_id = worker.id, worker.telegram_id
        await ingest_channel_post(
            uow.session, event=post_event(151, update_id=1501), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    t0 = datetime.now(UTC)
    async with session_factory() as session:
        task_id = (
            await session.execute(select(Task.id).where(Task.campaign_id == campaign_id))
        ).scalar_one()
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    ready = FixedClock(t0 + timedelta(seconds=11))

    async def settle():
        async with UnitOfWork(session_factory) as uow:
            return await SettlementService(uow.session, clock=ready).settle_attempt(
                attempt_id,
                user_id=worker_id,
                verifier_result={"method": "timed_confirmation"},
            )

    async def register():
        async with UnitOfWork(session_factory) as uow:
            return await UserService(uow.session).register(
                TelegramIdentity(
                    telegram_id=worker_telegram_id,
                    username="worker_updated",
                    first_name="Updated",
                    last_name="Name",
                )
            )

    results = await asyncio.gather(settle(), register(), return_exceptions=True)
    failures = [result for result in results if isinstance(result, BaseException)]
    assert not failures, failures
    settlement, registered = results
    assert settlement.status == AttemptStatus.SETTLED.value
    async with session_factory() as session:
        stored = await session.get(User, worker_id)
        assert stored is not None
        assert stored.completed_tasks_count == 1
        assert stored.username == "worker_updated"
        assert stored.first_name == "Updated"
        assert (
            await session.execute(
                select(func.count())
                .select_from(TaskAttempt)
                .where(
                    TaskAttempt.user_id == worker_id,
                    TaskAttempt.status == AttemptStatus.SETTLED,
                )
            )
        ).scalar_one() == 1
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.COMPLETED
        _ = registered


async def test_polling_long_poll_stops_when_singleton_connection_is_lost(
    clean_db, db_engine, session_factory, test_database_url: str
) -> None:
    from pr_point.bot.polling import (
        PollingLockLostError,
        acquire_polling_singleton,
        run_polling_runner,
    )

    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 30140)
        source = await make_source(uow.session, owner.id)
        await create_auto_campaign(uow.session, owner.id, source.id, key="poll-loss")

    token = "123456789:longpoll-lock-loss-token"
    lock_engine, lock_connection = await acquire_polling_singleton(test_database_url, token)
    lock_pid = (await lock_connection.execute(text("SELECT pg_backend_pid()"))).scalar_one()
    entered = asyncio.Event()
    release = asyncio.Event()

    class FakeBot:
        id = 42

        async def get_updates(
            self,
            *,
            offset,
            timeout,  # noqa: ASYNC109 - mirrors aiogram Bot.get_updates
            allowed_updates,
        ):
            entered.set()
            await release.wait()
            post = SimpleNamespace(
                chat=SimpleNamespace(
                    id=SOURCE_CHAT_ID, username=SOURCE_USERNAME, title="Auto channel"
                ),
                message_id=1,
                date=datetime.now(UTC),
            )
            return [SimpleNamespace(update_id=1234, channel_post=post)]

    class FakeDispatcher:
        async def feed_update(self, bot, update) -> None:
            raise AssertionError("dispatcher must not process critical updates")

    settings = SimpleNamespace(
        polling_timeout_seconds=30,
        allowed_updates_list=(
            "channel_post",
            "edited_channel_post",
            "message",
            "my_chat_member",
        ),
        auto_queue_max_rows=100,
    )
    stop_event = asyncio.Event()
    runner = asyncio.create_task(
        run_polling_runner(
            FakeBot(),
            FakeDispatcher(),
            settings,
            token=token,
            session_factory=session_factory,
            stop_event=stop_event,
            lock_engine=lock_engine,
            lock_connection=lock_connection,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        # Terminate the lock-owning database connection from another session
        # while getUpdates is still blocked, then release the mocked response.
        # The runner must revalidate and stop without processing the batch.
        async with db_engine.connect() as killer:
            await killer.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": lock_pid})
        release.set()
        with pytest.raises(PollingLockLostError):
            await asyncio.wait_for(runner, timeout=5)
    finally:
        release.set()
        stop_event.set()
        if not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        await lock_engine.dispose()
    async with session_factory() as session:
        assert await session.get(TelegramUpdateInbox, (42, 1234)) is None
        assert (
            await session.execute(select(func.count()).select_from(AutoCampaignWork))
        ).scalar_one() == 0
        assert (
            await session.execute(select(func.count()).select_from(AutoSourcePost))
        ).scalar_one() == 0


# ------------------------------------------- corrective escrow anomaly tests

ANOMALY_CODE = "escrow_anomaly_policy_review"


async def _corrupt_campaign_escrow_balance(
    session_factory, campaign_id: int, *, balance: int
) -> None:
    """Test-only invariant violation: detach escrow balance from its ledger."""
    async with UnitOfWork(session_factory) as uow:
        result = await uow.session.execute(
            text(
                "UPDATE wallet_accounts SET balance = :balance "
                "WHERE owner_type = 'campaign' AND owner_id = :campaign_id "
                "AND account_type = 'campaign_escrow' AND currency = 'PTS'"
            ),
            {"balance": balance, "campaign_id": campaign_id},
        )
        assert result.rowcount == 1


async def _corrupt_attempt_escrow_balance(
    session_factory, attempt_id: int, *, balance: int
) -> None:
    """Test-only invariant violation: detach an attempt escrow from its ledger."""
    async with UnitOfWork(session_factory) as uow:
        result = await uow.session.execute(
            text(
                "UPDATE wallet_accounts SET balance = :balance "
                "WHERE id = ("
                "SELECT escrow_account_id FROM task_attempts WHERE id = :attempt_id"
                ")"
            ),
            {"balance": balance, "attempt_id": attempt_id},
        )
        assert result.rowcount == 1


async def _remove_campaign_escrow_account(session_factory, campaign_id: int) -> None:
    """Test-only invariant violation: delete the campaign escrow account.

    The ledger triggers are disabled only inside this disposable fixture
    transaction with superuser ``session_replication_role = 'replica'`` so the
    fixture can create a genuinely missing account; the role resets on commit.
    """
    async with UnitOfWork(session_factory) as uow:
        escrow_id = (
            await uow.session.execute(
                text(
                    "SELECT id FROM wallet_accounts "
                    "WHERE owner_type = 'campaign' AND owner_id = :campaign_id "
                    "AND account_type = 'campaign_escrow' AND currency = 'PTS'"
                ),
                {"campaign_id": campaign_id},
            )
        ).scalar_one()
        await uow.session.execute(text("SET LOCAL session_replication_role = 'replica'"))
        entries = await uow.session.execute(
            text("DELETE FROM ledger_entries WHERE account_id = :account_id"),
            {"account_id": escrow_id},
        )
        assert entries.rowcount >= 1
        deleted = await uow.session.execute(
            text("DELETE FROM wallet_accounts WHERE id = :account_id"),
            {"account_id": escrow_id},
        )
        assert deleted.rowcount == 1


async def _assert_policy_review_records(
    session, *, campaign_id: int, owner_id: int, owner_telegram_id: int
) -> None:
    audits = list(
        (
            await session.execute(
                select(AdminAuditLog)
                .where(AdminAuditLog.entity_type == "campaign")
                .order_by(AdminAuditLog.id)
            )
        ).scalars()
    )
    assert len(audits) == 1
    audit = audits[0]
    assert audit.entity_id == campaign_id
    assert audit.action_code == ANOMALY_CODE
    assert audit.reason == ANOMALY_CODE
    assert audit.before_state is not None and audit.after_state is not None

    tickets = list((await session.execute(select(SupportTicket))).scalars())
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.user_id == owner_id
    assert ticket.category == "policy_review"
    assert ticket.subject == ANOMALY_CODE
    assert ticket.status.value == "open"
    assert ticket.related_type == "campaign"
    assert ticket.related_id == campaign_id

    notices = list(
        (
            await session.execute(
                select(NotificationOutbox).where(
                    NotificationOutbox.event_type == "campaign.policy_review"
                )
            )
        ).scalars()
    )
    assert len(notices) == 1
    notice = notices[0]
    assert notice.recipient_user_id == owner_id
    assert notice.telegram_chat_id == owner_telegram_id
    assert notice.template_key == "notify.campaign.policy_review"
    assert notice.idempotency_key == f"campaign_policy_review:{campaign_id}"
    assert notice.params == {"campaign_id": campaign_id}


async def test_auto_escrow_shortfall_settlement_routes_policy_review_once(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30200, amount=500)
        worker = await make_user(uow.session, 30201)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="anomaly-shortfall", budget=105, gross=50
        )
        assert campaign.max_completions == 2
        campaign_id, owner_id = campaign.id, owner.id
        owner_telegram_id, worker_id = owner.telegram_id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(201, update_id=2001), max_queue_rows=100
        )
        await ingest_channel_post(
            uow.session, event=post_event(202, update_id=2002), max_queue_rows=100
        )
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
        epoch_before = (
            await session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
    assert len(task_ids) == 2
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_ids[0], ttl_minutes=30)
        attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        settled = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            attempt_id,
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert settled.status == AttemptStatus.SETTLED.value
    async with session_factory() as session:
        # C=1<M=2, A=0, R=55: legitimate state before the fixture discrepancy.
        assert await _campaign_escrow_balance(session, campaign_id) == 55
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None and campaign.status is CampaignStatus.ACTIVE

    # Persisted unexplained discrepancy: C<M, A=0, R=5<G under immutable ledger.
    await _corrupt_campaign_escrow_balance(session_factory, campaign_id, balance=5)
    async with session_factory() as session:
        ledger_before = int(
            (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
        )
        owner_balance_before = int(
            (
                await session.execute(
                    select(WalletAccount.balance).where(WalletAccount.id == account_id)
                )
            ).scalar_one()
        )

    async with UnitOfWork(session_factory) as uow:
        duplicate = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=12))
        ).settle_attempt(
            attempt_id,
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert duplicate.duplicate is True
        assert duplicate.status == AttemptStatus.SETTLED.value

    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.POLICY_REVIEW
        assert campaign.pause_detail == ANOMALY_CODE
        assert campaign.draining_started_at is None
        assert campaign.closed_at is None
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        tasks = list(
            (
                await session.execute(
                    select(Task).where(Task.campaign_id == campaign_id).order_by(Task.id)
                )
            ).scalars()
        )
        assert tasks[0].status is TaskStatus.COMPLETED
        assert tasks[1].status is TaskStatus.PAUSED
        assert tasks[1].pause_reason is PauseReason.POLICY_REVIEW
        assert tasks[1].pause_detail == ANOMALY_CODE
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == owner_balance_before
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )

    # Owner Resume cannot clear the review pause; repeated finalization and
    # duplicate settlement never add audit/ticket/outbox rows, epoch bumps,
    # refunds, or ledger transactions.
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).resume(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_resumable"
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).cancel(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_cancellable"
    async with UnitOfWork(session_factory) as uow:
        expired = await CampaignService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=13))
        ).expire(owner_id, campaign_id)
        assert expired.changed is False
        assert expired.refunded == 0
    async with UnitOfWork(session_factory) as uow:
        again = await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=14))
        ).settle_attempt(
            attempt_id,
            user_id=worker_id,
            verifier_result={"method": "timed_confirmation"},
        )
        assert again.duplicate is True
        campaign = await uow.session.get(Campaign, campaign_id)
        auto = (
            await uow.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None and campaign.status is CampaignStatus.PAUSED
        assert auto.is_active is False and auto.queue_epoch == epoch_before + 1
    async with session_factory() as session:
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )


async def test_auto_escrow_shortfall_worker_fails_closed_to_policy_review(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30210, amount=500)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="anomaly-worker", budget=105, gross=50
        )
        campaign_id, owner_id = campaign.id, owner.id
        owner_telegram_id = owner.telegram_id
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        await ingest_channel_post(
            uow.session, event=post_event(211, update_id=2011), max_queue_rows=100
        )
        await ingest_channel_post(
            uow.session, event=post_event(212, update_id=2012), max_queue_rows=100
        )
    await _corrupt_campaign_escrow_balance(session_factory, campaign_id, balance=5)
    async with session_factory() as session:
        work_ids = list(
            (
                await session.execute(select(AutoCampaignWork.id).order_by(AutoCampaignWork.id))
            ).scalars()
        )
        ledger_before = int(
            (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
        )
        owner_balance_before = int(
            (
                await session.execute(
                    select(WalletAccount.balance).where(WalletAccount.id == account_id)
                )
            ).scalar_one()
        )
    assert len(work_ids) == 2

    created = await process_due_auto_work(session_factory, limit=1)
    assert created == 0
    async with session_factory() as session:
        # C=0<M=2, A=0, C+A<M and R=5<G: anomaly, not a queue skip.
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.POLICY_REVIEW
        assert campaign.pause_detail == ANOMALY_CODE
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        first_work = await session.get(AutoCampaignWork, work_ids[0])
        second_work = await session.get(AutoCampaignWork, work_ids[1])
        assert first_work is not None and second_work is not None
        assert first_work.status is AutoWorkStatus.FAILED
        assert first_work.failure_code == ANOMALY_CODE
        assert first_work.terminal_at is not None
        assert first_work.lease_owner is None
        assert first_work.failure_code not in {"budget_unavailable", "capacity_reached"}
        assert second_work.status is AutoWorkStatus.PENDING
        assert second_work.queue_epoch == epoch_before
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == owner_balance_before
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )

    # Residual pending work for the inactive policy-review campaign is swept
    # with the same durable anomaly reason and still creates no task.
    cancelled = await sweep_auto_work(session_factory)
    assert cancelled == 1
    assert await process_due_auto_work(session_factory) == 0
    async with session_factory() as session:
        second_work = await session.get(AutoCampaignWork, work_ids[1])
        assert second_work is not None
        assert second_work.status is AutoWorkStatus.CANCELLED
        assert second_work.failure_code == ANOMALY_CODE
        assert second_work.terminal_at is not None
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )


async def test_missing_auto_escrow_account_worker_fails_closed_to_policy_review(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30220, amount=500)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="missing-worker", budget=105, gross=50
        )
        campaign_id, owner_id = campaign.id, owner.id
        owner_telegram_id = owner.telegram_id
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        await ingest_channel_post(
            uow.session, event=post_event(221, update_id=2021), max_queue_rows=100
        )
    await _remove_campaign_escrow_account(session_factory, campaign_id)
    async with session_factory() as session:
        work_id = (await session.execute(select(AutoCampaignWork.id))).scalar_one()
        ledger_before = int(
            (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
        )
        owner_balance_before = int(
            (
                await session.execute(
                    select(WalletAccount.balance).where(WalletAccount.id == account_id)
                )
            ).scalar_one()
        )

    created = await process_due_auto_work(session_factory)
    assert created == 0
    async with session_factory() as session:
        assert (
            await session.execute(
                select(func.count())
                .select_from(WalletAccount)
                .where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id == campaign_id,
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                )
            )
        ).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0
        work = await session.get(AutoCampaignWork, work_id)
        assert work is not None
        assert work.status is AutoWorkStatus.FAILED
        assert work.failure_code == ANOMALY_CODE
        assert work.failure_code != "budget_unavailable"
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.POLICY_REVIEW
        assert campaign.pause_detail == ANOMALY_CODE
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == owner_balance_before
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )


async def test_missing_auto_escrow_account_start_fails_closed_to_policy_review(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30230, amount=500)
        worker = await make_user(uow.session, 30231)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session, owner.id, source.id, key="missing-start", budget=105, gross=50
        )
        campaign_id, owner_id = campaign.id, owner.id
        owner_telegram_id = owner.telegram_id
        worker_id = worker.id
        epoch_before = (
            await uow.session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        await ingest_channel_post(
            uow.session, event=post_event(231, update_id=2031), max_queue_rows=100
        )
    await process_due_auto_work(session_factory)
    async with session_factory() as session:
        task_id = (await session.execute(select(Task.id))).scalar_one()
    await _remove_campaign_escrow_account(session_factory, campaign_id)
    async with session_factory() as session:
        ledger_before = int(
            (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
        )
        owner_balance_before = int(
            (
                await session.execute(
                    select(WalletAccount.balance).where(WalletAccount.id == account_id)
                )
            ).scalar_one()
        )

    with pytest.raises(CampaignExhaustedError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
                worker_id, task_id, ttl_minutes=30
            )
    assert exc.value.code == "campaign_exhausted"
    async with session_factory() as session:
        # The route persisted despite the rejected Start, with no attempt/escrow
        # row, no recreated campaign escrow and no financial movement.
        assert (
            await session.execute(select(func.count()).select_from(TaskAttempt))
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(func.count())
                .select_from(WalletAccount)
                .where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id == campaign_id,
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                )
            )
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(func.count())
                .select_from(WalletAccount)
                .where(WalletAccount.owner_type == WalletOwnerType.ATTEMPT)
            )
        ).scalar_one() == 0
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.status is TaskStatus.PAUSED
        assert task.pause_reason is PauseReason.POLICY_REVIEW
        assert task.pause_detail == ANOMALY_CODE
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.POLICY_REVIEW
        assert campaign.pause_detail == ANOMALY_CODE
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == owner_balance_before
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )


async def test_reservation_pressure_with_unreconciled_attempt_escrow_routes_policy_review(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 30240, amount=500)
        worker = await make_user(uow.session, 30241)
        source = await make_source(uow.session, owner.id)
        campaign = await create_auto_campaign(
            uow.session,
            owner.id,
            source.id,
            key="pressure-anomaly",
            budget=105,
            gross=50,
        )
        campaign_id, owner_id = campaign.id, owner.id
        owner_telegram_id, worker_id = owner.telegram_id, worker.id
        await ingest_channel_post(
            uow.session, event=post_event(241, update_id=2041), max_queue_rows=100
        )
        await ingest_channel_post(
            uow.session, event=post_event(242, update_id=2042), max_queue_rows=100
        )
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
        epoch_before = (
            await session.execute(
                select(AutoCampaign.queue_epoch).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
    assert len(task_ids) == 2

    attempt_ids: list[int] = []
    for index, task_id in enumerate(task_ids):
        async with UnitOfWork(session_factory) as uow:
            start = await EarnService(
                uow.session,
                view_confirm_secret="secret",
                clock=FixedClock(t0 + timedelta(seconds=index)),
            ).create_attempt(worker_id, task_id, ttl_minutes=30)
            attempt_ids.append(start.attempt_id)

    async with session_factory() as session:
        # Valid pressure before the fixture discrepancy: C=0, A=2, R=5, E=100.
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(
                select(func.coalesce(func.sum(WalletAccount.balance), 0)).where(
                    WalletAccount.owner_type == WalletOwnerType.ATTEMPT,
                    WalletAccount.owner_id.in_(attempt_ids),
                    WalletAccount.account_type == WalletAccountType.ATTEMPT_ESCROW,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one() == 100
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.queue_epoch == epoch_before

    # Queue two more posts while the campaign is under valid pressure, then
    # corrupt one attempt escrow so R + E + F + C*G = 100 != B0 = 105.
    async with UnitOfWork(session_factory) as uow:
        first_post = await ingest_channel_post(
            uow.session, event=post_event(243, update_id=2043), max_queue_rows=100
        )
        second_post = await ingest_channel_post(
            uow.session, event=post_event(244, update_id=2044), max_queue_rows=100
        )
        assert first_post is not None and second_post is not None
        queued_post_ids = (first_post.id, second_post.id)
    async with session_factory() as session:
        work_ids = list(
            (
                await session.execute(
                    select(AutoCampaignWork.id)
                    .where(AutoCampaignWork.source_post_id.in_(queued_post_ids))
                    .order_by(AutoCampaignWork.id)
                )
            ).scalars()
        )
    assert len(work_ids) == 2
    await _corrupt_attempt_escrow_balance(session_factory, attempt_ids[0], balance=45)
    async with session_factory() as session:
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(
                select(func.coalesce(func.sum(WalletAccount.balance), 0)).where(
                    WalletAccount.owner_type == WalletOwnerType.ATTEMPT,
                    WalletAccount.owner_id.in_(attempt_ids),
                    WalletAccount.account_type == WalletAccountType.ATTEMPT_ESCROW,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one() == 95
        ledger_before = int(
            (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
        )
        owner_balance_before = int(
            (
                await session.execute(
                    select(WalletAccount.balance).where(WalletAccount.id == account_id)
                )
            ).scalar_one()
        )
        task_count_before = (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.campaign_id == campaign_id)
            )
        ).scalar_one()
        attempt_count_before = (
            await session.execute(
                select(func.count())
                .select_from(TaskAttempt)
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(Task.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert task_count_before == 2
        assert attempt_count_before == 2

    # Reservation pressure alone cannot excuse the unreconciled invariant: the
    # Worker fails closed instead of deferring or creating a task.
    created = await process_due_auto_work(session_factory, limit=1)
    assert created == 0
    async with session_factory() as session:
        assert (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.campaign_id == campaign_id)
            )
        ).scalar_one() == 2
        assert (
            await session.execute(
                select(func.count())
                .select_from(TaskAttempt)
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(Task.campaign_id == campaign_id)
            )
        ).scalar_one() == 2
        work = await session.get(AutoCampaignWork, work_ids[0])
        assert work is not None
        assert work.status is AutoWorkStatus.FAILED
        assert work.failure_code == ANOMALY_CODE
        assert work.terminal_at is not None
        assert work.lease_owner is None
        residual = await session.get(AutoCampaignWork, work_ids[1])
        assert residual is not None
        assert residual.status is AutoWorkStatus.PENDING
        assert residual.queue_epoch == epoch_before
        campaign = await session.get(Campaign, campaign_id)
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert campaign is not None
        assert campaign.status is CampaignStatus.PAUSED
        assert campaign.pause_reason is PauseReason.POLICY_REVIEW
        assert campaign.pause_detail == ANOMALY_CODE
        assert campaign.draining_started_at is None
        assert campaign.closed_at is None
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        tasks = list(
            (
                await session.execute(
                    select(Task).where(Task.campaign_id == campaign_id).order_by(Task.id)
                )
            ).scalars()
        )
        assert all(task.status is TaskStatus.PAUSED for task in tasks)
        assert all(task.pause_reason is PauseReason.POLICY_REVIEW for task in tasks)
        assert all(task.pause_detail == ANOMALY_CODE for task in tasks)
        assert await _campaign_escrow_balance(session, campaign_id) == 5
        assert (
            await session.execute(
                select(func.coalesce(func.sum(WalletAccount.balance), 0)).where(
                    WalletAccount.owner_type == WalletOwnerType.ATTEMPT,
                    WalletAccount.owner_id.in_(attempt_ids),
                    WalletAccount.account_type == WalletAccountType.ATTEMPT_ESCROW,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one() == 95
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 0
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        assert (
            await session.execute(
                select(WalletAccount.balance).where(WalletAccount.id == account_id)
            )
        ).scalar_one() == owner_balance_before
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )

    # Residual work from the invalidated epoch is swept with the anomaly reason
    # and still creates no task, attempt, refund, or ledger movement.
    cancelled = await sweep_auto_work(session_factory)
    assert cancelled == 1
    assert await process_due_auto_work(session_factory) == 0
    async with session_factory() as session:
        residual = await session.get(AutoCampaignWork, work_ids[1])
        assert residual is not None
        assert residual.status is AutoWorkStatus.CANCELLED
        assert residual.failure_code == ANOMALY_CODE
        assert residual.terminal_at is not None
        assert (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.campaign_id == campaign_id)
            )
        ).scalar_one() == 2
        assert (
            await session.execute(
                select(func.count())
                .select_from(TaskAttempt)
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(Task.campaign_id == campaign_id)
            )
        ).scalar_one() == 2
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one()
        assert auto.is_active is False
        assert auto.queue_epoch == epoch_before + 1
        assert (
            int(
                (
                    await session.execute(text("SELECT count(*) FROM ledger_transactions"))
                ).scalar_one()
            )
            == ledger_before
        )
        await _assert_policy_review_records(
            session,
            campaign_id=campaign_id,
            owner_id=owner_id,
            owner_telegram_id=owner_telegram_id,
        )
