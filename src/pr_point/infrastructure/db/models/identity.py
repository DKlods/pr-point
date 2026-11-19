"""Identity tables: levels, users, preferences."""

from __future__ import annotations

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
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pr_point.domain.enums import LocaleSource, UserRole, UserStatus
from pr_point.infrastructure.db.base import Base, enum_type
from pr_point.infrastructure.db.mixins import TimestampMixin


class Level(Base, TimestampMixin):
    __tablename__ = "levels"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name_message_key: Mapped[str] = mapped_column(Text, nullable=False)
    description_message_key: Mapped[str] = mapped_column(Text, nullable=False)
    threshold_completed_tasks: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    benefits: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    __table_args__ = (
        CheckConstraint("threshold_completed_tasks >= 0", name="threshold_non_negative"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    locale: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'ru'"))
    locale_source: Mapped[LocaleSource] = mapped_column(
        enum_type(LocaleSource, "locale_source"),
        nullable=False,
        server_default=text("'fallback'"),
        default=LocaleSource.FALLBACK,
    )
    country_code: Mapped[str | None] = mapped_column(CHAR(2), nullable=True)
    country_selected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_premium: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    premium_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    role: Mapped[UserRole] = mapped_column(
        enum_type(UserRole, "user_role"),
        nullable=False,
        server_default=text("'user'"),
        default=UserRole.USER,
    )
    status: Mapped[UserStatus] = mapped_column(
        enum_type(UserStatus, "user_status"),
        nullable=False,
        server_default=text("'active'"),
        default=UserStatus.ACTIVE,
    )
    status_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_changed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    referral_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    referred_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    referral_bound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_level_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("levels.id", ondelete="RESTRICT"), nullable=True
    )
    completed_tasks_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    anonymized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("telegram_id > 0", name="telegram_id_positive"),
        CheckConstraint(
            "referred_by_user_id IS NULL OR referred_by_user_id <> id",
            name="not_self_referred",
        ),
        CheckConstraint("completed_tasks_count >= 0", name="completed_tasks_non_negative"),
        CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name="country_code_format",
        ),
        Index("ix_users_status", "status"),
        Index("ix_users_role", "role"),
        Index("ix_users_referred_by_user_id", "referred_by_user_id"),
        Index("ix_users_created_at", "created_at"),
    )


Index("ix_users_username_lower", func.lower(User.username))


class UserPreference(Base):
    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    notify_task_updates: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    notify_reviews: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    notify_payments: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    notify_marketing: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    hide_premium_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    preferred_page_size: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("10")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint("preferred_page_size BETWEEN 1 AND 50", name="page_size_range"),
    )
