"""Durable ingestion of critical Telegram updates for Phase 12.

The custom polling runner calls these functions inside one PostgreSQL
transaction per update. The durable inbox claim is the first statement in that
transaction and is a pre-lock idempotency gate, not a domain row lock. Domain
locks are then acquired in the global order:

``AutoSourceConnection -> AutoCampaign -> AutoSourcePost -> work -> Campaign ->
Task``.

If any statement fails, the transaction (including the inbox claim) rolls back,
so the runner never advances the Telegram offset past an effect that was not
committed. Delivery is therefore at-least-once with idempotent effects.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.auto_sources import (
    AutoSourceService,
    lock_source_for_update,
    mark_source_username_stale,
    valid_public_username,
    verified_source_username,
)
from pr_point.application.chat_access import BotAccessUpdate, handle_bot_access_change
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    AttemptStatus,
    AutoPostStatus,
    AutoSourceStatus,
    AutoWorkStatus,
    TaskStatus,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourcePost,
    Campaign,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.platform_tables import TelegramUpdateInbox
from pr_point.infrastructure.db.models.task_execution import TaskAttempt

logger = logging.getLogger(__name__)

CRITICAL_UPDATE_TYPES = frozenset({"channel_post", "edited_channel_post", "my_chat_member"})
ACTIVE_ATTEMPT_STATUSES = (
    AttemptStatus.STARTED,
    AttemptStatus.WAITING,
    AttemptStatus.SUBMITTED,
    AttemptStatus.PENDING_RETENTION,
)
CAPACITY_NOTICE_SECONDS = 3600


@dataclass(frozen=True, slots=True)
class ChannelPostEvent:
    chat_id: int
    message_id: int
    chat_username: str | None
    chat_title: str | None
    occurred_at: datetime
    update_id: int


@dataclass(frozen=True, slots=True)
class ChatSharedEvent:
    telegram_user_id: int
    request_id: int
    chat_id: int
    username: str | None
    title: str | None
    update_id: int


@dataclass(frozen=True, slots=True)
class MembershipEvent:
    chat_id: int
    chat_type: str
    chat_title: str | None
    member_status: str
    update_id: int
    occurred_at: datetime


def update_type_of(update: Any) -> str | None:
    """Classify an aiogram ``Update`` without trusting attribute presence."""
    for name in ("channel_post", "edited_channel_post", "my_chat_member"):
        if getattr(update, name, None) is not None:
            return name
    message = getattr(update, "message", None)
    if message is not None and getattr(message, "chat_shared", None) is not None:
        return "chat_shared"
    return None


def is_critical_update(update: Any) -> bool:
    return update_type_of(update) is not None


async def claim_inbox(
    session: AsyncSession,
    *,
    bot_id: int,
    update_id: int,
    update_type: str,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Insert the durable inbox row; ``False`` means already handled.

    This must be the first database statement in the critical-update
    transaction and must run before any domain lock.
    """
    row = (
        await session.execute(
            pg_insert(TelegramUpdateInbox)
            .values(
                bot_id=bot_id,
                update_id=update_id,
                update_type=update_type,
                payload=payload or {},
                status="processing",
                received_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=["bot_id", "update_id"])
            .returning(TelegramUpdateInbox.update_id)
        )
    ).scalar_one_or_none()
    return row is not None


async def mark_inbox_processed(session: AsyncSession, *, bot_id: int, update_id: int) -> None:
    inbox = await session.get(TelegramUpdateInbox, (bot_id, update_id))
    if inbox is not None:
        inbox.status = "processed"
        inbox.processed_at = datetime.now(UTC)


