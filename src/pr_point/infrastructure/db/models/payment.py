"""Stars packages, orders, refund operations, payment events, fee waivers."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import StarOrderStatus, WaiverStatus
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import CreatedAtMixin, TimestampMixin


class StarPackage(Base, TimestampMixin):
    __tablename__ = "star_packages"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    stars_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    points_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("stars_amount > 0", name="stars_positive"),
        CheckConstraint("points_amount > 0", name="points_positive"),
    )


class StarOrder(Base, TimestampMixin):
    __tablename__ = "star_orders"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    package_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("star_packages.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    stars_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    points_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[StarOrderStatus] = mapped_column(
        enum_type(StarOrderStatus, "star_order_status"),
        nullable=False,
        server_default=text("'created'"),
        default=StarOrderStatus.CREATED,
    )
    telegram_payment_charge_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_payment_charge_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    pre_checkout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    refund_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_reserved_points: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    refund_escrow_account_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("wallet_accounts.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    reconciling_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_refund_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("stars_amount > 0", name="stars_positive"),
        CheckConstraint("points_amount > 0", name="points_positive"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint(
            "refund_reserved_points IS NULL OR refund_reserved_points >= 0",
            name="refund_reserved_non_negative",
        ),
        CheckConstraint(
            "refund_reserved_points IS NULL OR refund_reserved_points <= points_amount",
            name="refund_reserved_within_order",
        ),
        CheckConstraint(
            "(status IN ('refund_pending','reconciling')) = (refund_reserved_points IS NOT NULL)",
            name="reservation_matches_status",
        ),
        CheckConstraint(
            "(status = 'reconciling') = (reconciling_since IS NOT NULL)",
            name="reconciling_time_matches_status",
        ),
        Index(
            "star_orders_charge_unique",
            "telegram_payment_charge_id",
            unique=True,
            postgresql_where=text("telegram_payment_charge_id IS NOT NULL"),
        ),
        Index("ix_star_orders_user_status_created", "user_id", "status", "created_at"),
        Index("ix_star_orders_status_expires", "status", "expires_at"),
        Index("ix_star_orders_status_reconciling", "status", "reconciling_since"),
    )


class StarRefundOperation(Base, TimestampMixin):
    __tablename__ = "star_refund_operations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("star_orders.id", ondelete="RESTRICT"), nullable=False
    )
    offered_by: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    reserved_points: Mapped[int] = mapped_column(BigInteger, nullable=False)
    telegram_charge_id: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_response_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "state IN ('reserved','sent','confirmed','rejected','unknown','settled')",
            name="state_valid",
        ),
        CheckConstraint("reserved_points > 0", name="reserved_points_positive"),
        Index(
            "star_refund_operations_one_open",
            "order_id",
            unique=True,
            postgresql_where=text("state IN ('reserved','sent','unknown')"),
        ),
        Index("ix_star_refund_operations_state_updated", "state", "updated_at"),
    )


class PaymentEvent(Base, CreatedAtMixin):
    __tablename__ = "payment_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    order_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("star_orders.id", ondelete="RESTRICT"), nullable=True
    )
    update_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    charge_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    safe_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('pre_checkout','successful_payment','refund','chargeback','anomaly')",
            name="event_type_valid",
        ),
        Index("ix_payment_events_update", "update_id"),
        Index("ix_payment_events_order_type", "order_id", "event_type"),
        Index("ix_payment_events_created", "created_at"),
        Index(
            "payment_events_success_charge_unique",
            "charge_id",
            unique=True,
            postgresql_where=text("event_type = 'successful_payment' AND charge_id IS NOT NULL"),
        ),
    )


class FeeWaiver(Base, TimestampMixin):
    __tablename__ = "fee_waivers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    source_order_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("star_orders.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[WaiverStatus] = mapped_column(
        enum_type(WaiverStatus, "waiver_status"),
        nullable=False,
        server_default=text("'active'"),
        default=WaiverStatus.ACTIVE,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="window_positive"),
        Index("ix_fee_waivers_user_status_ends", "user_id", "status", "ends_at"),
    )
