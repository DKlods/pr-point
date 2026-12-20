"""Manual evidence submission and owner/moderator review.

Manual verification is the declared default for ``bot_action`` and the declared
fallback for reaction, Web App, and Premium Boost tasks. Evidence is stored as a
``task_submissions`` row with ``pending_review`` status. The attempt reservation
stays held until a reviewer approves (settle) or rejects (release).

No third-party bot token is accepted, and no private chat history is read. A
screenshot is the only evidence this module stores.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import ACTIVE_ATTEMPT_STATUSES
from pr_point.application.outbox import enqueue_notification
from pr_point.application.settlement import (
    ReleaseOutcome,
    SettlementOutcome,
    SettlementService,
)
from pr_point.domain.enums import (
    AttemptStatus,
    SubmissionStatus,
    TaskType,
    UserRole,
    VerifierMode,
)
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt, TaskSubmission

logger = logging.getLogger(__name__)

MANUAL_TASK_TYPES = frozenset(
    {TaskType.REACTION, TaskType.BOT_ACTION, TaskType.WEB_APP, TaskType.PREMIUM_BOOST}
)
MEDIA_TYPES = frozenset({"photo", "document"})
REJECTION_REASONS = frozenset(
    {
        "not_completed",
        "wrong_target",
        "unreadable",
        "duplicate_evidence",
        "policy_violation",
        "other",
    }
)


class SubmissionError(Exception):
    code = "submission_invalid"

    def __init__(self, code: str | None = None) -> None:
        self.code = code or type(self).code
        super().__init__(self.code)


class SubmissionNotFoundError(SubmissionError):
    code = "submission_not_found"


class SubmissionNotAllowedError(SubmissionError):
    code = "submission_not_allowed"


class SubmissionPendingError(SubmissionError):
    code = "submission_pending"


class SubmissionNotReviewableError(SubmissionError):
    code = "submission_not_reviewable"


class SubmissionForbiddenError(SubmissionError):
    code = "submission_forbidden"


@dataclass(frozen=True, slots=True)
class SubmissionOutcome:
    status: str
    submission_id: int | None
    attempt_id: int | None
    duplicate: bool = False
    expired: bool = False
    released: bool = False


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    submission_id: int
    status: str
    settlement: SettlementOutcome | None = None
    release: ReleaseOutcome | None = None
    duplicate: bool = False


def _performer_label(user: User) -> str:
    if user.username:
        return f"@{user.username}"
    name = " ".join(part for part in (user.first_name, user.last_name) if part).strip()
    return name or str(user.telegram_id)


class SubmissionService:
    def __init__(self, session: AsyncSession, *, clock: Clock | None = None) -> None:
        self.session = session
        self.clock = clock or DatabaseClock()

    async def submit_manual_evidence(
        self,
        *,
        user_id: int,
        task_id: int,
        media_type: str,
        file_id: str,
        file_unique_id: str,
        caption: str | None = None,
        max_caption_length: int = 500,
    ) -> SubmissionOutcome:
        if media_type not in MEDIA_TYPES:
            raise SubmissionError("media_type_invalid")
        if not file_id or not file_unique_id:
            raise SubmissionError("file_reference_missing")
        clean_caption = (caption or "").strip() or None
        if clean_caption is not None and len(clean_caption) > max_caption_length:
            raise SubmissionError("caption_too_long")

        row = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(Task.id == task_id)
            )
        ).one_or_none()
        if row is None:
            raise SubmissionError("task_not_found")
        task, campaign = row
        if task.task_type not in MANUAL_TASK_TYPES:
            raise SubmissionNotAllowedError("task_type_does_not_support_manual_evidence")
        if task.verifier_mode is not VerifierMode.MANUAL:
            # Never silently switch an automatically declared task to manual.
            raise SubmissionNotAllowedError("task_is_not_manual")

        attempt_id = (
            await self.session.execute(
                select(TaskAttempt.id)
                .where(
                    TaskAttempt.task_id == task.id,
                    TaskAttempt.user_id == user_id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
                .order_by(TaskAttempt.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if attempt_id is None:
            raise SubmissionError("attempt_not_found")
        settlement = SettlementService(self.session, clock=self.clock)
        user, attempt, locked_task, locked_campaign, _auto = await settlement.lock_attempt_context(
            attempt_id
        )
        if attempt is None or user is None or locked_task is None or locked_campaign is None:
            raise SubmissionError("attempt_not_found")
        task, campaign = locked_task, locked_campaign
        if task.id != task_id or attempt.task_id != task.id or attempt.user_id != user_id:
            raise SubmissionError("attempt_not_found")

        current = await self.clock.now(self.session)
        latest = (
            await self.session.execute(
                select(TaskSubmission)
                .where(TaskSubmission.attempt_id == attempt.id)
                .order_by(TaskSubmission.sequence_no.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is not None and latest.review_status is SubmissionStatus.PENDING_REVIEW:
            if latest.telegram_file_unique_id == file_unique_id:
                return SubmissionOutcome(
                    status=SubmissionStatus.PENDING_REVIEW.value,
                    submission_id=latest.id,
                    attempt_id=attempt.id,
                    duplicate=True,
                )
            raise SubmissionPendingError("a submission is already awaiting review")
        if attempt.status is AttemptStatus.SUBMITTED:
            raise SubmissionNotAllowedError("attempt_is_already_submitted")

        if attempt.expires_at <= current:
            released = await settlement.release_attempt(
                attempt.id,
                status=AttemptStatus.EXPIRED,
                failure_code="expired",
                user_id=user_id,
            )
            return SubmissionOutcome(
                status=AttemptStatus.EXPIRED.value,
                submission_id=None,
                attempt_id=attempt.id,
                expired=True,
                released=released.released,
            )

        sequence_no = 1 if latest is None else latest.sequence_no + 1
        submission = TaskSubmission(
            attempt_id=attempt.id,
            task_id=task.id,
            user_id=user_id,
            sequence_no=sequence_no,
            media_type=media_type,
            telegram_file_id=file_id,
            telegram_file_unique_id=file_unique_id,
            caption=clean_caption,
            review_status=SubmissionStatus.PENDING_REVIEW,
            submitted_at=current,
        )
        self.session.add(submission)
        attempt.status = AttemptStatus.SUBMITTED
        attempt.submitted_at = current
        await self.session.flush()

        # The durable notification is inserted in the same transaction as the
        # submission. Delivery is retried by the existing outbox worker.
        owner = await self.session.get(User, campaign.owner_id)
        performer = await self.session.get(User, user_id)
        if owner is not None and performer is not None:
            await enqueue_notification(
                self.session,
                event_type="submission.pending_review",
                template_key="review.submission.new",
                idempotency_key=f"submission_review:{submission.id}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={
                    "notification_kind": "submission_review",
                    "submission_id": submission.id,
                    "task_id": submission.task_id,
                    "performer": _performer_label(performer),
                    "media_type": submission.media_type,
                    "file_id": submission.telegram_file_id,
                    "reviewer_telegram_id": owner.telegram_id,
                },
            )
        else:
            logger.warning(
                "submission.review_notification_skipped submission_id=%s "
                "owner_missing=%s performer_missing=%s",
                submission.id,
                owner is None,
                performer is None,
            )
        return SubmissionOutcome(
            status=SubmissionStatus.PENDING_REVIEW.value,
            submission_id=submission.id,
            attempt_id=attempt.id,
        )

    async def review(
        self,
        *,
        submission_id: int,
        reviewer_user_id: int,
        approve: bool,
        reason_code: str | None = None,
        note: str | None = None,
        max_note_length: int = 500,
    ) -> ReviewOutcome:
        initial_attempt_id = (
            await self.session.execute(
                select(TaskSubmission.attempt_id).where(TaskSubmission.id == submission_id)
            )
        ).scalar_one_or_none()
        if initial_attempt_id is None:
            raise SubmissionNotFoundError()
        settlement = SettlementService(self.session, clock=self.clock)
        _user, attempt, task, campaign, _auto = await settlement.lock_attempt_context(
            initial_attempt_id
        )
        if attempt is None or task is None or campaign is None:
            raise SubmissionError("submission_graph_missing")
        # Child evidence is locked after the attempt, matching the documented
        # User -> source -> auto -> campaign -> task -> attempt/evidence order.
        submission = (
            await self.session.execute(
                select(TaskSubmission)
                .where(TaskSubmission.id == submission_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if submission is None:
            raise SubmissionNotFoundError()
        if submission.attempt_id != attempt.id or submission.task_id != task.id:
            raise SubmissionError("submission_graph_missing")

        reviewer = await self.session.get(User, reviewer_user_id)
        if reviewer is None:
            raise SubmissionForbiddenError("reviewer_missing")
        is_owner = reviewer.id == campaign.owner_id
        is_moderator = reviewer.role in {UserRole.ADMIN, UserRole.MODERATOR}
        if not (is_owner or is_moderator):
            raise SubmissionForbiddenError("reviewer_is_not_owner_or_moderator")

        if submission.review_status in {SubmissionStatus.APPROVED, SubmissionStatus.REJECTED}:
            return ReviewOutcome(
                submission_id=submission.id,
                status=submission.review_status.value,
                duplicate=True,
            )
        if submission.review_status not in {
            SubmissionStatus.PENDING_REVIEW,
            SubmissionStatus.ESCALATED,
        }:
            raise SubmissionNotReviewableError()

        clean_note = (note or "").strip() or None
        if clean_note is not None and len(clean_note) > max_note_length:
            raise SubmissionError("note_too_long")
        if not approve and (not reason_code or reason_code not in REJECTION_REASONS):
            raise SubmissionError("rejection_reason_required")

        current = await self.clock.now(self.session)
        submission.reviewer_user_id = reviewer.id
        submission.reviewed_at = current
        submission.decision_reason_code = "approved" if approve else reason_code
        submission.decision_note = clean_note

        if approve:
            settlement = await settlement.settle_attempt(
                attempt.id,
                user_id=attempt.user_id,
                verifier_result={
                    "result": "pass",
                    "method": "manual_review",
                    "submission_id": submission.id,
                    "reviewer_user_id": reviewer.id,
                    "decision": "approved",
                },
                submission_id=submission.id,
            )
            if settlement.released or settlement.expired:
                submission.review_status = SubmissionStatus.EXPIRED
                await self.session.flush()
                return ReviewOutcome(
                    submission_id=submission.id,
                    status=SubmissionStatus.EXPIRED.value,
                    settlement=settlement,
                )
            submission.review_status = SubmissionStatus.APPROVED
            await self.session.flush()
            return ReviewOutcome(
                submission_id=submission.id,
                status=SubmissionStatus.APPROVED.value,
                settlement=settlement,
            )

        release = await settlement.release_attempt(
            attempt.id,
            status=AttemptStatus.FAILED,
            failure_code=f"manual_reject:{reason_code}",
            user_id=attempt.user_id,
        )
        submission.review_status = SubmissionStatus.REJECTED
        await self.session.flush()
        return ReviewOutcome(
            submission_id=submission.id,
            status=SubmissionStatus.REJECTED.value,
            release=release,
        )

    async def escalate(
        self,
        *,
        submission_id: int,
        reviewer_user_id: int,
        note: str | None = None,
        max_note_length: int = 500,
    ) -> TaskSubmission:
        submission = (
            await self.session.execute(
                select(TaskSubmission)
                .where(TaskSubmission.id == submission_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if submission is None:
            raise SubmissionNotFoundError()
        if submission.review_status not in {
            SubmissionStatus.PENDING_REVIEW,
            SubmissionStatus.ESCALATED,
        }:
            raise SubmissionNotReviewableError()
        reviewer = await self.session.get(User, reviewer_user_id)
        if reviewer is None:
            raise SubmissionForbiddenError("reviewer_missing")
        clean_note = (note or "").strip() or None
        if clean_note is not None and len(clean_note) > max_note_length:
            raise SubmissionError("note_too_long")
        submission.review_status = SubmissionStatus.ESCALATED
        submission.reviewer_user_id = reviewer.id
        submission.decision_reason_code = "escalated"
        submission.decision_note = clean_note
        await self.session.flush()
        return submission

    async def pending_for_attempt(self, attempt_id: int) -> TaskSubmission | None:
        return (
            await self.session.execute(
                select(TaskSubmission)
                .where(
                    TaskSubmission.attempt_id == attempt_id,
                    TaskSubmission.review_status.in_(
                        [SubmissionStatus.PENDING_REVIEW, SubmissionStatus.ESCALATED]
                    ),
                )
                .order_by(TaskSubmission.sequence_no.desc())
                .limit(1)
            )
        ).scalar_one_or_none()


__all__ = [
    "MANUAL_TASK_TYPES",
    "MEDIA_TYPES",
    "REJECTION_REASONS",
    "ReviewOutcome",
    "SubmissionError",
    "SubmissionForbiddenError",
    "SubmissionNotAllowedError",
    "SubmissionNotFoundError",
    "SubmissionNotReviewableError",
    "SubmissionOutcome",
    "SubmissionPendingError",
    "SubmissionService",
]
