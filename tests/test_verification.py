"""Mocked-Telegram verification tests.

These tests do not contact Telegram. They prove the product logic for every
documented membership state, but they are not live Telegram verification.
"""

from __future__ import annotations

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
)

from pr_point.application.verification import (
    ChannelSubscriptionVerifier,
    GroupMembershipVerifier,
    VerificationStatus,
    verifier_for,
)
from pr_point.infrastructure.telegram import (
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
    classify_telegram_error,
)


class FakeGateway:
    def __init__(self, member: ChatMemberState, chat: ChatInfo | None = None, bot=None) -> None:
        self.member = member
        self.chat = chat or ChatInfo(1, "channel", "Channel", "channel", False)
        self.bot = bot or ChatMemberState("administrator", True, 42)

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        return self.member

    async def get_chat(self, chat_id: int) -> ChatInfo:
        return self.chat

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        return self.bot


def member(status: str, *, is_member: bool = False) -> ChatMemberState:
    return ChatMemberState(status=status, is_member=is_member, user_id=777)


@pytest.mark.parametrize("status", ["member", "administrator", "creator"])
async def test_channel_accepts_joined_statuses(status: str) -> None:
    outcome = await ChannelSubscriptionVerifier(FakeGateway(member(status))).verify_membership(
        1, 777
    )
    assert outcome.status is VerificationStatus.PASS
    assert outcome.member_status == status


@pytest.mark.parametrize("status", ["left", "kicked"])
async def test_channel_rejects_left_and_kicked(status: str) -> None:
    outcome = await ChannelSubscriptionVerifier(FakeGateway(member(status))).verify_membership(
        1, 777
    )
    assert not outcome.passed
    assert outcome.status is VerificationStatus.NOT_MEMBER
    assert not outcome.temporary
    assert not outcome.access_problem


async def test_restricted_requires_is_member_flag() -> None:
    joined = await ChannelSubscriptionVerifier(
        FakeGateway(member("restricted", is_member=True))
    ).verify_membership(1, 777)
    blocked = await ChannelSubscriptionVerifier(
        FakeGateway(member("restricted", is_member=False))
    ).verify_membership(1, 777)
    assert joined.status is VerificationStatus.PASS
    assert blocked.status is VerificationStatus.NOT_MEMBER


async def test_group_left_is_pending_and_never_awards() -> None:
    outcome = await GroupMembershipVerifier(FakeGateway(member("left"))).verify_membership(1, 777)
    assert outcome.status is VerificationStatus.PENDING_REQUEST
    assert not outcome.passed


async def test_group_member_passes() -> None:
    outcome = await GroupMembershipVerifier(FakeGateway(member("member"))).verify_membership(1, 777)
    assert outcome.status is VerificationStatus.PASS


async def test_bot_access_requires_administrator() -> None:
    admin = await ChannelSubscriptionVerifier(
        FakeGateway(member("member"), bot=member("administrator"))
    ).verify_bot_access(1)
    creator = await ChannelSubscriptionVerifier(
        FakeGateway(member("member"), bot=member("creator"))
    ).verify_bot_access(1)
    plain = await ChannelSubscriptionVerifier(
        FakeGateway(member("member"), bot=member("member"))
    ).verify_bot_access(1)
    kicked = await ChannelSubscriptionVerifier(
        FakeGateway(member("member"), bot=member("kicked"))
    ).verify_bot_access(1)
    assert admin.passed and creator.passed
    assert plain.status is VerificationStatus.BOT_NOT_ADMIN
    assert kicked.status is VerificationStatus.BOT_REMOVED


@pytest.mark.parametrize(
    ("chat_type", "category", "passes"),
    [
        ("channel", "channel", True),
        ("group", "group", True),
        ("supergroup", "group", True),
        ("group", "channel", False),
        ("channel", "group", False),
        ("private", "channel", False),
    ],
)
async def test_target_type_validation(chat_type: str, category: str, passes: bool) -> None:
    gateway = FakeGateway(member("member"), chat=ChatInfo(1, chat_type, None, None, False))
    _, outcome = await ChannelSubscriptionVerifier(gateway).resolve_target(1, category)
    assert outcome.passed is passes
    if not passes:
        assert not outcome.access_problem
        assert not outcome.temporary


async def test_verifier_factory_keeps_workflows_separate() -> None:
    gateway = FakeGateway(member("member"))
    assert isinstance(verifier_for("subscribe_channel", gateway), ChannelSubscriptionVerifier)
    assert isinstance(verifier_for("subscribe_group", gateway), GroupMembershipVerifier)
    with pytest.raises(ValueError):
        verifier_for("view_post", gateway)


@pytest.mark.parametrize(
    ("exc", "failure", "temporary"),
    [
        (TelegramRetryAfter(None, "Too Many Requests: retry after 7", 7), "rate_limited", True),
        (TelegramNetworkError(None, "connection reset"), "network", True),
        (TelegramServerError(None, "Bad Gateway"), "server", True),
        (TelegramNotFound(None, "Bad Request: chat not found"), "chat_not_found", False),
        (
            TelegramForbiddenError(None, "Forbidden: bot is not a member of the channel chat"),
            "bot_removed",
            False,
        ),
        (
            TelegramForbiddenError(None, "Forbidden: bot can't manage messages, not enough rights"),
            "bot_not_admin",
            False,
        ),
        (TelegramBadRequest(None, "Bad Request: peer_id_invalid"), "chat_not_found", False),
        (
            TelegramBadRequest(None, "Bad Request: participant_id_invalid"),
            "invalid_request",
            False,
        ),
        (TelegramBadRequest(None, "Bad Request: message is not modified"), "unknown", False),
    ],
)
def test_error_classification_is_contextual(exc: Exception, failure: str, temporary: bool) -> None:
    classified = classify_telegram_error(exc, method="getChatMember")
    assert classified.failure.value == failure
    assert classified.method == "getChatMember"
    assert classified.temporary is temporary


def test_retry_after_preserves_delay() -> None:
    classified = classify_telegram_error(
        TelegramRetryAfter(None, "Too Many Requests: retry after 7", 7),
        method="getChatMember",
    )
    assert classified.retry_after == 7
    outcome_error = TelegramCallError(
        TelegramFailure.RATE_LIMITED, method="getChatMember", retry_after=7
    )
    assert outcome_error.temporary
