"""Separate channel-subscription and group-membership verifiers.

Both verifiers use the official ``getChatMember`` result but interpret it for
their own workflow. A join request is never treated as admitted membership.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pr_point.infrastructure.telegram import (
    ADMIN_STATUSES,
    ChatInfo,
    TelegramCallError,
    TelegramFailure,
    TelegramGateway,
)


class VerificationStatus(StrEnum):
    PASS = "pass"
    NOT_MEMBER = "not_member"
    PENDING_REQUEST = "pending_request"
    BOT_NOT_ADMIN = "bot_not_admin"
    CHAT_NOT_FOUND = "chat_not_found"
    BOT_REMOVED = "bot_removed"
    RATE_LIMITED = "rate_limited"
    TEMPORARY_FAILURE = "temporary_failure"
    INVALID_REQUEST = "invalid_request"
    PERMANENT_FAILURE = "permanent_failure"

    @property
    def passed(self) -> bool:
        return self is VerificationStatus.PASS

    @property
    def temporary(self) -> bool:
        return self in {
            VerificationStatus.RATE_LIMITED,
            VerificationStatus.TEMPORARY_FAILURE,
        }

    @property
    def access_problem(self) -> bool:
        return self in {
            VerificationStatus.BOT_NOT_ADMIN,
            VerificationStatus.CHAT_NOT_FOUND,
            VerificationStatus.BOT_REMOVED,
        }


@dataclass(frozen=True, slots=True)
class VerificationOutcome:
    status: VerificationStatus
    member_status: str | None = None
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

    def as_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"result": self.status.value}
        if self.member_status is not None:
            payload["member_status"] = self.member_status
        if self.retry_after is not None:
            payload["retry_after"] = self.retry_after
        if self.detail is not None:
            payload["detail"] = self.detail
        return payload


def _from_call_error(exc: TelegramCallError) -> VerificationOutcome:
    mapping = {
        TelegramFailure.CHAT_NOT_FOUND: VerificationStatus.CHAT_NOT_FOUND,
        TelegramFailure.BOT_NOT_ADMIN: VerificationStatus.BOT_NOT_ADMIN,
        TelegramFailure.BOT_REMOVED: VerificationStatus.BOT_REMOVED,
        TelegramFailure.RATE_LIMITED: VerificationStatus.RATE_LIMITED,
        TelegramFailure.NETWORK: VerificationStatus.TEMPORARY_FAILURE,
        TelegramFailure.SERVER: VerificationStatus.TEMPORARY_FAILURE,
        TelegramFailure.INVALID_REQUEST: VerificationStatus.INVALID_REQUEST,
        TelegramFailure.UNKNOWN: VerificationStatus.PERMANENT_FAILURE,
    }
    return VerificationOutcome(
        status=mapping[exc.failure],
        retry_after=exc.retry_after,
        detail=exc.failure.value,
    )


class SubscriptionVerifier:
    """Shared logic that intentionally has no settlement side effects."""

    def __init__(self, gateway: TelegramGateway) -> None:
        self._gateway = gateway

    async def verify_membership(self, chat_id: int, user_id: int) -> VerificationOutcome:
        try:
            member = await self._gateway.get_chat_member(chat_id, user_id)
        except TelegramCallError as exc:
            return _from_call_error(exc)

        status = member.status
        if status in {"member", "administrator", "creator"}:
            return VerificationOutcome(VerificationStatus.PASS, member_status=status)
        if status == "restricted":
            if member.is_member:
                return VerificationOutcome(VerificationStatus.PASS, member_status=status)
            return VerificationOutcome(VerificationStatus.NOT_MEMBER, member_status=status)
        if status == "left":
            return self._left_result()
        if status == "kicked":
            return VerificationOutcome(
                VerificationStatus.NOT_MEMBER, member_status=status, detail="kicked"
            )
        return VerificationOutcome(
            VerificationStatus.PERMANENT_FAILURE, member_status=status, detail="unknown_status"
        )

    def _left_result(self) -> VerificationOutcome:
        return VerificationOutcome(VerificationStatus.NOT_MEMBER, member_status="left")

    async def verify_bot_access(self, chat_id: int) -> VerificationOutcome:
        try:
            member = await self._gateway.get_bot_chat_member(chat_id)
        except TelegramCallError as exc:
            return _from_call_error(exc)
        if member.status in ADMIN_STATUSES:
            return VerificationOutcome(VerificationStatus.PASS, member_status=member.status)
        if member.status == "kicked":
            return VerificationOutcome(VerificationStatus.BOT_REMOVED, member_status=member.status)
        return VerificationOutcome(VerificationStatus.BOT_NOT_ADMIN, member_status=member.status)

    async def resolve_target(
        self, chat_id: int, expected_type: str
    ) -> tuple[ChatInfo, VerificationOutcome]:
        try:
            chat = await self._gateway.get_chat(chat_id)
        except TelegramCallError as exc:
            return ChatInfo(chat_id, "unknown", None, None, False), _from_call_error(exc)
        expected = {expected_type}
        if expected_type == "group":
            expected = {"group", "supergroup"}
        if chat.chat_type not in expected:
            return chat, VerificationOutcome(
                VerificationStatus.PERMANENT_FAILURE,
                detail=f"target_type_mismatch:{chat.chat_type}",
            )
        return chat, VerificationOutcome(VerificationStatus.PASS)


class ChannelSubscriptionVerifier(SubscriptionVerifier):
    """Channel workflow: left/kicked mean the user is not subscribed."""

    category = "channel"
    task_type = "subscribe_channel"


class GroupMembershipVerifier(SubscriptionVerifier):
    """Group workflow: a left status may also mean a pending join request."""

    category = "group"
    task_type = "subscribe_group"

    def _left_result(self) -> VerificationOutcome:
        return VerificationOutcome(
            VerificationStatus.PENDING_REQUEST,
            member_status="left",
            detail="join_request_unverified",
        )


def verifier_for(task_type: str, gateway: TelegramGateway) -> SubscriptionVerifier:
    if task_type == ChannelSubscriptionVerifier.task_type:
        return ChannelSubscriptionVerifier(gateway)
    if task_type == GroupMembershipVerifier.task_type:
        return GroupMembershipVerifier(gateway)
    raise ValueError(f"unsupported task type: {task_type}")
