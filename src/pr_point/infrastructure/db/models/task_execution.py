"""Task execution tables: attempts, submissions, completions, hides."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import (
    AttemptStatus,
    CompletionStatus,
    SubmissionStatus,
    TaskType,
)
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import TimestampMixin


class TaskAttempt(Base, TimestampMixin):
    __tablename__ = "task_attempts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tasks.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    nonce: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, unique=True, default=uuid.uuid4
    )
    status: Mapped[AttemptStatus] = mapped_column(
        enum_type(AttemptStatus, "attempt_status"),
        nullable=False,
        server_default=text("'started'"),
        default=AttemptStatus.STARTED,
    )
    reserved_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    performer_share_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_policy_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    escrow_account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("wallet_accounts.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    confirm_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verifier_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("reserved_amount > 0", name="reserved_amount_positive"),
        CheckConstraint("expires_at > started_at", name="expires_after_start"),
        CheckConstraint(
            "confirm_after IS NULL OR confirm_after >= started_at",
            name="confirm_after_not_before_start",
        ),
        CheckConstraint(
            "retention_until IS NULL OR retention_until > started_at",
            name="retention_after_start",
        ),
        CheckConstraint("fee_rate_bps BETWEEN 0 AND 10000", name="fee_rate_range"),
        CheckConstraint("performer_share_bps BETWEEN 0 AND 10000", name="performer_share_range"),
        CheckConstraint("fee_rate_bps + performer_share_bps = 10000", name="rates_partition_10000"),
        Index(
            "task_attempts_one_active",
            "task_id",
            "user_id",
            unique=True,
            postgresql_where=text(
                "status IN ('started','waiting','submitted','pending_retention')"
            ),
        ),
        Index("ix_task_attempts_user_status_created", "user_id", "status", "created_at"),
        Index("ix_task_attempts_task_status", "task_id", "status"),
        Index("ix_task_attempts_status_expires", "status", "expires_at"),
        Index("ix_task_attempts_status_retention", "status", "retention_until"),
    )


class TaskSubmission(Base, TimestampMixin):
    __tablename__ = "task_submissions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    attempt_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("task_attempts.id", ondelete="RESTRICT"), nullable=False
    )
    task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tasks.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    media_type: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_file_id: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_file_unique_id: Mapped[str] = mapped_column(Text, nullable=False)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_status: Mapped[SubmissionStatus] = mapped_column(
        enum_type(SubmissionStatus, "submission_status"),
        nullable=False,
        server_default=text("'pending_review'"),
        default=SubmissionStatus.PENDING_REVIEW,
    )
    reviewer_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decision_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("attempt_id", "sequence_no", name="uq_submission_attempt_sequence"),
        CheckConstraint("sequence_no > 0", name="sequence_positive"),
        Index("ix_task_submissions_review_submitted", "review_status", "submitted_at"),
        Index("ix_task_submissions_task_user", "task_id", "user_id"),
        Index("ix_task_submissions_file_unique", "telegram_file_unique_id"),
    )


class TaskCompletion(Base):
    __tablename__ = "task_completions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tasks.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    attempt_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("task_attempts.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    submission_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("task_submissions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    verifier_type: Mapped[TaskType] = mapped_column(
        enum_type(TaskType, "task_type"), nullable=False
    )
    verifier_result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    gross_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)
    performer_reward: Mapped[int] = mapped_column(BigInteger, nullable=False)
    platform_fee: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_waiver_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "fee_waivers.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_task_completions_fee_waiver_id_fee_waivers",
        ),
        nullable=True,
    )
    settlement_transaction_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    status: Mapped[CompletionStatus] = mapped_column(
        enum_type(CompletionStatus, "completion_status"),
        nullable=False,
        server_default=text("'settled'"),
        default=CompletionStatus.SETTLED,
    )
    settled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversal_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    reversal_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (
        CheckConstraint("gross_cost > 0", name="gross_cost_positive"),
        CheckConstraint("performer_reward >= 0", name="performer_reward_non_negative"),
        CheckConstraint("platform_fee >= 0", name="platform_fee_non_negative"),
        CheckConstraint("performer_reward + platform_fee = gross_cost", name="split_matches_gross"),
        CheckConstraint("fee_rate_bps BETWEEN 0 AND 10000", name="fee_rate_range"),
        UniqueConstraint("task_id", "user_id", name="uq_completion_task_user"),
        CheckConstraint(
            "(status = 'reversed') = (reversed_at IS NOT NULL)",
            name="reversed_at_matches_status",
        ),
        CheckConstraint(
            "(status = 'reversed') = (reversal_transaction_id IS NOT NULL)",
            name="reversal_transaction_matches_status",
        ),
        Index("ix_task_completions_user_settled", "user_id", "settled_at"),
        Index("ix_task_completions_task", "task_id"),
        Index("ix_task_completions_status", "status"),
    )


class UserHiddenTask(Base):
    __tablename__ = "user_hidden_tasks"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("tasks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    hidden_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
