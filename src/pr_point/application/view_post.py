"""Timed-confirmation verification for ``view_post`` tasks.

Telegram does not expose a trustworthy "post was read" signal. This module
therefore implements a server-timed interaction: the attempt is created before
the timer starts, the confirmation gate is a persisted ``confirm_after``
timestamp, and every boundary is re-checked against server time. It is never
described as proof of reading.
"""

from __future__ import annotations

import hmac
import math
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.earn import (
    ACTIVE_ATTEMPT_STATUSES,
    AttemptNotActiveError,
    AttemptNotFoundError,
    AttemptNotOwnedError,
    EarnError,
    TaskNotAvailableError,
    view_attempt_token,
)
from pr_point.application.settlement import (
    ReleaseOutcome,
    SettlementOutcome,
    SettlementService,
)
from pr_point.domain.enums import AttemptStatus, TaskType
from pr_point.infrastructure.db.models.campaign import Task
from pr_point.infrastructure.db.models.task_execution import TaskAttempt


class ViewNotReadyError(EarnError):
    code = "view_not_ready"

    def __init__(self, remaining_seconds: int, *, attempt_id: int, task_id: int) -> None:
        super().__init__(f"confirmation is available in {remaining_seconds} s")
        self.remaining_seconds = remaining_seconds
        self.attempt_id = attempt_id
        self.task_id = task_id


class ViewTokenError(EarnError):
    code = "view_invalid_token"


@dataclass(frozen=True, slots=True)
class ViewConfirmationState:
    ready: bool
    expired: bool
    remaining_seconds: int
    confirm_after: datetime | None
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ViewConfirmationResult:
    attempt_id: int
    task_id: int
    settlement: SettlementOutcome


def confirmation_state(
    attempt: TaskAttempt,
    *,
    now: datetime | None = None,
) -> ViewConfirmationState:
    """Describe the server-side gate without trusting a client timestamp."""
    current = now or datetime.now(UTC)
    if attempt.confirm_after is None:
        return ViewConfirmationState(
            ready=False,
            expired=False,
            remaining_seconds=0,
            confirm_after=None,
            expires_at=attempt.expires_at,
        )
    if attempt.expires_at <= current:
        return ViewConfirmationState(
            ready=False,
            expired=True,
            remaining_seconds=0,
            confirm_after=attempt.confirm_after,
            expires_at=attempt.expires_at,
        )
    remaining = math.ceil((attempt.confirm_after - current).total_seconds())
    return ViewConfirmationState(
        ready=remaining <= 0,
        expired=False,
        remaining_seconds=max(0, remaining),
        confirm_after=attempt.confirm_after,
        expires_at=attempt.expires_at,
    )


class ViewPostService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def confirm(
        self,
        *,
        user_id: int,
        attempt_id: int,
        token: str,
        now: datetime | None = None,
    ) -> ViewConfirmationResult:
        """Validate ownership, nonce, state, reservation, and the timer."""
        current = now or datetime.now(UTC)
        attempt = await self._lock_attempt(attempt_id)
        if attempt is None:
            raise AttemptNotFoundError("attempt does not exist")
        if attempt.user_id != user_id:
            raise AttemptNotOwnedError("attempt belongs to another user")
        if not hmac.compare_digest(view_attempt_token(attempt.nonce), token):
            raise ViewTokenError("confirmation token does not match the attempt")

        task = (
            await self.session.execute(select(Task).where(Task.id == attempt.task_id))
        ).scalar_one_or_none()
        if task is None or task.task_type is not TaskType.VIEW_POST:
            raise TaskNotAvailableError("attempt is not a view-post task")

        settlement = SettlementService(self.session)
        if attempt.status is AttemptStatus.SETTLED:
            outcome = await settlement.settle_attempt(
                attempt.id,
                user_id=user_id,
                verifier_result={"result": "pass", "method": "timed_confirmation"},
                now=current,
            )
            return ViewConfirmationResult(attempt.id, task.id, outcome)
        if attempt.status is AttemptStatus.EXPIRED:
            # The expiry worker may already have released the reservation.
            # Report the same localized result as an in-line expiry.
            return ViewConfirmationResult(
                attempt.id,
                task.id,
                SettlementOutcome(
                    attempt_id=attempt.id,
                    status=attempt.status.value,
                    completion_id=None,
                    reward_points=0,
                    platform_fee_points=0,
                    fee_rate_bps=attempt.fee_rate_bps,
                    fee_waiver_id=None,
                    duplicate=False,
                    expired=True,
                    released=False,
                ),
            )
        if attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            raise AttemptNotActiveError(f"attempt is {attempt.status.value}")

        if attempt.expires_at <= current:
            released = await settlement.release_attempt(
                attempt.id,
                status=AttemptStatus.EXPIRED,
                failure_code="expired",
                user_id=user_id,
                now=current,
            )
            return ViewConfirmationResult(attempt.id, task.id, _as_outcome(released))

        if attempt.confirm_after is None:
            raise ViewTokenError("attempt has no confirmation gate")
        if current < attempt.confirm_after:
            raise ViewNotReadyError(
                max(1, math.ceil((attempt.confirm_after - current).total_seconds())),
                attempt_id=attempt.id,
                task_id=task.id,
            )

        delay = (attempt.verifier_payload or {}).get("required_delay_seconds")
        outcome = await settlement.settle_attempt(
            attempt.id,
            user_id=user_id,
            verifier_result={
                "result": "pass",
                "method": "timed_confirmation",
                "confirmed_at": current.isoformat(),
                "required_delay_seconds": delay,
                "waited_seconds": max(0, int((current - attempt.started_at).total_seconds())),
            },
            now=current,
        )
        return ViewConfirmationResult(attempt.id, task.id, outcome)

    async def _lock_attempt(self, attempt_id: int) -> TaskAttempt | None:
        return (
            await self.session.execute(
                select(TaskAttempt)
                .where(TaskAttempt.id == attempt_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()


def _as_outcome(release: ReleaseOutcome) -> SettlementOutcome:
    """Adapt a release outcome into the shared settlement result shape."""
    return SettlementOutcome(
        attempt_id=release.attempt_id,
        status=release.status,
        completion_id=None,
        reward_points=0,
        platform_fee_points=0,
        fee_rate_bps=0,
        fee_waiver_id=None,
        duplicate=False,
        expired=release.status == AttemptStatus.EXPIRED.value,
        released=release.released,
    )
