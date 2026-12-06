"""cheque key version

Revision ID: c4e1a9b7d2f0
Revises: 9f2c7a1b4d6e
Create Date: 2026-12-05 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e1a9b7d2f0"
down_revision: str | None = "9f2c7a1b4d6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing rows predate key versioning and use the original CHEQUE_SECRET
    # derivation, which is version 0.
    op.add_column(
        "cheques",
        sa.Column(
            "code_key_version",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_check_constraint(
        "ck_cheques_code_key_version_non_negative",
        "cheques",
        "code_key_version >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_cheques_code_key_version_non_negative", "cheques", type_="check"
    )
    op.drop_column("cheques", "code_key_version")
