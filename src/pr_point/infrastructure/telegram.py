"""Minimal Telegram adapter and error classification for Earn verification.

The adapter exists so handlers and verifiers never depend on aiogram types and
so every Telegram failure is classified by method and context instead of being
treated as a blanket permission failure.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
)

ALLOWED_MEMBER_STATUSES = frozenset({"member", "administrator", "creator"})
ADMIN_STATUSES = frozenset({"administrator", "creator"})


class TelegramFailure(StrEnum):
    CHAT_NOT_FOUND = "chat_not_found"
    BOT_NOT_ADMIN = "bot_not_admin"
    BOT_REMOVED = "bot_removed"
    RATE_LIMITED = "rate_limited"
    NETWORK = "network"
    SERVER = "server"
    INVALID_REQUEST = "invalid_request"
    UNKNOWN = "unknown"


TEMPORARY_FAILURES = frozenset(
    {TelegramFailure.RATE_LIMITED, TelegramFailure.NETWORK, TelegramFailure.SERVER}
)
ACCESS_FAILURES = frozenset(
    {TelegramFailure.CHAT_NOT_FOUND, TelegramFailure.BOT_NOT_ADMIN, TelegramFailure.BOT_REMOVED}
)


class TelegramCallError(RuntimeError):
    """A classified Telegram failure safe to map to a product response."""

    def __init__(
        self,
        failure: TelegramFailure,
        *,
        method: str,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"telegram {method} failed: {failure.value}")
        self.failure = failure
        self.method = method
        self.retry_after = retry_after

    @property
    def temporary(self) -> bool:
        return self.failure in TEMPORARY_FAILURES

    @property
    def access_problem(self) -> bool:
        return self.failure in ACCESS_FAILURES


@dataclass(frozen=True, slots=True)
class ChatMemberState:
    """One chat-member snapshot, including admin rights when Telegram sends them.

    ``getChatMember`` for an administrator returns a ``ChatMemberAdministrator``
    object with per-right booleans. They are recorded so advertiser preflight can
    explain what the bot may and may not do instead of treating every
    administrator as fully privileged.
    """

    status: str
    is_member: bool
    user_id: int
    can_manage_chat: bool = False
    can_invite_users: bool = False
    can_restrict_members: bool = False
    can_delete_messages: bool = False

    @property
    def is_admin(self) -> bool:
        return self.status in ADMIN_STATUSES

    @property
    def admin_rights(self) -> tuple[str, ...]:
        flags = (
            ("can_manage_chat", self.can_manage_chat),
            ("can_invite_users", self.can_invite_users),
            ("can_restrict_members", self.can_restrict_members),
            ("can_delete_messages", self.can_delete_messages),
        )
        return tuple(name for name, enabled in flags if enabled)


@dataclass(frozen=True, slots=True)
class ChatInfo:
    chat_id: int
    chat_type: str
    title: str | None
    username: str | None
    join_by_request: bool


@dataclass(frozen=True, slots=True)
class ChatBoostState:
    """Result of ``getUserChatBoosts`` for one user in one chat.

    An empty result means Telegram answered successfully and the user has no
    active boost. It is not the same as a permission or API failure.
    """

    chat_id: int
    user_id: int
    boost_count: int

    @property
    def has_boost(self) -> bool:
        return self.boost_count > 0


class TelegramGateway(Protocol):
    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState: ...

    async def get_chat(self, chat_id: int) -> ChatInfo: ...

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState: ...

    async def get_user_chat_boosts(self, chat_id: int, user_id: int) -> ChatBoostState: ...


def _message(exc: Exception) -> str:
    return str(exc).lower()


def classify_telegram_error(exc: Exception, *, method: str) -> TelegramCallError:
    """Classify an aiogram exception using the failing method and message."""
    text = _message(exc)
    if isinstance(exc, TelegramRetryAfter):
        return TelegramCallError(
            TelegramFailure.RATE_LIMITED, method=method, retry_after=exc.retry_after
        )
    if isinstance(exc, TelegramNetworkError):
        return TelegramCallError(TelegramFailure.NETWORK, method=method)
    if isinstance(exc, TelegramServerError):
        return TelegramCallError(TelegramFailure.SERVER, method=method)
    if isinstance(exc, TelegramNotFound):
        return TelegramCallError(TelegramFailure.CHAT_NOT_FOUND, method=method)
    if isinstance(exc, TelegramForbiddenError):
        if "kicked" in text or "not a member" in text or "bot was blocked" in text:
            return TelegramCallError(TelegramFailure.BOT_REMOVED, method=method)
        if (
            "not enough rights" in text
            or "administrator" in text
            or "chat_admin_required" in text
            or "member list is inaccessible" in text
        ):
            return TelegramCallError(TelegramFailure.BOT_NOT_ADMIN, method=method)
        if "chat not found" in text or "not found" in text:
            return TelegramCallError(TelegramFailure.CHAT_NOT_FOUND, method=method)
    if isinstance(exc, TelegramBadRequest):
        if "chat not found" in text or "peer_id_invalid" in text:
            return TelegramCallError(TelegramFailure.CHAT_NOT_FOUND, method=method)
        if (
            "chat_admin_required" in text
            or "not enough rights" in text
            or "member list is inaccessible" in text
            or "have no rights" in text
        ):
            return TelegramCallError(TelegramFailure.BOT_NOT_ADMIN, method=method)
        if "user not found" in text or "participant_id_invalid" in text:
            return TelegramCallError(TelegramFailure.INVALID_REQUEST, method=method)
    return TelegramCallError(TelegramFailure.UNKNOWN, method=method)


def _member_state(member: object) -> ChatMemberState:
    status = str(getattr(member, "status", "unknown"))
    explicit = getattr(member, "is_member", None)
    is_member = bool(explicit) if explicit is not None else status in ALLOWED_MEMBER_STATUSES
    user = getattr(member, "user", None)
    user_id = int(getattr(user, "id", 0))
    return ChatMemberState(
        status=status,
        is_member=is_member,
        user_id=user_id,
        can_manage_chat=bool(getattr(member, "can_manage_chat", False)),
        can_invite_users=bool(getattr(member, "can_invite_users", False)),
        can_restrict_members=bool(getattr(member, "can_restrict_members", False)),
        can_delete_messages=bool(getattr(member, "can_delete_messages", False)),
    )


class AiogramTelegramGateway:
    """Production adapter over an aiogram ``Bot``."""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        try:
            member = await self._bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        except Exception as exc:
            raise classify_telegram_error(exc, method="getChatMember") from exc
        return _member_state(member)

    async def get_chat(self, chat_id: int) -> ChatInfo:
        try:
            chat = await self._bot.get_chat(chat_id)
        except Exception as exc:
            raise classify_telegram_error(exc, method="getChat") from exc
        return ChatInfo(
            chat_id=int(chat.id),
            chat_type=str(chat.type),
            title=chat.title,
            username=chat.username,
            join_by_request=bool(getattr(chat, "join_by_request", False)),
        )

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        try:
            member = await self._bot.get_chat_member(chat_id=chat_id, user_id=self._bot.id)
        except Exception as exc:
            raise classify_telegram_error(exc, method="getChatMember") from exc
        return _member_state(member)

    async def get_user_chat_boosts(self, chat_id: int, user_id: int) -> ChatBoostState:
        try:
            result = await self._bot.get_user_chat_boosts(chat_id=chat_id, user_id=user_id)
        except Exception as exc:
            raise classify_telegram_error(exc, method="getUserChatBoosts") from exc
        boosts = getattr(result, "boosts", None) or ()
        return ChatBoostState(chat_id=chat_id, user_id=user_id, boost_count=len(boosts))
