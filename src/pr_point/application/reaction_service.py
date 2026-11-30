"""Automatic ``reaction`` verification from personal ``message_reaction`` updates.

Only a personal update with a real ``user`` can prove that a specific Telegram
account reacted. Anonymous updates (``actor_chat``) and aggregate
``message_reaction_count`` updates are ignored. Settlement is delegated to the
shared idempotent settlement service, so duplicate or out-of-order updates are
harmless.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import ACTIVE_ATTEMPT_STATUSES, post_message_id
from pr_point.application.reactions import (
    ReactionConfigError,
    normalize_reactions,
    requirement_from_config,
)
from pr_point.application.settlement import SettlementError, SettlementService
from pr_point.domain.enums import CampaignStatus, TaskStatus, TaskType, VerifierMode
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReactionEvent:
    chat_id: int
    message_id: int
    user_id: int | None
    actor_chat_id: int | None
    old_reactions: tuple[str, ...] = ()
    new_reactions: tuple[str, ...] = ()
    occurred_at: object | None = None

    @classmethod
    def from_aiogram(cls, update: object) -> ReactionEvent:
        chat = getattr(update, "chat", None)
        user = getattr(update, "user", None)
        actor_chat = getattr(update, "actor_chat", None)
        return cls(
            chat_id=int(getattr(chat, "id", 0) or 0),
            message_id=int(getattr(update, "message_id", 0) or 0),
            user_id=int(getattr(user, "id", 0) or 0) or None,
            actor_chat_id=int(getattr(actor_chat, "id", 0) or 0) or None,
            old_reactions=normalize_reactions(getattr(update, "old_reaction", None)),
            new_reactions=normalize_reactions(getattr(update, "new_reaction", None)),
            occurred_at=getattr(update, "date", None),
        )


@dataclass(frozen=True, slots=True)
class ReactionHandleResult:
    status: str
    matched_task_ids: tuple[int, ...] = ()
    settled_attempt_ids: tuple[int, ...] = ()
    duplicate_attempt_ids: tuple[int, ...] = ()
    detail: str | None = None

    @property
    def settled(self) -> bool:
        return bool(self.settled_attempt_ids)


@dataclass(slots=True)
class ReactionService:
    session: AsyncSession
    clock: Clock = field(default_factory=DatabaseClock)

    async def handle(self, event: ReactionEvent) -> ReactionHandleResult:
        if not event.chat_id or not event.message_id:
            return ReactionHandleResult(status="ignored_malformed")
        if event.user_id is None:
            return ReactionHandleResult(status="ignored_anonymous")
        if event.actor_chat_id is not None:
            return ReactionHandleResult(status="ignored_anonymous")
        if not event.new_reactions:
            # The reaction was removed. Never settle from an empty new set even
            # if the old set contained the required reaction.
            return ReactionHandleResult(status="ignored_removed")

        target_chat = func.coalesce(Task.target_chat_id, Campaign.target_chat_id)
        rows = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(
                    Task.task_type == TaskType.REACTION,
                    Task.status == TaskStatus.ACTIVE,
                    Task.verifier_mode == VerifierMode.AUTOMATIC,
                    Campaign.status.in_([CampaignStatus.ACTIVE, CampaignStatus.DRAINING]),
                    target_chat == event.chat_id,
                )
            )
        ).all()
        if not rows:
            return ReactionHandleResult(status="ignored_no_task")

        matched_task_ids: list[int] = []
        settled: list[int] = []
        duplicates: list[int] = []
        for task, campaign in rows:
            target_message_id = (
                task.target_message_id
                or campaign.target_message_id
                or post_message_id(campaign.target_url)
            )
            if target_message_id != event.message_id:
                continue
            try:
                requirement = requirement_from_config(task.verifier_config)
            except ReactionConfigError:
                logger.warning("reaction.task_config_invalid task_id=%s", task.id)
                continue
            if not requirement.matches(event.new_reactions):
                continue
            matched_task_ids.append(task.id)
            attempt = (
                await self.session.execute(
                    select(TaskAttempt)
                    .join(User, User.id == TaskAttempt.user_id)
                    .where(
                        TaskAttempt.task_id == task.id,
                        User.telegram_id == event.user_id,
                        TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                    )
                    .order_by(TaskAttempt.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if attempt is None:
                continue
            try:
                outcome = await SettlementService(self.session, clock=self.clock).settle_attempt(
                    attempt.id,
                    user_id=attempt.user_id,
                    verifier_result={
                        "result": "pass",
                        "method": "message_reaction",
                        "reactions": list(event.new_reactions),
                        "previous_reactions": list(event.old_reactions),
                        "task_id": task.id,
                    },
                )
            except SettlementError as exc:
                logger.info(
                    "reaction.settle_refused task_id=%s attempt_id=%s code=%s",
                    task.id,
                    attempt.id,
                    exc.code,
                )
                continue
            if outcome.duplicate:
                duplicates.append(attempt.id)
            elif not outcome.released and not outcome.expired:
                settled.append(attempt.id)

        if not matched_task_ids:
            return ReactionHandleResult(status="ignored_reaction_mismatch")
        if not settled and not duplicates:
            return ReactionHandleResult(
                status="matched_without_active_attempt",
                matched_task_ids=tuple(matched_task_ids),
            )
        return ReactionHandleResult(
            status="settled" if settled else "duplicate",
            matched_task_ids=tuple(matched_task_ids),
            settled_attempt_ids=tuple(settled),
            duplicate_attempt_ids=tuple(duplicates),
        )


__all__ = ["ReactionEvent", "ReactionHandleResult", "ReactionService"]
