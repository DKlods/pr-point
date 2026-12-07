"""widen cheque key version to integer

Revision ID: e7a4c2d9b1f6
Revises: c4e1a9b7d2f0
Create Date: 2026-12-06 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7a4c2d9b1f6"
down_revision: str | None = "c4e1a9b7d2f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The documented key-version contract is 0..65535. PostgreSQL SMALLINT
    # tops out at 32767, so widen the column without rewriting any rows.
    op.alter_column(
        "cheques",
        "code_key_version",
        existing_type=sa.SmallInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )


def downgrade() -> None:
    # Fails rather than truncating if a row uses a version above 32767.
    op.alter_column(
        "cheques",
        "code_key_version",
        existing_type=sa.Integer(),
        type_=sa.SmallInteger(),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
        postgresql_using="code_key_version::smallint",
    )
