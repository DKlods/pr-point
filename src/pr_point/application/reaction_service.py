"""Automatic ``reaction`` verification from personal ``message_reaction`` updates.

Only a personal update with a real ``user`` can prove that a specific Telegram
account reacted. Anonymous updates (``actor_chat``) and aggregate
``message_reaction_count`` updates are ignored. Settlement is delegated to the
shared idempotent settlement service; freshness and ordering are enforced here
before an attempt can reach it.

Two independent safeguards decide whether an event may be credited:

* freshness — the Telegram event time must not precede the persisted attempt's
  ``started_at`` (see :func:`_event_is_fresh`);
* ordering — a durable per-attempt ``last_update_id`` is recorded for every
  accepted, removed, or mismatched event while an attempt is active. A later
  event with a lower or equal ``Update.update_id`` can never settle.

Both checks fail closed when the update is missing a usable timestamp or id.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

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

# Small, bounded state stored in ``task_attempts.verifier_payload["reaction"]``.
# No migration is needed because the column is an existing JSONB document.
REACTION_STATE_KEY = "reaction"

OUTCOME_MATCHED = "matched"
OUTCOME_REMOVED = "removed"
OUTCOME_MISMATCH = "mismatch"


def _coerce_moment(value: object) -> datetime | None:
    """Return a timezone-aware instant or ``None``.

    Telegram ``MessageReactionUpdated.date`` is a Unix timestamp, so aiogram
    always supplies a timezone-aware UTC ``datetime`` with whole-second
    precision. A naive or non-datetime value is invalid and must not settle.
    """
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return None
    return value.astimezone(UTC)


def _event_is_fresh(event_at: datetime, started_at: datetime) -> bool:
    """Compare a whole-second Telegram timestamp with ``started_at``.

    ``started_at`` comes from PostgreSQL ``clock_timestamp()`` and has
    microsecond precision, while Telegram reports whole seconds. Comparing the
    raw values would reject a reaction that arrived in the same second as Start
    simply because the sub-second part was truncated. The documented policy is
    therefore: an event is fresh when its second is greater than or equal to the
    second in which the attempt started. The unavoidable ambiguity is bounded
    to one second and is additionally constrained by the monotonic
    ``update_id`` ordering state.
    """
    if started_at.tzinfo is None:
        return False
    started = started_at.astimezone(UTC)
    return event_at >= started.replace(microsecond=0)


def _reaction_state(attempt: TaskAttempt) -> dict[str, object]:
    payload = attempt.verifier_payload
    state = payload.get(REACTION_STATE_KEY) if isinstance(payload, dict) else None
    return dict(state) if isinstance(state, dict) else {}


def _valid_update_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _is_ordered(update_id: int, state: dict[str, object]) -> bool:
    last = _valid_update_id(state.get("last_update_id"))
    return last is None or update_id > last


def _record_state(
    attempt: TaskAttempt,
    *,
    update_id: int,
    event_at: datetime,
    outcome: str,
) -> None:
    """Persist the ordering watermark before any early return.

    Removing or changing to a non-matching reaction must also advance the
    watermark; otherwise an older matching event replayed afterwards could still
    settle. Only a bounded summary is stored, never the full payload.
    """
    payload = dict(attempt.verifier_payload or {})
    raw_state = payload.get(REACTION_STATE_KEY)
    state = dict(raw_state) if isinstance(raw_state, dict) else {}
    state.update(
        {
            "last_update_id": update_id,
            "last_event_at": event_at.isoformat(),
            "last_outcome": outcome,
        }
    )
    payload[REACTION_STATE_KEY] = state
    attempt.verifier_payload = payload


@dataclass(frozen=True, slots=True)
class ReactionEvent:
    chat_id: int
    message_id: int
    user_id: int | None
    actor_chat_id: int | None
    old_reactions: tuple[str, ...] = ()
    new_reactions: tuple[str, ...] = ()
    occurred_at: datetime | None = None
    update_id: int | None = None

    @classmethod
    def from_aiogram(cls, update: object, *, update_id: int | None = None) -> ReactionEvent:
        """Normalize a ``MessageReactionUpdated`` and its envelope ``Update``."""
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
            occurred_at=_coerce_moment(getattr(update, "date", None)),
            update_id=_valid_update_id(update_id),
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

        event_at = _coerce_moment(event.occurred_at)
        update_id = _valid_update_id(event.update_id)
        if event_at is None or update_id is None:
            # Fail closed: without a trustworthy event time and ordering id the
            # reaction can neither be proven fresh nor ordered.
            return ReactionHandleResult(status="ignored_unverifiable_event")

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
            return ReactionHandleResult(
                status="ignored_removed" if not event.new_reactions else "ignored_no_task"
            )

        matched_task_ids: list[int] = []
        settled: list[int] = []
        duplicates: list[int] = []
        out_of_order: list[int] = []
        stale: list[int] = []

        for task, campaign in rows:
            target_message_id = (
                task.target_message_id
                or campaign.target_message_id
                or post_message_id(campaign.target_url)
            )
            if target_message_id != event.message_id:
                continue

            attempt = await self._lock_attempt(task.id, event.user_id)
            if attempt is None:
                continue

            if not _event_is_fresh(event_at, attempt.started_at):
                stale.append(attempt.id)
                continue

            state = _reaction_state(attempt)
            if not _is_ordered(update_id, state):
                out_of_order.append(attempt.id)
                continue

            if not event.new_reactions:
                _record_state(
                    attempt,
                    update_id=update_id,
                    event_at=event_at,
                    outcome=OUTCOME_REMOVED,
                )
                await self.session.flush()
                continue

            try:
                requirement = requirement_from_config(task.verifier_config)
            except ReactionConfigError:
                logger.warning("reaction.task_config_invalid task_id=%s", task.id)
                continue

            if not requirement.matches(event.new_reactions):
                _record_state(
                    attempt,
                    update_id=update_id,
                    event_at=event_at,
                    outcome=OUTCOME_MISMATCH,
                )
                await self.session.flush()
                continue

            _record_state(
                attempt,
                update_id=update_id,
                event_at=event_at,
                outcome=OUTCOME_MATCHED,
            )
            # Flush before settlement: settle_attempt re-selects the locked row
            # with populate_existing, which would otherwise discard this
            # unflushed watermark from the identity map.
            await self.session.flush()
            matched_task_ids.append(task.id)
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
                        "update_id": update_id,
                        "event_at": event_at.isoformat(),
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

        if not settled and not duplicates:
            if out_of_order:
                return ReactionHandleResult(
                    status="ignored_out_of_order",
                    matched_task_ids=tuple(matched_task_ids),
                )
            if stale:
                return ReactionHandleResult(
                    status="ignored_stale_event",
                    matched_task_ids=tuple(matched_task_ids),
                )
            if not event.new_reactions:
                return ReactionHandleResult(status="ignored_removed")
            if matched_task_ids:
                return ReactionHandleResult(
                    status="matched_without_active_attempt",
                    matched_task_ids=tuple(matched_task_ids),
                )
            return ReactionHandleResult(status="ignored_reaction_mismatch")
        return ReactionHandleResult(
            status="settled" if settled else "duplicate",
            matched_task_ids=tuple(matched_task_ids),
            settled_attempt_ids=tuple(settled),
            duplicate_attempt_ids=tuple(duplicates),
        )

    async def _lock_attempt(self, task_id: int, telegram_user_id: int) -> TaskAttempt | None:
        """Lock the newest active attempt for this task and user in global order.

        Discovery is non-locking; ``lock_attempt_context`` then acquires the
        documented order (``User -> source -> auto campaign -> campaign ->
        task -> attempt``) and refreshes the instance so the ordering watermark
        written by the previous lock holder is visible before it is mutated.
        """
        attempt_id = (
            await self.session.execute(
                select(TaskAttempt.id)
                .join(User, User.id == TaskAttempt.user_id)
                .where(
                    TaskAttempt.task_id == task_id,
                    User.telegram_id == telegram_user_id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
                .order_by(TaskAttempt.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if attempt_id is None:
            return None
        settlement = SettlementService(self.session, clock=self.clock)
        user, attempt, task, _campaign, _auto = await settlement.lock_attempt_context(attempt_id)
        if attempt is None or user is None or task is None:
            return None
        if (
            attempt.task_id != task_id
            or attempt.user_id != user.id
            or user.telegram_id != telegram_user_id
            or attempt.status not in ACTIVE_ATTEMPT_STATUSES
        ):
            return None
        return attempt


__all__ = ["ReactionEvent", "ReactionHandleResult", "ReactionService"]
