"""phase 12 auto tasks from public channels

Revision ID: f1a2b3c4d5e6
Revises: b3f6a1c9d2e4
Create Date: 2026-12-16 00:00:00.000000

This revision adds the durable source-connection, source-post identity, bounded
work queue, and bot-scoped Telegram inbox used by Phase 12. It does not modify
or delete any prior migration. Existing manual campaign behavior is unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f1a2b3c4d5e6"
down_revision: str | None = "b3f6a1c9d2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTO_SOURCE_STATUS = ("pending", "active", "disabled")
AUTO_WORK_STATUS = (
    "pending",
    "processing",
    "task_created",
    "deferred_queue_full",
    "cancelled",
    "expired",
    "skipped",
    "failed",
)


def _create_enum_types() -> None:
    bind = op.get_bind()
    postgresql.ENUM(*AUTO_SOURCE_STATUS, name="auto_source_status").create(
        bind, checkfirst=True
    )
    postgresql.ENUM(*AUTO_WORK_STATUS, name="auto_work_status").create(bind, checkfirst=True)


def _drop_enum_types() -> None:
    bind = op.get_bind()
    postgresql.ENUM(*AUTO_WORK_STATUS, name="auto_work_status").drop(bind, checkfirst=True)
    postgresql.ENUM(*AUTO_SOURCE_STATUS, name="auto_source_status").drop(bind, checkfirst=True)


def upgrade() -> None:
    _create_enum_types()

    op.create_table(
        "auto_source_connections",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                *AUTO_SOURCE_STATUS, name="auto_source_status", create_type=False
            ),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "ingestion_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "bot_member_status",
            sa.Text(),
            server_default=sa.text("'unknown'"),
            nullable=False,
        ),
        sa.Column(
            "bot_is_member", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("membership_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_membership_update_id", sa.BigInteger(), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "telegram_chat_id < 0",
            name=op.f("ck_auto_source_connections_chat_id_negative"),
        ),
        sa.CheckConstraint(
            "username ~ '^[A-Za-z0-9_]{4,32}$'",
            name=op.f("ck_auto_source_connections_username_format"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_auto_source_connections_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auto_source_connections")),
        sa.UniqueConstraint(
            "telegram_chat_id",
            name=op.f("uq_auto_source_connections_telegram_chat_id"),
        ),
    )
    op.create_index(
        "ix_auto_sources_owner_status",
        "auto_source_connections",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_auto_sources_ingestion",
        "auto_source_connections",
        ["ingestion_enabled", "status"],
        unique=False,
    )

    op.create_table(
        "auto_source_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("request_id", sa.BigInteger(), nullable=False),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("requested_by_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "request_chat_is_created",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "request_bot_is_member",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "request_chat_is_channel",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "issued_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("selected_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("connection_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "request_bot_is_member",
            name=op.f("ck_auto_source_requests_request_membership_only"),
        ),
        sa.CheckConstraint(
            "request_chat_is_channel",
            name=op.f("ck_auto_source_requests_request_channel_only"),
        ),
        sa.CheckConstraint(
            "request_chat_is_created",
            name=op.f("ck_auto_source_requests_request_creation_only"),
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["auto_source_connections.id"],
            name=op.f("fk_auto_source_requests_connection_id_auto_source_connections"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_auto_source_requests_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auto_source_requests")),
        sa.UniqueConstraint(
            "bot_id", "request_id", name="uq_auto_source_request_bot"
        ),
    )
    op.create_index(
        "ix_auto_source_requests_owner_issued",
        "auto_source_requests",
        ["owner_id", "issued_at"],
        unique=False,
    )

    op.create_table(
        "auto_source_posts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_connection_id", sa.BigInteger(), nullable=False),
        sa.Column("source_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("source_message_id", sa.BigInteger(), nullable=False),
        sa.Column("source_username", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "discovered",
                "task_created",
                "skipped",
                "failed",
                "support_review",
                name="auto_post_status",
                create_type=False,
            ),
            server_default=sa.text("'discovered'"),
            nullable=False,
        ),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_edit_update_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revision >= 1", name=op.f("ck_auto_source_posts_revision_positive")
        ),
        sa.ForeignKeyConstraint(
            ["source_connection_id"],
            ["auto_source_connections.id"],
            name=op.f("fk_auto_source_posts_source_connection_id_auto_source_connections"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auto_source_posts")),
        sa.UniqueConstraint(
            "source_chat_id", "source_message_id", name="uq_auto_source_post"
        ),
    )
    op.create_index(
        "ix_auto_source_posts_connection_seen",
        "auto_source_posts",
        ["source_connection_id", "first_seen_at"],
        unique=False,
    )
    op.create_index(
        "ix_auto_source_posts_status_seen",
        "auto_source_posts",
        ["status", "first_seen_at"],
        unique=False,
    )

    op.add_column(
        "auto_campaigns", sa.Column("source_connection_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "auto_campaigns",
        sa.Column(
            "queue_epoch", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
    )
    op.add_column(
        "auto_campaigns",
        sa.Column("capacity_notice_last_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "auto_campaigns",
        sa.Column(
            "capacity_dropped_total",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_auto_campaigns_queue_epoch_non_negative"),
        "auto_campaigns",
        "queue_epoch >= 0",
    )
    op.create_check_constraint(
        op.f("ck_auto_campaigns_capacity_dropped_non_negative"),
        "auto_campaigns",
        "capacity_dropped_total >= 0",
    )
    op.create_foreign_key(
        op.f("fk_auto_campaigns_source_connection_id_auto_source_connections"),
        "auto_campaigns",
        "auto_source_connections",
        ["source_connection_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_auto_campaigns_connection_active",
        "auto_campaigns",
        ["source_connection_id", "is_active"],
        unique=False,
    )
    op.create_index(
        "auto_campaigns_one_active_per_source",
        "auto_campaigns",
        ["source_chat_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )

    op.create_table(
        "auto_campaign_work",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("auto_campaign_id", sa.BigInteger(), nullable=False),
        sa.Column("source_post_id", sa.BigInteger(), nullable=False),
        sa.Column("task_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                *AUTO_WORK_STATUS, name="auto_work_status", create_type=False
            ),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("queue_epoch", sa.Integer(), nullable=False),
        sa.Column(
            "attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deferral_origin_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.Column("terminal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "attempt_count >= 0", name=op.f("ck_auto_campaign_work_attempt_count_non_negative")
        ),
        sa.CheckConstraint(
            "queue_epoch >= 0", name=op.f("ck_auto_campaign_work_queue_epoch_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["auto_campaign_id"],
            ["auto_campaigns.id"],
            name=op.f("fk_auto_campaign_work_auto_campaign_id_auto_campaigns"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_post_id"],
            ["auto_source_posts.id"],
            name=op.f("fk_auto_campaign_work_source_post_id_auto_source_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name=op.f("fk_auto_campaign_work_task_id_tasks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auto_campaign_work")),
        sa.UniqueConstraint("auto_campaign_id", "source_post_id", name="uq_auto_work_source"),
        sa.UniqueConstraint("task_id", name=op.f("uq_auto_campaign_work_task_id")),
    )
    op.create_index(
        "ix_auto_work_due", "auto_campaign_work", ["status", "next_attempt_at"], unique=False
    )
    op.create_index(
        "ix_auto_work_campaign_status",
        "auto_campaign_work",
        ["auto_campaign_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_auto_work_lease", "auto_campaign_work", ["status", "lease_expires_at"], unique=False
    )

    op.add_column("tasks", sa.Column("target_url", sa.Text(), nullable=True))
    op.add_column("tasks", sa.Column("source_chat_id", sa.BigInteger(), nullable=True))
    op.add_column("tasks", sa.Column("source_message_id", sa.BigInteger(), nullable=True))
    op.add_column("tasks", sa.Column("source_revision", sa.Integer(), nullable=True))
    op.add_column("tasks", sa.Column("source_post_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_tasks_source_post_id_auto_source_posts"),
        "tasks",
        "auto_source_posts",
        ["source_post_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_tasks_source_post", "tasks", ["source_post_id"], unique=False)

    op.create_table(
        "telegram_update_inbox",
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("update_id", sa.BigInteger(), nullable=False),
        sa.Column("update_type", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'processing'"), nullable=False
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('processing','processed','failed')",
            name=op.f("ck_telegram_update_inbox_status_valid"),
        ),
        sa.PrimaryKeyConstraint("bot_id", "update_id", name=op.f("pk_telegram_update_inbox")),
    )
    op.create_index(
        "ix_telegram_update_inbox_status",
        "telegram_update_inbox",
        ["status", "received_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_update_inbox_status", table_name="telegram_update_inbox")
    op.drop_table("telegram_update_inbox")

    op.drop_index("ix_tasks_source_post", table_name="tasks")
    op.drop_constraint(
        op.f("fk_tasks_source_post_id_auto_source_posts"), "tasks", type_="foreignkey"
    )
    op.drop_column("tasks", "source_post_id")
    op.drop_column("tasks", "source_revision")
    op.drop_column("tasks", "source_message_id")
    op.drop_column("tasks", "source_chat_id")
    op.drop_column("tasks", "target_url")

    op.drop_index("ix_auto_work_lease", table_name="auto_campaign_work")
    op.drop_index("ix_auto_work_campaign_status", table_name="auto_campaign_work")
    op.drop_index("ix_auto_work_due", table_name="auto_campaign_work")
    op.drop_table("auto_campaign_work")

    op.drop_index("auto_campaigns_one_active_per_source", table_name="auto_campaigns")
    op.drop_index("ix_auto_campaigns_connection_active", table_name="auto_campaigns")
    op.drop_constraint(
        op.f("fk_auto_campaigns_source_connection_id_auto_source_connections"),
        "auto_campaigns",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_auto_campaigns_capacity_dropped_non_negative"),
        "auto_campaigns",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_auto_campaigns_queue_epoch_non_negative"), "auto_campaigns", type_="check"
    )
    op.drop_column("auto_campaigns", "capacity_dropped_total")
    op.drop_column("auto_campaigns", "capacity_notice_last_at")
    op.drop_column("auto_campaigns", "queue_epoch")
    op.drop_column("auto_campaigns", "source_connection_id")

    op.drop_index("ix_auto_source_posts_status_seen", table_name="auto_source_posts")
    op.drop_index("ix_auto_source_posts_connection_seen", table_name="auto_source_posts")
    op.drop_table("auto_source_posts")

    op.drop_index("ix_auto_source_requests_owner_issued", table_name="auto_source_requests")
    op.drop_table("auto_source_requests")

    op.drop_index("ix_auto_sources_ingestion", table_name="auto_source_connections")
    op.drop_index("ix_auto_sources_owner_status", table_name="auto_source_connections")
    op.drop_table("auto_source_connections")

    _drop_enum_types()
