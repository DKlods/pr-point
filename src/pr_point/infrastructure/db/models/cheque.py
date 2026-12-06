"""Cheque tables."""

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
    LargeBinary,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import ChequeStatus
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import TimestampMixin


class Cheque(Base, TimestampMixin):
    __tablename__ = "cheques"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    creator_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, unique=True)
    code_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    code_key_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    amount_total: Mapped[int] = mapped_column(BigInteger, nullable=False)
    activation_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    activation_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    amount_per_activation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[ChequeStatus] = mapped_column(
        enum_type(ChequeStatus, "cheque_status"),
        nullable=False,
        server_default=text("'active'"),
        default=ChequeStatus.ACTIVE,
    )
    escrow_account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("wallet_accounts.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("amount_total > 0", name="amount_total_positive"),
        CheckConstraint("activation_limit >= 1", name="activation_limit_positive"),
        CheckConstraint(
            "activation_count BETWEEN 0 AND activation_limit", name="activation_count_range"
        ),
        CheckConstraint("amount_total % activation_limit = 0", name="amount_divisible_by_limit"),
        CheckConstraint(
            "amount_per_activation = amount_total / activation_limit",
            name="per_activation_matches_total",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("code_key_version >= 0", name="code_key_version_non_negative"),
        Index("ix_cheques_creator_status", "creator_id", "status"),
        Index("ix_cheques_status_expires", "status", "expires_at"),
    )


class ChequeClaim(Base):
    __tablename__ = "cheque_claims"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    cheque_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cheques.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    claim_transaction_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (
        UniqueConstraint("cheque_id", "user_id", name="uq_cheque_claim_user"),
        CheckConstraint("amount > 0", name="amount_positive"),
        Index("ix_cheque_claims_user_claimed", "user_id", "claimed_at"),
        Index("ix_cheque_claims_cheque", "cheque_id"),
    )
