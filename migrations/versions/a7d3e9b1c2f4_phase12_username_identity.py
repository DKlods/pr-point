"""phase 12 username identity safety

Revision ID: a7d3e9b1c2f4
Revises: f1a2b3c4d5e6
Create Date: 2026-12-18 00:00:00.000000

Adds the durable owner-verified username snapshot and staleness flag used by
auto sources. A channel rename or a post update without a public username must
never silently reuse the stored username: the source becomes stale and new
ingestion, task creation, task rendering, and Starts are blocked until the owner
re-verifies the canonical chat id explicitly.

Existing rows are backfilled from their stored username so already-connected
sources keep operating until an observed identity mismatch occurs.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3e9b1c2f4"
down_revision: str | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "auto_source_connections",
        sa.Column("verified_username", sa.Text(), nullable=True),
    )
    op.add_column(
        "auto_source_connections",
        sa.Column("username_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "auto_source_connections",
        sa.Column(
            "username_stale",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_auto_source_connections_verified_username_format"),
        "auto_source_connections",
        "verified_username IS NULL OR verified_username ~ '^[A-Za-z0-9_]{4,32}$'",
    )
    op.execute(
        "UPDATE auto_source_connections "
        "SET verified_username = username, "
        "username_verified_at = COALESCE(membership_observed_at, updated_at, now()) "
        "WHERE verified_username IS NULL"
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_auto_source_connections_verified_username_format"),
        "auto_source_connections",
        type_="check",
    )
    op.drop_column("auto_source_connections", "username_stale")
    op.drop_column("auto_source_connections", "username_verified_at")
    op.drop_column("auto_source_connections", "verified_username")
