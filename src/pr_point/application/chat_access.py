"""Bot permission-loss handling for channel/group targets.

A later ``my_chat_member`` update that restores administrator rights updates
access metadata but never resumes a paused campaign automatically.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.mandatory_subscriptions import (
    notify_managed_chat_access_change,
)
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    CampaignStatus,
    ManagedChatAccessState,
    PauseReason,
    TaskStatus,
)
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.mandatory import ManagedChat
from pr_point.infrastructure.telegram import ADMIN_STATUSES

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BotAccessUpdate:
    chat_id: int
    chat_type: str
    title: str | None
    member_status: str
    update_id: int
    occurred_at: datetime

    @property
    def access_ok(self) -> bool:
        return self.member_status in ADMIN_STATUSES


@dataclass(frozen=True, slots=True)
class BotAccessSummary:
    access_ok: bool
    campaigns_paused: int
    tasks_paused: int


def access_state_for(member_status: str) -> ManagedChatAccessState:
    if member_status in ADMIN_STATUSES:
        return ManagedChatAccessState.OK
    if member_status in {"kicked", "left"}:
        return ManagedChatAccessState.KICKED
    if member_status == "restricted":
        return ManagedChatAccessState.MISSING_RIGHTS
    if member_status == "member":
        return ManagedChatAccessState.MISSING_RIGHTS
    return ManagedChatAccessState.UNKNOWN


async def handle_bot_access_change(
    session: AsyncSession,
    update: BotAccessUpdate,
    *,
    auto_source_hook: Callable[[], Awaitable[None]] | None = None,
) -> BotAccessSummary:
    now = update.occurred_at or datetime.now(UTC)
    state = access_state_for(update.member_status)
    managed_chats = list(
        (
            await session.execute(
                select(ManagedChat)
                .where(ManagedChat.telegram_chat_id == update.chat_id)
                .with_for_update()
            )
        ).scalars()
    )
    previous_status = {chat.id: chat.bot_member_status for chat in managed_chats}
    for chat in managed_chats:
        if chat.removed_at is not None:
            # An owner removed this chat. Membership events must not rewrite
            # or resurrect it; only an explicit re-add can do that.
            continue
        chat.bot_member_status = update.member_status
        chat.last_checked_at = now
        if update.access_ok:
            if chat.access_state is ManagedChatAccessState.OK:
                # Already active and observed healthy again.
                continue
            # Restoration is an observation, not a successful access check.
            # Keep the resource blocked and require Check access + Resume.
            chat.can_check_members = False
        else:
            chat.can_check_members = False
            if chat.access_state is not ManagedChatAccessState.PAUSED:
                chat.access_state = state

    for chat in managed_chats:
        if chat.removed_at is not None:
            continue
        if previous_status.get(chat.id) == update.member_status:
            continue
        await notify_managed_chat_access_change(
            session,
            managed_chat=chat,
            member_status=update.member_status,
            update_id=update.update_id,
            occurred_at=now,
        )

    if auto_source_hook is not None:
        # Auto-source rows are locked between ManagedChat and Campaign tiers so
        # the global lock order (ManagedChat -> AutoSourceConnection ->
        # AutoCampaign -> work -> Campaign -> Task) is preserved.
        await auto_source_hook()

    if update.access_ok:
        await session.flush()
        logger.info(
            "campaign.bot_access_restored chat_id=%s status=%s managed_chats=%s",
            update.chat_id,
            update.member_status,
            len(managed_chats),
        )
        # Deliberately no auto-resume: an owner action and a fresh verification
        # are required after access is restored.
        return BotAccessSummary(access_ok=True, campaigns_paused=0, tasks_paused=0)

    campaigns = list(
        (
            await session.execute(
                select(Campaign)
                .where(
                    Campaign.target_chat_id == update.chat_id,
                    Campaign.status.in_([CampaignStatus.ACTIVE, CampaignStatus.DRAINING]),
                    # Auto campaigns are paused by the auto-source hook with the
                    # membership (not administrator) semantics.
                    Campaign.auto_enabled.is_(False),
                )
                .with_for_update()
            )
        ).scalars()
    )
    tasks_paused = 0
    for campaign in campaigns:
        campaign.status = CampaignStatus.PAUSED
        campaign.pause_reason = PauseReason.BOT_LOST_ADMIN
        campaign.pause_detail = update.member_status
        campaign.draining_started_at = None
        tasks = list(
            (
                await session.execute(
                    select(Task)
                    .where(
                        Task.campaign_id == campaign.id,
                        Task.status == TaskStatus.ACTIVE,
                    )
                    .with_for_update()
                )
            ).scalars()
        )
        for task in tasks:
            task.status = TaskStatus.PAUSED
            task.pause_reason = PauseReason.BOT_LOST_ADMIN
            task.pause_detail = update.member_status
        tasks_paused += len(tasks)

        owner = await session.get(User, campaign.owner_id)
        if owner is not None:
            await enqueue_notification(
                session,
                event_type="campaign.bot_lost_admin",
                template_key="notify.bot_lost_admin",
                idempotency_key=(
                    f"bot_lost_admin:{update.chat_id}:{update.update_id}:{campaign.id}"
                ),
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"campaign_id": campaign.id, "chat_id": update.chat_id},
            )
        await _ensure_managed_chat(session, campaign.owner_id, update, state, now)

    await session.flush()
    logger.warning(
        "campaign.bot_access_lost chat_id=%s status=%s campaigns_paused=%s tasks_paused=%s",
        update.chat_id,
        update.member_status,
        len(campaigns),
        tasks_paused,
    )
    return BotAccessSummary(
        access_ok=False,
        campaigns_paused=len(campaigns),
        tasks_paused=tasks_paused,
    )


async def _ensure_managed_chat(
    session: AsyncSession,
    owner_id: int,
    update: BotAccessUpdate,
    state: ManagedChatAccessState,
    now: datetime,
) -> None:
    existing = (
        await session.execute(
            select(ManagedChat)
            .where(
                ManagedChat.owner_id == owner_id,
                ManagedChat.telegram_chat_id == update.chat_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(
            ManagedChat(
                owner_id=owner_id,
                telegram_chat_id=update.chat_id,
                chat_type=update.chat_type,
                title=update.title,
                bot_member_status=update.member_status,
                can_check_members=update.access_ok,
                access_state=state,
                last_checked_at=now,
            )
        )
