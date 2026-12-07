"""Read-only access to economy settings used by financial services.

The ``settings`` table is the operator-controlled source of policy values. This
module keeps the referral-rate keys and their safe defaults in one place so the
campaign snapshot, settlement service, and tests cannot drift apart.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.infrastructure.db.models.platform_tables import Setting

logger = logging.getLogger(__name__)

REFERRAL_STANDARD_KEY = "economy.referral_standard_bps"
REFERRAL_PREMIUM_KEY = "economy.referral_premium_bps"
DEFAULT_REFERRAL_RATE_BPS = 1000
REFERRAL_RATE_MIN_BPS = 0
REFERRAL_RATE_MAX_BPS = 10_000


@dataclass(frozen=True, slots=True)
class ReferralRates:
    """The configured standard and Premium referral rates."""

    standard_bps: int = DEFAULT_REFERRAL_RATE_BPS
    premium_bps: int = DEFAULT_REFERRAL_RATE_BPS

    def for_premium(self, is_premium: bool) -> int:
        return self.premium_bps if is_premium else self.standard_bps


def _coerce_bps(value: object, *, key: str) -> int:
    """Return a validated basis-point value or the safe default.

    Invalid operator values never leak into money calculations. A boolean is
    rejected explicitly because ``bool`` is a subclass of ``int`` in Python.
    """
    candidate: int | None
    if isinstance(value, bool):
        candidate = None
    elif isinstance(value, int):
        candidate = value
    elif isinstance(value, str) and value.strip().isdigit():
        candidate = int(value.strip())
    else:
        candidate = None

    if candidate is None or not REFERRAL_RATE_MIN_BPS <= candidate <= REFERRAL_RATE_MAX_BPS:
        logger.warning("economy.setting_invalid key=%s", key)
        return DEFAULT_REFERRAL_RATE_BPS
    return candidate


async def load_referral_rates(session: AsyncSession) -> ReferralRates:
    """Load both referral rates in one query, falling back per missing key."""
    rows = (
        await session.execute(
            select(Setting.key, Setting.value).where(
                Setting.key.in_((REFERRAL_STANDARD_KEY, REFERRAL_PREMIUM_KEY))
            )
        )
    ).all()
    values = {key: value for key, value in rows}

    def rate_for(key: str) -> int:
        if key not in values:
            return DEFAULT_REFERRAL_RATE_BPS
        return _coerce_bps(values[key], key=key)

    return ReferralRates(
        standard_bps=rate_for(REFERRAL_STANDARD_KEY),
        premium_bps=rate_for(REFERRAL_PREMIUM_KEY),
    )
