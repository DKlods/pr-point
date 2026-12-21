"""Owner-verified public channel connections for Phase 12 auto campaigns.

A connection is authenticated through an owner-pressed
``KeyboardButtonRequestChat`` button and the resulting ``ChatShared`` update.
Receiving channel posts only requires the bot to be a member of the channel, so
this service deliberately does not reuse the administrator-only ``ManagedChat``
semantics used by mandatory subscriptions and reaction tasks.

The service is intentionally fail-closed:

* only public channels with a username are accepted (links require one);
* only the owner who asked for the selection may consume the request;
* a request is single-use and short lived;
* a later ``left``/``kicked`` update can never be overwritten by a stale
  ``ChatShared``;
* restoring membership is observational and never re-enables ingestion or
  resumes a paused campaign.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    AutoSourceStatus,
    AutoWorkStatus,
    CampaignStatus,
    PauseReason,
    TaskStatus,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourceRequest,
    Campaign,
    Task,
)
from pr_point.infrastructure.db.models.identity import User

logger = logging.getLogger(__name__)

REQUEST_TTL_SECONDS = 15 * 60
MAX_TITLE_LENGTH = 128
PUBLIC_USERNAME_ALLOWED = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
)
LEFT_STATUSES = frozenset({"left", "kicked"})


class AutoSourceError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class SourceView:
    connection_id: int
    telegram_chat_id: int
    username: str
    title: str | None
    status: AutoSourceStatus
    ingestion_enabled: bool
    bot_is_member: bool
    bot_member_status: str
    verified_username: str | None = None
    username_verified_at: datetime | None = None
    username_stale: bool = False


def valid_public_username(username: str | None) -> str | None:
    value = (username or "").strip().lstrip("@")
    if not 4 <= len(value) <= 32:
        return None
    if any(char not in PUBLIC_USERNAME_ALLOWED for char in value):
        return None
    return value


def verified_source_username(connection: AutoSourceConnection) -> str | None:
    """Return the owner-verified username snapshot for a source.

    There is deliberately no fallback to the displayed ``username`` column:
    rows created before the snapshot column existed were backfilled by the
    migration, and a missing snapshot must fail closed until the owner
    explicitly re-verifies the canonical chat id.
    """
    return valid_public_username(connection.verified_username)


def source_username_is_safe(
    connection: AutoSourceConnection, *, task_username: str | None = None
) -> bool:
    """True when the source identity is verified and matches a task snapshot.

    ``task_username`` is the username embedded in an already-created task URL.
    A renamed source makes the old snapshot unsafe even after re-verification,
    so old task URLs are never rendered or started again.
    """
    verified = verified_source_username(connection)
    if verified is None or connection.username_stale:
        return False
    stored = valid_public_username(connection.username)
    if stored is None or stored.lower() != verified.lower():
        return False
    if task_username is not None:
        snapshot = valid_public_username(task_username)
        if snapshot is None or snapshot.lower() != verified.lower():
            return False
    return True


def source_view_username_is_safe(view: SourceView) -> bool:
    """Apply the same verified-snapshot rule to an owner-facing view."""
    verified = valid_public_username(view.verified_username)
    stored = valid_public_username(view.username)
    return bool(
        not view.username_stale
        and verified is not None
        and stored is not None
        and stored.lower() == verified.lower()
    )


def _source_view(connection: AutoSourceConnection) -> SourceView:
    return SourceView(
        connection_id=connection.id,
        telegram_chat_id=connection.telegram_chat_id,
        username=connection.username,
        title=connection.title,
        status=connection.status,
        ingestion_enabled=connection.ingestion_enabled,
        bot_is_member=connection.bot_is_member,
        bot_member_status=connection.bot_member_status,
        verified_username=verified_source_username(connection),
        username_verified_at=connection.username_verified_at,
        username_stale=connection.username_stale,
    )


async def mark_source_username_stale(
    session: AsyncSession,
    connection: AutoSourceConnection,
    *,
    observed_username: str | None,
    update_id: int,
    moment: datetime | None = None,
) -> bool:
    """Fail closed when an observed channel username is missing or changed.

    The caller must already hold the source row lock (the first auto tier). The
    transition happens once per stale period: ingestion is disabled, every
    active auto campaign is deactivated with an epoch bump, pending work is
    invalidated, and active campaigns are paused. Already-started attempts are
    intentionally left untouched so they can still settle or expire normally.
    Old task URL snapshots are never rewritten. The owner notification key uses
    the canonical source connection and Telegram update identity, so retries of
    the same update stay idempotent while distinct updates never collide merely
    by occurring in the same second.
    """
    if connection.username_stale:
        return False
    when = moment or datetime.now(UTC)
    connection.username_stale = True
    connection.ingestion_enabled = False

    auto_campaigns = list(
        (
            await session.execute(
                select(AutoCampaign)
                .where(AutoCampaign.source_connection_id == connection.id)
                .order_by(AutoCampaign.id)
                .with_for_update()
            )
        ).scalars()
    )
    for auto_campaign in auto_campaigns:
        if auto_campaign.is_active:
            auto_campaign.is_active = False
            auto_campaign.queue_epoch += 1

    if auto_campaigns:
        ids = [campaign.id for campaign in auto_campaigns]
        work_rows = list(
            (
                await session.execute(
                    select(AutoCampaignWork)
                    .where(
                        AutoCampaignWork.auto_campaign_id.in_(ids),
                        AutoCampaignWork.status.in_(
                            [AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING]
                        ),
                    )
                    .order_by(AutoCampaignWork.id)
                    .with_for_update()
                )
            ).scalars()
        )
        for work in work_rows:
            work.status = AutoWorkStatus.CANCELLED
            work.failure_code = "username_stale"
            work.terminal_at = when
            work.lease_owner = None
            work.lease_expires_at = None

    for auto_campaign in auto_campaigns:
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
        if campaign.status is CampaignStatus.ACTIVE:
            campaign.status = CampaignStatus.PAUSED
            campaign.pause_reason = PauseReason.TARGET_UNAVAILABLE
            campaign.pause_detail = "username_stale"
            campaign.draining_started_at = None
            tasks = list(
                (
                    await session.execute(
                        select(Task)
                        .where(
                            Task.campaign_id == campaign.id,
                            Task.status == TaskStatus.ACTIVE,
                        )
                        .order_by(Task.id)
                        .with_for_update()
                    )
                ).scalars()
            )
            for task in tasks:
                task.status = TaskStatus.PAUSED
                task.pause_reason = PauseReason.TARGET_UNAVAILABLE
                task.pause_detail = "username_stale"

    owner = await session.get(User, connection.owner_id)
    if owner is not None:
        await enqueue_notification(
            session,
            event_type="auto_source.username_changed",
            template_key="notify.auto_source.username_changed",
            idempotency_key=(f"auto_source_username_stale:{connection.id}:{update_id}"),
            locale=owner.locale,
            recipient_user_id=owner.id,
            telegram_chat_id=owner.telegram_id,
            params={
                "username": observed_username or "",
                "chat_id": connection.telegram_chat_id,
            },
        )
    await session.flush()
    logger.warning(
        "auto_source.username_stale chat_id=%s observed=%s",
        connection.telegram_chat_id,
        observed_username,
    )
    return True


class AutoSourceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ---------------------------------------------------------------- requests

    async def create_request(
        self,
        *,
        owner_id: int,
        telegram_user_id: int,
        bot_id: int,
        now: datetime | None = None,
    ) -> AutoSourceRequest:
        owner = await self.session.get(User, owner_id)
        if owner is None or owner.telegram_id != telegram_user_id:
            raise AutoSourceError("owner_mismatch")
        issued = now or datetime.now(UTC)
        request = AutoSourceRequest(
            request_id=secrets.randbelow(2**31 - 1) + 1,
            bot_id=bot_id,
            owner_id=owner_id,
            requested_by_telegram_id=telegram_user_id,
            request_chat_is_created=True,
            request_bot_is_member=True,
            request_chat_is_channel=True,
            issued_at=issued,
            expires_at=issued + timedelta(seconds=REQUEST_TTL_SECONDS),
        )
        self.session.add(request)
        await self.session.flush()
        return request

    async def consume_chat_shared(
        self,
        *,
        bot_id: int,
        telegram_user_id: int,
        request_id: int,
        chat_id: int,
        username: str | None,
        title: str | None,
        update_id: int | None = None,
        now: datetime | None = None,
    ) -> AutoSourceConnection:
        """Authenticate a ``ChatShared`` selection exactly once.

        The request row is claimed with ``FOR UPDATE``; a duplicate delivery of
        the same update is rejected by the inbox before this method. A selection
        that arrives after a newer membership loss is stale and is rejected
        instead of silently resurrecting ingestion.
        """
        moment = now or datetime.now(UTC)
        request = (
            await self.session.execute(
                select(AutoSourceRequest)
                .where(
                    AutoSourceRequest.bot_id == bot_id,
                    AutoSourceRequest.request_id == request_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if request is None:
            raise AutoSourceError("request_not_found")
        if request.requested_by_telegram_id != telegram_user_id:
            raise AutoSourceError("request_not_owned")
        if request.consumed_at is not None:
            raise AutoSourceError("request_already_used")
        if request.expires_at <= moment:
            raise AutoSourceError("request_expired")

        clean_username = valid_public_username(username)
        if clean_username is None:
            raise AutoSourceError("source_not_public")
        if chat_id >= 0:
            raise AutoSourceError("source_not_channel")
        if title is not None and len(title) > MAX_TITLE_LENGTH:
            title = title[:MAX_TITLE_LENGTH]

        connection = (
            await self.session.execute(
                select(AutoSourceConnection)
                .where(AutoSourceConnection.telegram_chat_id == chat_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

        if connection is not None:
            if connection.owner_id != request.owner_id:
                raise AutoSourceError("source_already_connected")
            if connection.status is AutoSourceStatus.DISABLED:
                raise AutoSourceError("source_disabled")
            # A membership loss observed after the button was pressed wins over
            # the stale selection. The owner must reconnect explicitly.
            if (
                connection.last_membership_update_id is not None
                and update_id is not None
                and connection.last_membership_update_id > update_id
            ):
                raise AutoSourceError("selection_stale")
            if (
                not connection.bot_is_member
                and connection.membership_observed_at is not None
                and connection.membership_observed_at > request.issued_at
            ):
                raise AutoSourceError("selection_stale")
            was_stale = connection.username_stale
            # A ChatShared selection carries both the canonical chat id and the
            # current public username from Telegram. It is the explicit owner
            # re-verification gate: the snapshot is only replaced after the
            # owner selects the same canonical chat id again.
            connection.username = clean_username
            connection.verified_username = clean_username
            connection.username_verified_at = moment
            connection.username_stale = False
            connection.title = title or connection.title
            connection.status = AutoSourceStatus.ACTIVE
            connection.ingestion_enabled = True
            connection.bot_is_member = True
            connection.bot_member_status = "member"
            connection.membership_observed_at = moment
            connection.last_membership_update_id = update_id
            if was_stale:
                owner = await self.session.get(User, connection.owner_id)
                if owner is not None:
                    await enqueue_notification(
                        self.session,
                        event_type="auto_source.reverified",
                        template_key="notify.auto_source.reverified",
                        idempotency_key=(f"auto_source_reverified:{connection.id}:{request.id}"),
                        locale=owner.locale,
                        recipient_user_id=owner.id,
                        telegram_chat_id=owner.telegram_id,
                        params={"username": clean_username, "chat_id": chat_id},
                    )
        else:
            connection = AutoSourceConnection(
                owner_id=request.owner_id,
                telegram_chat_id=chat_id,
                username=clean_username,
                verified_username=clean_username,
                username_verified_at=moment,
                username_stale=False,
                title=title,
                status=AutoSourceStatus.ACTIVE,
                ingestion_enabled=True,
                bot_member_status="member",
                bot_is_member=True,
                membership_observed_at=moment,
                last_membership_update_id=update_id,
            )
            self.session.add(connection)
            await self.session.flush()

        request.consumed_at = moment
        request.selected_chat_id = chat_id
        request.connection_id = connection.id

        owner = await self.session.get(User, request.owner_id)
        if owner is not None:
            await enqueue_notification(
                self.session,
                event_type="auto_source.connected",
                template_key="notify.auto_source.connected",
                idempotency_key=f"auto_source_connected:{connection.id}:{request.id}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"username": clean_username, "chat_id": chat_id},
            )
        await self.session.flush()
        logger.info("auto_source.connected owner_id=%s chat_id=%s", request.owner_id, chat_id)
        return connection

    # -------------------------------------------------------------- membership

    async def observe_membership(
        self,
        *,
        chat_id: int,
        chat_type: str,
        member_status: str,
        update_id: int,
        occurred_at: datetime | None = None,
    ) -> SourceView | None:
        """Record the bot's own membership change for a connected source.

        Membership loss disables ingestion immediately, deactivates the active
        auto campaign, invalidates pending work and pauses the campaign. A later
        restore only updates observations; it never re-enables ingestion and
        never resumes a campaign.
        """
        if chat_type != "channel":
            return None
        moment = occurred_at or datetime.now(UTC)
        initial = (
            await self.session.execute(
                select(AutoSourceConnection).where(AutoSourceConnection.telegram_chat_id == chat_id)
            )
        ).scalar_one_or_none()
        if initial is None:
            return None
        connection = (
            await self.session.execute(
                select(AutoSourceConnection)
                .where(AutoSourceConnection.id == initial.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if (
            connection.last_membership_update_id is not None
            and update_id < connection.last_membership_update_id
        ):
            # Out-of-order membership update: keep the newer observation.
            return _source_view(connection)

        connection.bot_member_status = member_status
        connection.bot_is_member = member_status not in LEFT_STATUSES
        connection.last_membership_update_id = update_id
        connection.membership_observed_at = moment

        auto_campaigns = list(
            (
                await self.session.execute(
                    select(AutoCampaign)
                    .where(AutoCampaign.source_connection_id == connection.id)
                    .order_by(AutoCampaign.id)
                    .with_for_update()
                )
            ).scalars()
        )
        if member_status in LEFT_STATUSES:
            connection.ingestion_enabled = False
            for auto_campaign in auto_campaigns:
                if auto_campaign.is_active:
                    auto_campaign.is_active = False
                    auto_campaign.queue_epoch += 1
            await self._invalidate_work(auto_campaigns, moment)
            await self._pause_campaigns(auto_campaigns, member_status, moment)
            logger.warning(
                "auto_source.membership_lost chat_id=%s status=%s",
                chat_id,
                member_status,
            )
        else:
            # Observation only. Ingestion stays off after a loss until the owner
            # re-selects the channel; a campaign stays paused until Resume.
            logger.info(
                "auto_source.membership_observed chat_id=%s status=%s",
                chat_id,
                member_status,
            )

        await self.session.flush()
        return _source_view(connection)

    async def _invalidate_work(self, auto_campaigns: list[AutoCampaign], moment: datetime) -> None:
        if not auto_campaigns:
            return
        ids = [campaign.id for campaign in auto_campaigns]
        rows = list(
            (
                await self.session.execute(
                    select(AutoCampaignWork)
                    .where(
                        AutoCampaignWork.auto_campaign_id.in_(ids),
                        AutoCampaignWork.status.in_(
                            [AutoWorkStatus.PENDING, AutoWorkStatus.PROCESSING]
                        ),
                    )
                    .order_by(AutoCampaignWork.id)
                    .with_for_update()
                )
            ).scalars()
        )
        for work in rows:
            work.status = AutoWorkStatus.CANCELLED
            work.failure_code = "source_unavailable"
            work.terminal_at = moment
            work.lease_owner = None
            work.lease_expires_at = None

    async def _pause_campaigns(
        self, auto_campaigns: list[AutoCampaign], member_status: str, moment: datetime
    ) -> None:
        for auto_campaign in auto_campaigns:
            campaign = (
                await self.session.execute(
                    select(Campaign)
                    .where(Campaign.id == auto_campaign.campaign_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if campaign is None:
                continue
            if campaign.status in {
                CampaignStatus.CANCELLED,
                CampaignStatus.COMPLETED,
                CampaignStatus.EXPIRED,
                CampaignStatus.REJECTED,
            }:
                continue
            campaign.status = CampaignStatus.PAUSED
            campaign.pause_reason = PauseReason.TARGET_UNAVAILABLE
            campaign.pause_detail = member_status
            campaign.draining_started_at = None
            tasks = list(
                (
                    await self.session.execute(
                        select(Task)
                        .where(
                            Task.campaign_id == campaign.id,
                            Task.status == TaskStatus.ACTIVE,
                        )
                        .order_by(Task.id)
                        .with_for_update()
                    )
                ).scalars()
            )
            for task in tasks:
                task.status = TaskStatus.PAUSED
                task.pause_reason = PauseReason.TARGET_UNAVAILABLE
                task.pause_detail = member_status
            owner = await self.session.get(User, campaign.owner_id)
            if owner is not None:
                await enqueue_notification(
                    self.session,
                    event_type="auto_source.unavailable",
                    template_key="notify.auto_source.unavailable",
                    idempotency_key=(f"auto_source_unavailable:{campaign.id}:{member_status}"),
                    locale=owner.locale,
                    recipient_user_id=owner.id,
                    telegram_chat_id=owner.telegram_id,
                    params={"campaign_id": campaign.id, "status": member_status},
                )
            _ = moment

    # ------------------------------------------------------------------ owner

    async def disable(self, owner_id: int, connection_id: int) -> SourceView:
        connection = (
            await self.session.execute(
                select(AutoSourceConnection)
                .where(AutoSourceConnection.id == connection_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if connection is None or connection.owner_id != owner_id:
            raise AutoSourceError("source_not_found")
        moment = datetime.now(UTC)
        connection.status = AutoSourceStatus.DISABLED
        connection.ingestion_enabled = False
        connection.disabled_at = moment
        auto_campaigns = list(
            (
                await self.session.execute(
                    select(AutoCampaign)
                    .where(AutoCampaign.source_connection_id == connection.id)
                    .order_by(AutoCampaign.id)
                    .with_for_update()
                )
            ).scalars()
        )
        for auto_campaign in auto_campaigns:
            if auto_campaign.is_active:
                auto_campaign.is_active = False
                auto_campaign.queue_epoch += 1
        await self._invalidate_work(auto_campaigns, moment)
        await self.session.flush()
        return _source_view(connection)

    async def list_sources(self, owner_id: int) -> tuple[SourceView, ...]:
        rows = list(
            (
                await self.session.execute(
                    select(AutoSourceConnection)
                    .where(AutoSourceConnection.owner_id == owner_id)
                    .order_by(AutoSourceConnection.id)
                )
            ).scalars()
        )
        return tuple(_source_view(row) for row in rows)

    async def get_source(self, owner_id: int, connection_id: int) -> SourceView:
        connection = await self.session.get(AutoSourceConnection, connection_id)
        if connection is None or connection.owner_id != owner_id:
            raise AutoSourceError("source_not_found")
        return _source_view(connection)


async def lock_source_for_update(
    session: AsyncSession, chat_id: int
) -> AutoSourceConnection | None:
    """Lock a source connection in the global order's first auto tier.

    Callers must not already hold a later-tier lock. Discovery is non-locking.
    """
    initial = (
        await session.execute(
            select(AutoSourceConnection.id).where(AutoSourceConnection.telegram_chat_id == chat_id)
        )
    ).scalar_one_or_none()
    if initial is None:
        return None
    return (
        await session.execute(
            select(AutoSourceConnection)
            .where(AutoSourceConnection.id == initial)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
