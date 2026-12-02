"""phase 7 campaign management

Revision ID: 9f2c7a1b4d6e
Revises: 596c41844c6d
Create Date: 2026-12-02 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9f2c7a1b4d6e"
down_revision: str | None = "596c41844c6d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("creation_key", sa.String(length=64), nullable=True))
    op.add_column(
        "campaigns",
        sa.Column("cancellation_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint("uq_campaigns_creation_key", "campaigns", ["creation_key"])


def downgrade() -> None:
    op.drop_constraint("uq_campaigns_creation_key", "campaigns", type_="unique")
    op.drop_column("campaigns", "cancellation_requested_at")
    op.drop_column("campaigns", "creation_key")
