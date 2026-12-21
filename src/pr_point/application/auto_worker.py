"""Bounded auto-work processing and residual queue sweep for the worker.

Option B: no settlement, release, Start, cancellation, expiry, pause, or
access-loss flow locks work rows merely to clean the queue. Those flows only
make the campaign state authoritative and bump ``queue_epoch``. This module
owns the bounded, lease-aware, idempotent cleanup and the actual task creation.

Task creation revalidates every dependency under the global lock order
``AutoSourceConnection -> AutoCampaign -> AutoSourcePost -> work -> Campaign``.
A terminal campaign blocks task creation immediately, independently of how far
the sweep has progressed.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.auto_sources import source_username_is_safe
from pr_point.application.campaign_anomaly import (
    ANOMALY_WORK_FAILURE_CODE,
    auto_campaign_usage,
    detect_auto_escrow_anomaly,
    is_policy_review_campaign,
    route_auto_campaign_to_policy_review,
)
from pr_point.application.clock import Clock, DatabaseClock
from pr_point.domain.enums import (
    AttemptStatus,
    AutoPostStatus,
    AutoSourceStatus,
    AutoWorkStatus,
    CampaignStatus,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    VerifierMode,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourcePost,
    Campaign,
    Task,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 3600
DEFAULT_LEASE_SECONDS = 120
BATCH_LIMIT = 50
_ACTIVE_ATTEMPT_STATUSES = (
    AttemptStatus.STARTED,
    AttemptStatus.WAITING,
    AttemptStatus.SUBMITTED,
    AttemptStatus.PENDING_RETENTION,
)


def worker_identity() -> str:
    return os.environ.get("WORKER_INSTANCE_ID") or f"worker-{os.getpid()}"


def _backoff(attempt_count: int) -> timedelta:
    exponent = max(0, attempt_count - 1)
    return timedelta(seconds=min(BACKOFF_BASE_SECONDS * (2**exponent), BACKOFF_MAX_SECONDS))


async def claim_due_work(
    session_factory,
    *,
    clock: Clock,
    limit: int,
    lease_seconds: int,
    lease_owner: str,
) -> list[int]:
    """Claim due work rows in a short transaction; processing is separate."""
    async with UnitOfWork(session_factory) as uow:
        now = await clock.now(uow.session)
        rows = list(
            (
                await uow.session.execute(
                    select(AutoCampaignWork)
                    .where(
                        AutoCampaignWork.status.in_(
                            [AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING]
                        ),
                        AutoCampaignWork.next_attempt_at <= now,
                        or_(
                            AutoCampaignWork.lease_expires_at.is_(None),
                            AutoCampaignWork.lease_expires_at < now,
                        ),
                        or_(
                            AutoCampaignWork.status == AutoWorkStatus.PENDING,
                            AutoCampaignWork.lease_expires_at < now,
                        ),
                    )
                    .order_by(AutoCampaignWork.next_attempt_at, AutoCampaignWork.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).scalars()
        )
        for work in rows:
            work.status = AutoWorkStatus.PROCESSING
            work.lease_owner = lease_owner
            work.lease_expires_at = now + timedelta(seconds=lease_seconds)
        return [work.id for work in rows]


async def process_work_item(
    session_factory,
    *,
    work_id: int,
    clock: Clock,
    lease_owner: str,
    max_deferral_hours: int,
    now: datetime | None = None,
) -> str:
    """Revalidate and either create one task or terminalize the work row."""
    async with UnitOfWork(session_factory) as uow:
        session = uow.session
        moment = now or await clock.now(session)
        snapshot = await session.get(AutoCampaignWork, work_id)
        if snapshot is None:
            return "missing"
        auto_snapshot = await session.get(AutoCampaign, snapshot.auto_campaign_id)
        if auto_snapshot is None:
            return "missing"
        post = await session.get(AutoSourcePost, snapshot.source_post_id)
        if post is None:
            return "missing"

        source = None
        if auto_snapshot.source_connection_id is not None:
            source = (
                await session.execute(
                    select(AutoSourceConnection)
                    .where(AutoSourceConnection.id == auto_snapshot.source_connection_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
        auto = (
            await session.execute(
                select(AutoCampaign)
                .where(AutoCampaign.id == auto_snapshot.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        post = (
            await session.execute(
                select(AutoSourcePost)
                .where(AutoSourcePost.id == post.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        work = (
            await session.execute(
                select(AutoCampaignWork)
                .where(AutoCampaignWork.id == work_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        campaign = (
            await session.execute(
                select(Campaign)
                .where(Campaign.id == auto.campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

        if (
            work.status is not AutoWorkStatus.PROCESSING
            or work.lease_owner != lease_owner
            or work.lease_expires_at is None
            or work.lease_expires_at <= moment
        ):
            # Lost the lease or another worker already resolved it.
            return "skipped"
        if campaign is not None and is_policy_review_campaign(campaign):
            return await _terminal(
                uow.session,
                work,
                moment,
                AutoWorkStatus.CANCELLED,
                ANOMALY_WORK_FAILURE_CODE,
            )
        if work.queue_epoch != auto.queue_epoch or not auto.is_active:
            return await _terminal(
                uow.session, work, moment, AutoWorkStatus.CANCELLED, "stale_epoch"
            )
        if campaign is None or campaign.status is not CampaignStatus.ACTIVE:
            return await _terminal(
                uow.session,
                work,
                moment,
                AutoWorkStatus.CANCELLED,
                "campaign_inactive",
            )
        completed_total, active_reservations = await auto_campaign_usage(session, campaign.id)
        anomaly = await detect_auto_escrow_anomaly(
            session,
            campaign,
            completed_total=completed_total,
            active_reservations=active_reservations,
            flush=False,
        )
        if anomaly is not None:
            # Unexplained auto-campaign escrow shortage (or a missing/negative
            # account) is an invariant anomaly, never ordinary budget
            # exhaustion: fail closed to human policy review and invalidate
            # work with a durable anomaly reason, without creating a task.
            await route_auto_campaign_to_policy_review(
                session,
                campaign,
                auto_campaign=auto,
                anomaly=anomaly,
            )
            return await _terminal(
                uow.session,
                work,
                moment,
                AutoWorkStatus.FAILED,
                ANOMALY_WORK_FAILURE_CODE,
            )
        if (
            source is None
            or source.status is not AutoSourceStatus.ACTIVE
            or not source.ingestion_enabled
            or not source.bot_is_member
        ):
            return await _terminal(
                uow.session,
                work,
                moment,
                AutoWorkStatus.CANCELLED,
                "source_unavailable",
            )
        if source.username_stale or not source_username_is_safe(
            source, task_username=post.source_username
        ):
            return await _terminal(
                uow.session,
                work,
                moment,
                AutoWorkStatus.CANCELLED,
                "username_stale",
            )
        if (moment - work.deferral_origin_at) > timedelta(hours=max_deferral_hours):
            return await _terminal(
                uow.session, work, moment, AutoWorkStatus.EXPIRED, "deferral_expired"
            )

        if completed_total >= campaign.max_completions:
            if auto.is_active:
                # Permanent exhaustion: stop new ingestion/task creation and
                # invalidate remaining queued work; live reservations still
                # resolve before the campaign finalizes.
                auto.is_active = False
                auto.queue_epoch += 1
            return await _terminal(
                uow.session, work, moment, AutoWorkStatus.SKIPPED, "capacity_reached"
            )
        if (
            active_reservations
            and completed_total < campaign.max_completions
            and completed_total + active_reservations >= campaign.max_completions
        ):
            # C < M and C + A >= M: every remaining completion slot is already
            # reserved by a live attempt. The low escrow balance is temporary
            # reservation pressure, not permanent exhaustion. Defer under the
            # bounded queue policy so capacity reopens after a release.
            return await _defer(uow.session, work, moment, "reservation_pressure")
        if post.edited_at is not None:
            return await _terminal(
                uow.session, work, moment, AutoWorkStatus.CANCELLED, "post_edited"
            )

        task = Task(
            campaign_id=campaign.id,
            source_kind=TaskSourceKind.AUTO,
            task_type=TaskType.VIEW_POST,
            target_chat_id=post.source_chat_id,
            target_message_id=post.source_message_id,
            target_url=post.source_url,
            source_chat_id=post.source_chat_id,
            source_message_id=post.source_message_id,
            source_revision=post.revision,
            source_post_id=post.id,
            verifier_mode=VerifierMode.TIMED_CONFIRMATION,
            instructions=campaign.instructions,
            content_locale=campaign.content_locale,
            verifier_config={},
            retention_days=campaign.retention_days,
            max_completions=1,
            completed_count=0,
            status=TaskStatus.ACTIVE,
            activated_at=moment,
        )
        uow.session.add(task)
        await uow.session.flush()
        work.task_id = task.id
        work.status = AutoWorkStatus.TASK_CREATED
        work.lease_owner = None
        work.lease_expires_at = None
        work.failure_code = None
        work.next_attempt_at = moment
        post.status = AutoPostStatus.TASK_CREATED
        await uow.session.flush()
        logger.info(
            "auto_work.task_created work_id=%s task_id=%s campaign_id=%s",
            work.id,
            task.id,
            campaign.id,
        )
        return "task_created"


async def _defer(
    session: AsyncSession,
    work: AutoCampaignWork,
    moment: datetime,
    failure_code: str,
) -> str:
    """Return a leased work item to the bounded queue under backoff.

    Used for temporary reservation pressure: the campaign is healthy and the
    post remains eligible once a live reservation is released. Bounded by
    ``deferral_origin_at`` through the existing expiry sweep.
    """
    work.attempt_count += 1
    work.status = AutoWorkStatus.PENDING
    work.failure_code = failure_code
    work.lease_owner = None
    work.lease_expires_at = None
    work.next_attempt_at = moment + _backoff(work.attempt_count)
    await session.flush()
    return "deferred"


async def _terminal(
    session: AsyncSession,
    work: AutoCampaignWork,
    moment: datetime,
    status: AutoWorkStatus,
    failure_code: str,
) -> str:
    work.status = status
    work.failure_code = failure_code
    work.terminal_at = moment
    work.lease_owner = None
    work.lease_expires_at = None
    await session.flush()
    return status.value


async def record_work_failure(
    session_factory,
    *,
    work_id: int,
    lease_owner: str,
    clock: Clock,
    max_deferral_hours: int,
) -> None:
    """Record a transient failure with exponential backoff or terminalize it."""
    async with UnitOfWork(session_factory) as uow:
        session = uow.session
        work = (
            await session.execute(
                select(AutoCampaignWork)
                .where(AutoCampaignWork.id == work_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if work is None or work.status is not AutoWorkStatus.PROCESSING:
            return
        if work.lease_owner != lease_owner:
            return
        moment = await clock.now(session)
        work.attempt_count += 1
        work.lease_owner = None
        work.lease_expires_at = None
        if work.attempt_count >= MAX_ATTEMPTS or (moment - work.deferral_origin_at) > timedelta(
            hours=max_deferral_hours
        ):
            work.status = AutoWorkStatus.FAILED
            work.failure_code = "retry_exhausted"
            work.terminal_at = moment
        else:
            work.status = AutoWorkStatus.PENDING
            work.next_attempt_at = moment + _backoff(work.attempt_count)
        await session.flush()


async def process_due_auto_work(
    session_factory,
    *,
    clock: Clock | None = None,
    limit: int = 20,
    max_deferral_hours: int = 24,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> int:
    clock = clock or DatabaseClock()
    lease_owner = worker_identity()
    work_ids = await claim_due_work(
        session_factory,
        clock=clock,
        limit=limit,
        lease_seconds=lease_seconds,
        lease_owner=lease_owner,
    )
    created = 0
    for work_id in work_ids:
        try:
            result = await process_work_item(
                session_factory,
                work_id=work_id,
                clock=clock,
                lease_owner=lease_owner,
                max_deferral_hours=max_deferral_hours,
            )
            created += int(result == "task_created")
        except Exception:
            logger.exception("auto_work.process_failed work_id=%s", work_id)
            try:
                await record_work_failure(
                    session_factory,
                    work_id=work_id,
                    lease_owner=lease_owner,
                    clock=clock,
                    max_deferral_hours=max_deferral_hours,
                )
            except Exception:
                logger.exception("auto_work.failure_record_failed work_id=%s", work_id)
    return created


async def expire_deferred_work(
    session_factory,
    *,
    clock: Clock | None = None,
    max_deferral_hours: int = 24,
    limit: int = BATCH_LIMIT,
) -> int:
    clock = clock or DatabaseClock()
    async with UnitOfWork(session_factory) as uow:
        moment = await clock.now(uow.session)
        rows = list(
            (
                await uow.session.execute(
                    select(AutoCampaignWork)
                    .where(
                        AutoCampaignWork.status == AutoWorkStatus.PENDING,
                        AutoCampaignWork.deferral_origin_at
                        < moment - timedelta(hours=max_deferral_hours),
                    )
                    .order_by(AutoCampaignWork.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).scalars()
        )
        for work in rows:
            work.status = AutoWorkStatus.EXPIRED
            work.failure_code = "deferral_expired"
            work.terminal_at = moment
        return len(rows)


async def sweep_auto_work(
    session_factory,
    *,
    clock: Clock | None = None,
    limit: int = BATCH_LIMIT,
) -> int:
    """Cancel residual non-terminal work for inactive auto campaigns.

    Bounded and idempotent. It locks only the auto campaign and its work rows;
    campaign and task rows are made authoritative by the terminating flow, so
    no work-row lock is ever needed there.
    """
    clock = clock or DatabaseClock()
    async with UnitOfWork(session_factory) as uow:
        moment = await clock.now(uow.session)
        candidates = list(
            (
                await uow.session.execute(
                    select(AutoCampaign.id)
                    .join(Campaign, Campaign.id == AutoCampaign.campaign_id)
                    .where(
                        AutoCampaign.is_active.is_(False),
                        Campaign.status != CampaignStatus.ACTIVE,
                    )
                    .order_by(AutoCampaign.id)
                    .limit(limit)
                )
            ).scalars()
        )
        cancelled = 0
        for auto_id in candidates:
            auto = (
                await uow.session.execute(
                    select(AutoCampaign)
                    .where(AutoCampaign.id == auto_id)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if auto is None:
                continue
            campaign = (
                await uow.session.execute(
                    select(Campaign)
                    .where(Campaign.id == auto.campaign_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            failure_code = (
                ANOMALY_WORK_FAILURE_CODE
                if campaign is not None and is_policy_review_campaign(campaign)
                else "campaign_inactive"
            )
            rows = list(
                (
                    await uow.session.execute(
                        select(AutoCampaignWork)
                        .where(
                            AutoCampaignWork.auto_campaign_id == auto.id,
                            AutoCampaignWork.status.in_(
                                [AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING]
                            ),
                        )
                        .order_by(AutoCampaignWork.id)
                        .with_for_update(skip_locked=True)
                    )
                ).scalars()
            )
            for work in rows:
                work.status = AutoWorkStatus.CANCELLED
                work.failure_code = failure_code
                work.terminal_at = moment
                work.lease_owner = None
                work.lease_expires_at = None
                cancelled += 1
        return cancelled
