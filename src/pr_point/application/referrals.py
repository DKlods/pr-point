"""Referral overview read model and deep-link formatting.

Referral rewards are created only by settlement. This module is read-only and
reports the invited-user count plus paid and accrued reward totals so the
account UI can distinguish spendable earnings from non-spendable accruals.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import ReferralRewardStatus
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.referral import ReferralReward


@dataclass(frozen=True, slots=True)
class ReferralOverview:
    referral_code: str
    invited_count: int
    paid_points: int
    accrued_points: int


def build_referral_link(bot_username: str, referral_code: str) -> str:
    """Return the canonical Telegram referral deep link."""
    return f"https://t.me/{bot_username}?start=ref_{referral_code}"


async def referral_overview_for_user(session: AsyncSession, user: User) -> ReferralOverview:
    """Build the overview for an already-loaded user without a second lookup."""
    invited_count = int(
        (
            await session.execute(
                select(func.count()).select_from(User).where(User.referred_by_user_id == user.id)
            )
        ).scalar_one()
    )
    totals = {
        status: int(total)
        for status, total in (
            await session.execute(
                select(
                    ReferralReward.status,
                    func.coalesce(func.sum(ReferralReward.reward_amount), 0),
                )
                .where(
                    ReferralReward.referrer_id == user.id,
                    ReferralReward.status.in_(
                        (ReferralRewardStatus.PAID, ReferralRewardStatus.ACCRUED)
                    ),
                )
                .group_by(ReferralReward.status)
            )
        ).all()
    }
    return ReferralOverview(
        referral_code=user.referral_code,
        invited_count=invited_count,
        paid_points=totals.get(ReferralRewardStatus.PAID, 0),
        accrued_points=totals.get(ReferralRewardStatus.ACCRUED, 0),
    )


async def get_referral_overview(session: AsyncSession, user_id: int) -> ReferralOverview:
    user = await session.get(User, user_id)
    if user is None:
        raise ValueError(f"user {user_id} does not exist")
    return await referral_overview_for_user(session, user)
