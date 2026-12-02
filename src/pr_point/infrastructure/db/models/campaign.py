"""Campaign, funding/refund operation, task, and auto-campaign tables."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import (
    AutoPostStatus,
    CampaignStatus,
    CampaignTargetType,
    PauseReason,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    VerifierMode,
)
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import CreatedAtMixin, TimestampMixin


class Campaign(Base, TimestampMixin):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    task_type: Mapped[TaskType] = mapped_column(enum_type(TaskType, "task_type"), nullable=False)
    target_type: Mapped[CampaignTargetType] = mapped_column(
        enum_type(CampaignTargetType, "campaign_target_type"), nullable=False
    )
    target_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification_mode: Mapped[VerifierMode] = mapped_column(
        enum_type(VerifierMode, "verifier_mode"), nullable=False
    )
    budget_total: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gross_cost_per_completion: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_completions: Mapped[int] = mapped_column(Integer, nullable=False)
    funding_seq: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    refund_seq: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    fee_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    performer_share_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_policy_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_locale: Mapped[str] = mapped_column(String(8), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    premium_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    auto_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    status: Mapped[CampaignStatus] = mapped_column(
        enum_type(CampaignStatus, "campaign_status"),
        nullable=False,
        server_default=text("'draft'"),
        default=CampaignStatus.DRAFT,
    )
    # Client-supplied idempotency key for the final wizard confirmation. A
    # repeated confirmation resolves to the same campaign instead of creating
    # and funding a second one.
    creation_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Set when the owner requests cancellation. It survives the draining phase
    # so settlement can refund newly unreserved escrow exactly once.
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pause_reason: Mapped[PauseReason | None] = mapped_column(
        enum_type(PauseReason, "pause_reason"), nullable=True
    )
    pause_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    draining_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("budget_total > 0", name="budget_positive"),
        CheckConstraint("gross_cost_per_completion > 0", name="gross_cost_positive"),
        CheckConstraint(
            "budget_total >= gross_cost_per_completion", name="budget_covers_one_completion"
        ),
        CheckConstraint("max_completions >= 1", name="max_completions_positive"),
        CheckConstraint("funding_seq >= 0", name="funding_seq_non_negative"),
        CheckConstraint("refund_seq >= 0", name="refund_seq_non_negative"),
        CheckConstraint("fee_rate_bps BETWEEN 0 AND 10000", name="fee_rate_range"),
        CheckConstraint("performer_share_bps BETWEEN 0 AND 10000", name="performer_share_range"),
        CheckConstraint("fee_rate_bps + performer_share_bps = 10000", name="rates_partition_10000"),
        CheckConstraint(
            "max_completions = budget_total / gross_cost_per_completion",
            name="capacity_matches_budget",
        ),
        CheckConstraint(
            "retention_days IS NULL OR retention_days BETWEEN 1 AND 30",
            name="retention_days_range",
        ),
        CheckConstraint(
            "pause_reason IS NULL OR status = 'paused'", name="pause_reason_only_when_paused"
        ),
        CheckConstraint(
            "status <> 'draining' OR activated_at IS NOT NULL",
            name="draining_requires_activation",
        ),
        CheckConstraint(
            "(status = 'draining') = (draining_started_at IS NOT NULL)",
            name="draining_flag_matches_status",
        ),
        UniqueConstraint("creation_key", name="uq_campaigns_creation_key"),
        Index("ix_campaigns_owner_status", "owner_id", "status"),
        Index("ix_campaigns_status_created", "status", "created_at"),
        Index("ix_campaigns_target_chat", "target_chat_id"),
        Index("ix_campaigns_status_expires", "status", "expires_at"),
    )


class CampaignFundingOperation(Base, CreatedAtMixin):
    __tablename__ = "campaign_funding_operations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("campaigns.id", ondelete="RESTRICT"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    ledger_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    created_by: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("campaign_id", "seq", name="uq_funding_campaign_seq"),
        CheckConstraint("seq > 0", name="seq_positive"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("status IN ('pending','confirmed','cancelled')", name="status_valid"),
        Index("ix_funding_operations_campaign_status", "campaign_id", "status"),
    )


class CampaignRefundOperation(Base, CreatedAtMixin):
    __tablename__ = "campaign_refund_operations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("campaigns.id", ondelete="RESTRICT"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    ledger_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("campaign_id", "seq", name="uq_refund_campaign_seq"),
        CheckConstraint("seq > 0", name="seq_positive"),
        CheckConstraint("amount > 0", name="amount_positive"),
    )


class CampaignCountry(Base):
    __tablename__ = "campaign_countries"

    campaign_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    country_code: Mapped[str] = mapped_column(CHAR(2), primary_key=True)

    __table_args__ = (
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_format"),
        Index("ix_campaign_countries_country_campaign", "country_code", "campaign_id"),
    )


class Task(Base, TimestampMixin):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("campaigns.id", ondelete="RESTRICT"), nullable=False
    )
    source_kind: Mapped[TaskSourceKind] = mapped_column(
        enum_type(TaskSourceKind, "task_source_kind"),
        nullable=False,
        server_default=text("'manual'"),
        default=TaskSourceKind.MANUAL,
    )
    task_type: Mapped[TaskType] = mapped_column(enum_type(TaskType, "task_type"), nullable=False)
    target_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_bot_username: Mapped[str | None] = mapped_column(Text, nullable=True)
    web_app_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    verifier_mode: Mapped[VerifierMode] = mapped_column(
        enum_type(VerifierMode, "verifier_mode"), nullable=False
    )
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    content_locale: Mapped[str] = mapped_column(String(8), nullable=False)
    verifier_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_completions: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    status: Mapped[TaskStatus] = mapped_column(
        enum_type(TaskStatus, "task_status"),
        nullable=False,
        server_default=text("'draft'"),
        default=TaskStatus.DRAFT,
    )
    pause_reason: Mapped[PauseReason | None] = mapped_column(
        enum_type(PauseReason, "pause_reason"), nullable=True
    )
    pause_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("completed_count BETWEEN 0 AND max_completions", name="count_in_range"),
        CheckConstraint("max_completions >= 1", name="max_completions_positive"),
        CheckConstraint(
            "retention_days IS NULL OR retention_days BETWEEN 1 AND 30",
            name="retention_days_range",
        ),
        CheckConstraint(
            "pause_reason IS NULL OR status = 'paused'", name="pause_reason_only_when_paused"
        ),
        Index(
            "tasks_one_manual_per_campaign",
            "campaign_id",
            unique=True,
            postgresql_where=text("source_kind = 'manual'"),
        ),
        Index("ix_tasks_campaign_status", "campaign_id", "status"),
        Index("ix_tasks_status_type_created", "status", "task_type", "created_at"),
        Index("ix_tasks_target", "target_chat_id", "target_message_id"),
    )


class AutoCampaign(Base, TimestampMixin):
    __tablename__ = "auto_campaigns"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("campaigns.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    source_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    __table_args__ = (Index("ix_auto_campaigns_source_active", "source_chat_id", "is_active"),)


class AutoCampaignPost(Base, CreatedAtMixin):
    __tablename__ = "auto_campaign_posts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    auto_campaign_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auto_campaigns.id", ondelete="RESTRICT"), nullable=False
    )
    task_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[AutoPostStatus] = mapped_column(
        enum_type(AutoPostStatus, "auto_post_status"),
        nullable=False,
        server_default=text("'discovered'"),
        default=AutoPostStatus.DISCOVERED,
    )
    skip_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("telegram_chat_id", "source_message_id", name="uq_auto_post_source"),
        Index("ix_auto_posts_campaign_status", "auto_campaign_id", "status"),
        Index("ix_auto_posts_status_created", "status", "created_at"),
    )
