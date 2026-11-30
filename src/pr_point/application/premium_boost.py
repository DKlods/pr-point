"""``premium_boost`` verification through ``getUserChatBoosts``.

``is_premium`` is an eligibility filter only. A Premium subscription does not
prove that the user boosted the target channel; only a positive
``getUserChatBoosts`` result does. Permission errors, rate limits, and network
failures never settle and never silently switch to manual mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pr_point.infrastructure.telegram import (
    ChatBoostState,
    TelegramCallError,
    TelegramFailure,
    TelegramGateway,
)


class BoostVerificationStatus(StrEnum):
    PASS = "pass"
    NO_BOOST = "no_boost"
    BOT_NOT_ADMIN = "bot_not_admin"
    BOT_REMOVED = "bot_removed"
    CHAT_NOT_FOUND = "chat_not_found"
    RATE_LIMITED = "rate_limited"
    TEMPORARY_FAILURE = "temporary_failure"
    INVALID_REQUEST = "invalid_request"
    PERMANENT_FAILURE = "permanent_failure"

    @property
    def passed(self) -> bool:
        return self is BoostVerificationStatus.PASS

    @property
    def temporary(self) -> bool:
        return self in {
            BoostVerificationStatus.RATE_LIMITED,
            BoostVerificationStatus.TEMPORARY_FAILURE,
        }

    @property
    def access_problem(self) -> bool:
        return self in {
            BoostVerificationStatus.BOT_NOT_ADMIN,
            BoostVerificationStatus.BOT_REMOVED,
            BoostVerificationStatus.CHAT_NOT_FOUND,
        }


@dataclass(frozen=True, slots=True)
class BoostOutcome:
    status: BoostVerificationStatus
    boost_count: int = 0
    retry_after: int | None = None
    detail: str | None = None

    @property
    def passed(self) -> bool:
        return self.status.passed

    @property
    def temporary(self) -> bool:
        return self.status.temporary

    @property
    def access_problem(self) -> bool:
        return self.status.access_problem

    def as_payload(self, *, user_is_premium: bool) -> dict[str, object]:
        return {
            "result": self.status.value,
            "method": "get_user_chat_boosts",
            "boost_count": self.boost_count,
            "is_premium_eligibility_only": user_is_premium,
            "detail": self.detail,
        }


def _from_call_error(exc: TelegramCallError) -> BoostOutcome:
    mapping = {
        TelegramFailure.CHAT_NOT_FOUND: BoostVerificationStatus.CHAT_NOT_FOUND,
        TelegramFailure.BOT_NOT_ADMIN: BoostVerificationStatus.BOT_NOT_ADMIN,
        TelegramFailure.BOT_REMOVED: BoostVerificationStatus.BOT_REMOVED,
        TelegramFailure.RATE_LIMITED: BoostVerificationStatus.RATE_LIMITED,
        TelegramFailure.NETWORK: BoostVerificationStatus.TEMPORARY_FAILURE,
        TelegramFailure.SERVER: BoostVerificationStatus.TEMPORARY_FAILURE,
        TelegramFailure.INVALID_REQUEST: BoostVerificationStatus.INVALID_REQUEST,
        TelegramFailure.UNKNOWN: BoostVerificationStatus.PERMANENT_FAILURE,
    }
    return BoostOutcome(
        status=mapping[exc.failure],
        retry_after=exc.retry_after,
        detail=exc.failure.value,
    )


class BoostVerifier:
    """Read-only boost check; callers decide whether to settle."""

    def __init__(self, gateway: TelegramGateway) -> None:
        self._gateway = gateway

    async def verify(self, chat_id: int, user_id: int) -> BoostOutcome:
        try:
            state: ChatBoostState = await self._gateway.get_user_chat_boosts(chat_id, user_id)
        except TelegramCallError as exc:
            return _from_call_error(exc)
        if state.has_boost:
            return BoostOutcome(
                BoostVerificationStatus.PASS,
                boost_count=state.boost_count,
                detail="boost_present",
            )
        return BoostOutcome(
            BoostVerificationStatus.NO_BOOST,
            boost_count=0,
            detail="no_active_boost",
        )


__all__ = ["BoostOutcome", "BoostVerificationStatus", "BoostVerifier"]
