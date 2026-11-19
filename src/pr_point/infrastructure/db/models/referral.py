"""Referral reward and carry tables."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import ReferralRewardStatus
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import CreatedAtMixin


class ReferralReward(Base, CreatedAtMixin):
    __tablename__ = "referral_rewards"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    referrer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    referred_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    completion_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("task_completions.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    base_reward_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    reward_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    carry_before: Mapped[int] = mapped_column(Integer, nullable=False)
    carry_after: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ReferralRewardStatus] = mapped_column(
        enum_type(ReferralRewardStatus, "referral_reward_status"),
        nullable=False,
        server_default=text("'calculated'"),
        default=ReferralRewardStatus.CALCULATED,
    )
    accrual_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    payout_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    reversal_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("referrer_id <> referred_user_id", name="not_self_referral"),
        CheckConstraint("base_reward_amount >= 0", name="base_reward_non_negative"),
        CheckConstraint("reward_amount >= 0", name="reward_non_negative"),
        CheckConstraint("rate_bps BETWEEN 0 AND 10000", name="rate_range"),
        CheckConstraint("carry_before BETWEEN 0 AND 9999", name="carry_before_range"),
        CheckConstraint("carry_after BETWEEN 0 AND 9999", name="carry_after_range"),
        CheckConstraint(
            "(status = 'calculated' AND reward_amount = 0 "
            "AND accrual_transaction_id IS NULL AND payout_transaction_id IS NULL) "
            "OR (status = 'accrued' AND reward_amount > 0 "
            "AND accrual_transaction_id IS NOT NULL AND payout_transaction_id IS NULL) "
            "OR (status = 'paid' AND reward_amount > 0 "
            "AND payout_transaction_id IS NOT NULL) "
            "OR (status = 'reversed' AND reversal_transaction_id IS NOT NULL)",
            name="status_matches_transactions",
        ),
        CheckConstraint("status <> 'paid' OR paid_at IS NOT NULL", name="paid_requires_time"),
        CheckConstraint(
            "(status = 'reversed') = (reversed_at IS NOT NULL)",
            name="reversed_time_matches_status",
        ),
        CheckConstraint(
            "(status = 'reversed') = (reversal_transaction_id IS NOT NULL)",
            name="reversal_transaction_matches_status",
        ),
        Index("ix_referral_rewards_referrer_created", "referrer_id", "created_at"),
        Index("ix_referral_rewards_referred", "referred_user_id"),
        Index("ix_referral_rewards_status_created", "status", "created_at"),
    )


class ReferralCarry(Base):
    __tablename__ = "referral_carries"

    referrer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    rate_bps: Mapped[int] = mapped_column(Integer, primary_key=True)
    numerator: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    denominator: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("10000"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )

    __table_args__ = (
        CheckConstraint("rate_bps BETWEEN 0 AND 10000", name="rate_range"),
        CheckConstraint("numerator >= 0 AND numerator < denominator", name="numerator_range"),
        CheckConstraint("denominator > 0", name="denominator_positive"),
    )
