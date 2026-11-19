"""Wallet accounts and immutable double-entry ledger tables."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from pr_point.domain.enums import (
    LedgerOperationType,
    LedgerTransactionStatus,
    WalletAccountStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import TimestampMixin

_NON_NEGATIVE_ACCOUNTS = (
    "'user_available','campaign_escrow','attempt_escrow','cheque_escrow',"
    "'refund_escrow','platform_fee_revenue','marketing_budget','referral_payable'"
)

_OWNER_TYPE_RULES = """
    (account_type = 'user_available' AND owner_type = 'user') OR
    (account_type = 'campaign_escrow' AND owner_type = 'campaign') OR
    (account_type = 'attempt_escrow' AND owner_type = 'attempt') OR
    (account_type = 'cheque_escrow' AND owner_type = 'cheque') OR
    (account_type = 'refund_escrow' AND owner_type = 'star_order') OR
    (account_type IN ('platform_fee_revenue','marketing_budget',
                      'referral_payable','referral_expense',
                      'platform_adjustment','payment_clearing')
     AND owner_type = 'system')
"""

_SIGNED_BALANCE_RULES = f"""
    (account_type IN ({_NON_NEGATIVE_ACCOUNTS}) AND balance >= 0) OR
    (account_type = 'referral_expense' AND balance <= 0) OR
    (account_type IN ('payment_clearing','platform_adjustment'))
"""


class WalletAccount(Base, TimestampMixin):
    __tablename__ = "wallet_accounts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner_type: Mapped[WalletOwnerType] = mapped_column(
        enum_type(WalletOwnerType, "wallet_owner_type"), nullable=False
    )
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    account_type: Mapped[WalletAccountType] = mapped_column(
        enum_type(WalletAccountType, "wallet_account_type"), nullable=False
    )
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False, server_default=text("'PTS'"))
    balance: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0"), default=0
    )
    status: Mapped[WalletAccountStatus] = mapped_column(
        enum_type(WalletAccountStatus, "wallet_account_status"),
        nullable=False,
        server_default=text("'active'"),
        default=WalletAccountStatus.ACTIVE,
    )

    entries: Mapped[list[LedgerEntry]] = relationship(
        back_populates="account", order_by="LedgerEntry.id"
    )

    __table_args__ = (
        UniqueConstraint(
            "owner_type", "owner_id", "account_type", "currency", name="uq_wallet_identity"
        ),
        CheckConstraint("owner_id >= 0", name="owner_id_non_negative"),
        CheckConstraint("currency = 'PTS'", name="currency_pts"),
        CheckConstraint(_OWNER_TYPE_RULES, name="owner_type_matches_account_type"),
        CheckConstraint(_SIGNED_BALANCE_RULES, name="signed_balance_rule"),
        Index("ix_wallet_accounts_owner", "owner_type", "owner_id"),
        Index("ix_wallet_accounts_type_status", "account_type", "status"),
    )


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    operation_type: Mapped[LedgerOperationType] = mapped_column(
        enum_type(LedgerOperationType, "ledger_operation_type"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    status: Mapped[LedgerTransactionStatus] = mapped_column(
        enum_type(LedgerTransactionStatus, "ledger_transaction_status"),
        nullable=False,
        server_default=text("'draft'"),
        default=LedgerTransactionStatus.DRAFT,
    )
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False, server_default=text("'PTS'"))
    reference_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    description_code: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    reverses_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    entries: Mapped[list[LedgerEntry]] = relationship(
        back_populates="transaction", order_by="LedgerEntry.id"
    )

    __table_args__ = (
        CheckConstraint("currency = 'PTS'", name="currency_pts"),
        CheckConstraint(
            "(status = 'posted' AND posted_at IS NOT NULL) OR "
            "(status = 'draft' AND posted_at IS NULL)",
            name="posted_at_matches_status",
        ),
        Index("ix_ledger_transactions_reference", "reference_type", "reference_id"),
        Index("ix_ledger_transactions_operation_created", "operation_type", "created_at"),
        Index("ix_ledger_transactions_actor_created", "actor_user_id", "created_at"),
        Index("ix_ledger_transactions_status_created", "status", "created_at"),
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    transaction_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("wallet_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    transaction: Mapped[LedgerTransaction] = relationship(back_populates="entries")
    account: Mapped[WalletAccount] = relationship(back_populates="entries")

    __table_args__ = (
        UniqueConstraint("transaction_id", "account_id", name="uq_ledger_entry_account"),
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        Index("ix_ledger_entries_account_created", "account_id", "created_at"),
        Index("ix_ledger_entries_transaction", "transaction_id"),
    )