async def ingest_channel_post(
    session: AsyncSession,
    *,
    event: ChannelPostEvent,
    max_queue_rows: int,
) -> AutoSourcePost | None:
    """Record one new channel post and enqueue bounded auto work.

    The post identity is retained permanently; a compact tombstone is kept even
    when the queue is full. No task is created here: the worker creates it
    after revalidating the campaign, source, epoch, lease, revision, and
    capacity under locks.
    """
    connection = await lock_source_for_update(session, event.chat_id)
    if connection is None:
        return None
    if connection.username_stale:
        # New work stays blocked until the owner explicitly re-verifies the
        # canonical chat id through a fresh ChatShared selection. Retain the
        # canonical (chat_id, message_id) identity so a redelivery after
        # re-verification can never turn this post into a task.
        return await _retain_skipped_tombstone(session, connection, event)
    if (
        connection.status is not AutoSourceStatus.ACTIVE
        or not connection.ingestion_enabled
        or not connection.bot_is_member
    ):
        return None

    # Never fall back to the stored username. The post's public username must
    # still match the owner-verified snapshot; a missing or changed username is
    # an identity change, not a harmless omission.
    observed_username = valid_public_username(event.chat_username)
    verified_username = verified_source_username(connection)
    if (
        observed_username is None
        or verified_username is None
        or observed_username.lower() != verified_username.lower()
    ):
        await mark_source_username_stale(
            session,
            connection,
            observed_username=observed_username,
            update_id=event.update_id,
        )
        # Retain the canonical (chat_id, message_id) identity as a tombstone so
        # a later redelivery can never turn this post into a task.
        return await _retain_skipped_tombstone(
            session,
            connection,
            event,
            source_username=observed_username,
        )

    username = observed_username
    auto_campaign = (
        await session.execute(
            select(AutoCampaign)
            .where(
                AutoCampaign.source_connection_id == connection.id,
                AutoCampaign.is_active.is_(True),
            )
            .order_by(AutoCampaign.id)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()

    moment = datetime.now(UTC)
    inserted = (
        await session.execute(
            pg_insert(AutoSourcePost)
            .values(
                source_connection_id=connection.id,
                source_chat_id=event.chat_id,
                source_message_id=event.message_id,
                source_username=username,
                source_url=f"https://t.me/{username}/{event.message_id}",
                revision=1,
                status=AutoPostStatus.DISCOVERED,
                first_seen_at=moment,
                last_seen_at=moment,
            )
            .on_conflict_do_nothing(index_elements=["source_chat_id", "source_message_id"])
            .returning(AutoSourcePost.id)
        )
    ).scalar_one_or_none()
    post = (
        await session.execute(
            select(AutoSourcePost)
            .where(
                AutoSourcePost.source_chat_id == event.chat_id,
                AutoSourcePost.source_message_id == event.message_id,
            )
            .with_for_update()
        )
    ).scalar_one()
    post.last_seen_at = moment
    if inserted is None:
        # Duplicate post delivery (for example after an offset rewind). The work
        # row is unique per campaign, so no second task can be produced.
        return post
    if post.edited_at is not None or post.revision != 1:
        post.status = AutoPostStatus.SKIPPED
        return post
    if auto_campaign is None:
        post.status = AutoPostStatus.SKIPPED
        return post

    origin = event.occurred_at if event.occurred_at <= moment else moment
    used = (
        await session.execute(
            select(func.count(AutoCampaignWork.id)).where(
                AutoCampaignWork.auto_campaign_id == auto_campaign.id,
                AutoCampaignWork.status.in_([AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING]),
            )
        )
    ).scalar_one()
    if used >= max_queue_rows:
        work = AutoCampaignWork(
            auto_campaign_id=auto_campaign.id,
            source_post_id=post.id,
            status=AutoWorkStatus.DEFERRED_QUEUE_FULL,
            queue_epoch=auto_campaign.queue_epoch,
            attempt_count=0,
            next_attempt_at=moment,
            deferral_origin_at=origin,
            failure_code="queue_full",
            terminal_at=moment,
        )
        session.add(work)
        post.status = AutoPostStatus.SKIPPED
        auto_campaign.capacity_dropped_total += 1
        await session.flush()
        await self_notice_capacity(session, auto_campaign, moment)
        return post

    work = AutoCampaignWork(
        auto_campaign_id=auto_campaign.id,
        source_post_id=post.id,
        status=AutoWorkStatus.PENDING,
        queue_epoch=auto_campaign.queue_epoch,
        attempt_count=0,
        next_attempt_at=moment,
        deferral_origin_at=origin,
    )
    session.add(work)
    await session.flush()
    return post


async def _retain_skipped_tombstone(
    session: AsyncSession,
    connection: AutoSourceConnection,
    event: ChannelPostEvent,
    *,
    source_username: str | None = None,
) -> AutoSourcePost:
    """Store the canonical post identity without creating any work.

    Used for missing/changed usernames and for posts observed while the source
    is stale. A redelivery after later re-verification therefore observes the
    existing identity and cannot become a fresh task.
    """
    moment = datetime.now(UTC)
    observed = (
        source_username
        if source_username is not None
        else valid_public_username(event.chat_username)
    )
    await session.execute(
        pg_insert(AutoSourcePost)
        .values(
            source_connection_id=connection.id,
            source_chat_id=event.chat_id,
            source_message_id=event.message_id,
            source_username=observed,
            source_url=None,
            revision=1,
            status=AutoPostStatus.SKIPPED,
            first_seen_at=moment,
            last_seen_at=moment,
        )
        .on_conflict_do_nothing(index_elements=["source_chat_id", "source_message_id"])
    )
    post = (
        await session.execute(
            select(AutoSourcePost).where(
                AutoSourcePost.source_chat_id == event.chat_id,
                AutoSourcePost.source_message_id == event.message_id,
            )
        )
    ).scalar_one()
    post.last_seen_at = moment
    return post


async def self_notice_capacity(
    session: AsyncSession, auto_campaign: AutoCampaign, moment: datetime
) -> None:
    """Send at most one aggregated owner notice per hour per campaign."""
    if (
        auto_campaign.capacity_notice_last_at is not None
        and (moment - auto_campaign.capacity_notice_last_at).total_seconds()
        < CAPACITY_NOTICE_SECONDS
    ):
        return
    campaign = await session.get(Campaign, auto_campaign.campaign_id)
    if campaign is None:
        return
    owner = await session.get(User, campaign.owner_id)
    if owner is None:
        return
    auto_campaign.capacity_notice_last_at = moment
    await enqueue_notification(
        session,
        event_type="auto_campaign.queue_full",
        template_key="notify.auto_campaign.queue_full",
        idempotency_key=(
            "auto_queue_full:"
            f"{auto_campaign.id}:{int(moment.timestamp()) // CAPACITY_NOTICE_SECONDS}"
        ),
        locale=owner.locale,
        recipient_user_id=owner.id,
        telegram_chat_id=owner.telegram_id,
        params={
            "campaign_id": campaign.id,
            "dropped": auto_campaign.capacity_dropped_total,
        },
    )


async def ingest_edited_channel_post(
    session: AsyncSession, *, event: ChannelPostEvent
) -> AutoSourcePost | None:
    """Record an edit and immediately stop stale Starts.

    Anyone already started keeps the existing verification/expiry/settlement
    rules; the task is only cancelled when no live reservation remains.
    """
    connection = await lock_source_for_update(session, event.chat_id)
    if connection is None:
        return None
    observed_username = valid_public_username(event.chat_username)
    verified_username = verified_source_username(connection)
    if (
        observed_username is None
        or verified_username is None
        or observed_username.lower() != verified_username.lower()
    ):
        # An edit carrying a missing or changed channel username marks the
        # source stale and stops new work. Existing attempts remain settleable.
        await mark_source_username_stale(
            session,
            connection,
            observed_username=observed_username,
            update_id=event.update_id,
        )
    post_initial = (
        await session.execute(
            select(AutoSourcePost.id).where(
                AutoSourcePost.source_chat_id == event.chat_id,
                AutoSourcePost.source_message_id == event.message_id,
            )
        )
    ).scalar_one_or_none()
    if post_initial is None:
        # An edit for a post the bot never received cannot create a task.
        return None

    campaign_ids = list(
        (
            await session.execute(
                select(AutoCampaignWork.auto_campaign_id)
                .join(
                    AutoSourcePost,
                    AutoSourcePost.id == AutoCampaignWork.source_post_id,
                )
                .where(AutoSourcePost.id == post_initial)
                .distinct()
                .order_by(AutoCampaignWork.auto_campaign_id)
            )
        ).scalars()
    )
    auto_campaigns: list[AutoCampaign] = []
    if campaign_ids:
        auto_campaigns = list(
            (
                await session.execute(
                    select(AutoCampaign)
                    .where(AutoCampaign.id.in_(campaign_ids))
                    .order_by(AutoCampaign.id)
                    .with_for_update()
                )
            ).scalars()
        )

    post = (
        await session.execute(
            select(AutoSourcePost)
            .where(AutoSourcePost.id == post_initial)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if post.last_edit_update_id is not None and event.update_id <= post.last_edit_update_id:
        return post
    moment = datetime.now(UTC)
    post.revision += 1
    post.edited_at = moment
    post.last_edit_update_id = event.update_id
    if post.status in {AutoPostStatus.DISCOVERED, AutoPostStatus.SKIPPED}:
        post.status = AutoPostStatus.SKIPPED

    work_rows = list(
        (
            await session.execute(
                select(AutoCampaignWork)
                .where(AutoCampaignWork.source_post_id == post.id)
                .order_by(AutoCampaignWork.id)
                .with_for_update()
            )
        ).scalars()
    )
    campaign_ids_to_close: set[int] = set()
    for work in work_rows:
        if work.status in {AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING}:
            work.status = AutoWorkStatus.CANCELLED
            work.failure_code = "post_edited"
            work.terminal_at = moment
            work.lease_owner = None
            work.lease_expires_at = None
            continue
        if work.status is AutoWorkStatus.TASK_CREATED and work.task_id is not None:
            campaign_ids_to_close.add(work.auto_campaign_id)
    for auto_campaign in auto_campaigns:
        if auto_campaign.id not in campaign_ids_to_close:
            continue
        campaign = (
            await session.execute(
                select(Campaign)
                .where(Campaign.id == auto_campaign.campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if campaign is None:
            continue
        task = (
            await session.execute(
                select(Task)
                .where(
                    Task.source_post_id == post.id,
                    Task.campaign_id == campaign.id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if task is None or task.status in {
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
            TaskStatus.REJECTED,
        }:
            continue
        active = (
            await session.execute(
                select(func.count(TaskAttempt.id)).where(
                    TaskAttempt.task_id == task.id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
            )
        ).scalar_one()
        if active:
            # Already-started attempts remain eligible. New starts are blocked by
            # the post revision check in the Start path and catalogue.
            continue
        task.status = TaskStatus.CANCELLED
        task.pause_reason = None
        task.pause_detail = None
        task.closed_at = moment
        owner = await session.get(User, campaign.owner_id)
        if owner is not None:
            await enqueue_notification(
                session,
                event_type="auto_post.edited",
                template_key="notify.auto_post.edited",
                idempotency_key=f"auto_post_edited:{post.id}:{post.revision}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"campaign_id": campaign.id, "post_id": post.id},
            )
    await session.flush()
    return post


async def ingest_chat_shared(
    session: AsyncSession, *, bot_id: int, event: ChatSharedEvent
) -> AutoSourceConnection:
    return await AutoSourceService(session).consume_chat_shared(
        bot_id=bot_id,
        telegram_user_id=event.telegram_user_id,
        request_id=event.request_id,
        chat_id=event.chat_id,
        username=event.username,
        title=event.title,
        update_id=event.update_id,
    )


async def ingest_membership(session: AsyncSession, *, event: MembershipEvent) -> None:
    async def hook() -> None:
        await AutoSourceService(session).observe_membership(
            chat_id=event.chat_id,
            chat_type=event.chat_type,
            member_status=event.member_status,
            update_id=event.update_id,
            occurred_at=event.occurred_at,
        )

    update = BotAccessUpdate(
        chat_id=event.chat_id,
        chat_type=event.chat_type,
        title=event.chat_title,
        member_status=event.member_status,
        update_id=event.update_id,
        occurred_at=event.occurred_at,
    )
    await handle_bot_access_change(session, update, auto_source_hook=hook)


def parse_update(update: Any, update_id: int | None = None) -> tuple[str, Any] | None:
    """Convert an aiogram update into the primitive event used by ingestion."""
    kind = update_type_of(update)
    if kind is None:
        return None
    resolved_update_id = int(update_id if update_id is not None else update.update_id)
    if kind in {"channel_post", "edited_channel_post"}:
        post = getattr(update, kind)
        chat = post.chat
        return kind, ChannelPostEvent(
            chat_id=int(chat.id),
            message_id=int(post.message_id),
            chat_username=chat.username,
            chat_title=chat.title,
            occurred_at=post.date,
            update_id=resolved_update_id,
        )
    if kind == "chat_shared":
        message = update.message
        shared = message.chat_shared
        user_id = message.from_user.id if message.from_user is not None else 0
        return kind, ChatSharedEvent(
            telegram_user_id=int(user_id),
            request_id=int(shared.request_id),
            chat_id=int(shared.chat_id),
            username=shared.username,
            title=shared.title,
            update_id=resolved_update_id,
        )
    event = update.my_chat_member
    return kind, MembershipEvent(
        chat_id=int(event.chat.id),
        chat_type=str(event.chat.type),
        chat_title=event.chat.title,
        member_status=str(event.new_chat_member.status),
        update_id=resolved_update_id,
        occurred_at=event.date,
    )
