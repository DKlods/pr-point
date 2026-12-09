"""phase 10 Stars packages and payment anomaly events

Revision ID: b3f6a1c9d2e4
Revises: e7a4c2d9b1f6
Create Date: 2026-12-08 00:00:00.000000

The Phase 10 schema already existed: star packages, orders, refund operations,
payment events, and fee waivers were created by the initial migration. This
revision seeds the operator-configurable default packages and widens the
payment event type to allow a durable anomaly row. No money column changes.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b3f6a1c9d2e4"
down_revision: str | None = "e7a4c2d9b1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_PACKAGES: tuple[tuple[str, int, int, int], ...] = (
    ("stars_50", 50, 500, 1),
    ("stars_100", 100, 1000, 2),
    ("stars_250", 250, 2500, 3),
    ("stars_500", 500, 5000, 4),
    ("stars_1000", 1000, 10000, 5),
)


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_payment_events_event_type_valid"), "payment_events", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_payment_events_event_type_valid"),
        "payment_events",
        "event_type IN ('pre_checkout','successful_payment','refund','chargeback','anomaly')",
    )

    packages = ", ".join(
        f"('{code}', {stars}, {points}, {sort_order})"
        for code, stars, points, sort_order in DEFAULT_PACKAGES
    )
    op.execute(
        f"""
        INSERT INTO star_packages (code, stars_amount, points_amount, sort_order)
        VALUES {packages}
        ON CONFLICT (code) DO NOTHING
        """
    )


def downgrade() -> None:
    codes = ", ".join(f"'{code}'" for code, _, _, _ in DEFAULT_PACKAGES)
    op.execute(f"DELETE FROM star_packages WHERE code IN ({codes})")
    # Anomaly rows cannot satisfy the narrower constraint, so downgrade removes
    # only the diagnostic rows this revision introduced.
    op.execute("DELETE FROM payment_events WHERE event_type = 'anomaly'")
    op.drop_constraint(
        op.f("ck_payment_events_event_type_valid"), "payment_events", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_payment_events_event_type_valid"),
        "payment_events",
        "event_type IN ('pre_checkout','successful_payment','refund','chargeback')",
    )
