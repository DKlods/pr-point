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

POINTS_PER_STAR_KEY = "economy.points_per_star"
WAIVER_MIN_STARS_KEY = "economy.waiver_min_stars"
WAIVER_HOURS_KEY = "economy.waiver_hours"
DEFAULT_POINTS_PER_STAR = 10
DEFAULT_WAIVER_MIN_STARS = 50
DEFAULT_WAIVER_HOURS = 24
POINTS_PER_STAR_MAX = 1_000_000
WAIVER_HOURS_MAX = 24 * 365


@dataclass(frozen=True, slots=True)
class ReferralRates:
    """The configured standard and Premium referral rates."""

    standard_bps: int = DEFAULT_REFERRAL_RATE_BPS
    premium_bps: int = DEFAULT_REFERRAL_RATE_BPS

    def for_premium(self, is_premium: bool) -> int:
        return self.premium_bps if is_premium else self.standard_bps


@dataclass(frozen=True, slots=True)
class StarsPolicy:
    """Integer-only Stars conversion and fee-waiver policy."""

    points_per_star: int = DEFAULT_POINTS_PER_STAR
    waiver_min_stars: int = DEFAULT_WAIVER_MIN_STARS
    waiver_hours: int = DEFAULT_WAIVER_HOURS

    def points_for(self, stars_amount: int) -> int:
        return stars_amount * self.points_per_star

    def grants_waiver(self, stars_amount: int) -> bool:
        return stars_amount >= self.waiver_min_stars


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


def _coerce_non_negative_int(
    value: object,
    *,
    key: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    """Return a bounded integer setting or the documented safe default."""
    candidate: int | None
    if isinstance(value, bool):
        candidate = None
    elif isinstance(value, int):
        candidate = value
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        candidate = int(value.strip())
    else:
        candidate = None

    if candidate is None or not minimum <= candidate <= maximum:
        logger.warning("economy.setting_invalid key=%s", key)
        return default
    return candidate


async def load_stars_policy(session: AsyncSession) -> StarsPolicy:
    """Load Stars conversion and waiver settings with per-key safe defaults."""
    rows = (
        await session.execute(
            select(Setting.key, Setting.value).where(
                Setting.key.in_((POINTS_PER_STAR_KEY, WAIVER_MIN_STARS_KEY, WAIVER_HOURS_KEY))
            )
        )
    ).all()
    values = {key: value for key, value in rows}

    return StarsPolicy(
        points_per_star=_coerce_non_negative_int(
            values.get(POINTS_PER_STAR_KEY),
            key=POINTS_PER_STAR_KEY,
            default=DEFAULT_POINTS_PER_STAR,
            minimum=1,
            maximum=POINTS_PER_STAR_MAX,
        ),
        waiver_min_stars=_coerce_non_negative_int(
            values.get(WAIVER_MIN_STARS_KEY),
            key=WAIVER_MIN_STARS_KEY,
            default=DEFAULT_WAIVER_MIN_STARS,
            minimum=1,
            maximum=POINTS_PER_STAR_MAX,
        ),
        waiver_hours=_coerce_non_negative_int(
            values.get(WAIVER_HOURS_KEY),
            key=WAIVER_HOURS_KEY,
            default=DEFAULT_WAIVER_HOURS,
            minimum=1,
            maximum=WAIVER_HOURS_MAX,
        ),
    )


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
