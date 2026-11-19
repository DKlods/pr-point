"""Mandatory subscription (ОП) tables."""

from __future__ import annotations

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
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import ManagedChatAccessState
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import CreatedAtMixin, TimestampMixin


class ManagedChat(Base, TimestampMixin):
    __tablename__ = "managed_chats"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    invite_link_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    invite_link_fingerprint: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    invite_link_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    bot_member_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'unknown'")
    )
    can_check_members: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    access_state: Mapped[ManagedChatAccessState] = mapped_column(
        enum_type(ManagedChatAccessState, "managed_chat_access_state"),
        nullable=False,
        server_default=text("'unknown'"),
        default=ManagedChatAccessState.UNKNOWN,
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("owner_id", "telegram_chat_id", name="uq_managed_chat_owner_chat"),
        CheckConstraint("chat_type IN ('channel','group','supergroup')", name="chat_type_valid"),
        Index("ix_managed_chats_telegram_chat", "telegram_chat_id"),
        Index("ix_managed_chats_owner_access", "owner_id", "access_state"),
    )


class MandatorySubscriptionConfig(Base, TimestampMixin):
    __tablename__ = "mandatory_subscription_configs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_subscription_config_owner_name"),
    )


class MandatorySubscriptionItem(Base):
    __tablename__ = "mandatory_subscription_items"

    config_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mandatory_subscription_configs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    managed_chat_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("managed_chats.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    __table_args__ = (
        UniqueConstraint("config_id", "sort_order", name="uq_subscription_item_order"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
    )


class MandatorySubscriptionCheckRun(Base, CreatedAtMixin):
    __tablename__ = "mandatory_subscription_check_runs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    config_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mandatory_subscription_configs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    result: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (
        CheckConstraint("result IN ('pass','fail','partial','error')", name="result_valid"),
        Index("ix_subscription_runs_user_checked", "user_id", "checked_at"),
        Index("ix_subscription_runs_config_checked", "config_id", "checked_at"),
    )
