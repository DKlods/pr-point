"""Telegram target preflight for advertiser campaigns.

The preflight runs **outside** the funding transaction: Telegram calls can be
slow and must never hold database locks. The resulting approval is an ordinary
in-process dataclass. It is **not** cryptographically signed; it is trusted only
because the funding service revalidates every field against the persisted
campaign and a short time window before it reserves any Points. A caller that can
fabricate an approval in-process is already trusted application code, so the
security boundary is that revalidation, not the object itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pr_point.domain.enums import TaskType, VerifierMode
from pr_point.infrastructure.telegram import (
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
    TelegramGateway,
)

PREFLIGHT_TASK_TYPES: frozenset[TaskType] = frozenset(
    {
        TaskType.SUBSCRIBE_CHANNEL,
        TaskType.SUBSCRIBE_GROUP,
        TaskType.REACTION,
        TaskType.PREMIUM_BOOST,
    }
)
TARGET_PREFLIGHT_TTL_SECONDS = 600
PREFLIGHT_CLOCK_SKEW_SECONDS = 120
_URL_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")
_URL_RESERVED_PATHS = frozenset(
    {
        "addemoji",
        "addstickers",
        "c",
        "iv",
        "joinchat",
        "proxy",
        "s",
        "setlanguage",
        "share",
        "socks",
    }
)


class TargetPreflightError(Exception):
    """A safe, localized preflight failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TargetPreflightRequest:
    task_type: TaskType
    chat_id: int
    target_url: str | None
    verification_mode: VerifierMode


@dataclass(frozen=True, slots=True)
class TargetPreflightApproval:
    """Result of a live preflight check.

    This is a plain value object, not a signed token. It is safe to trust only
    after ``CampaignService._validate_preflight`` has rechecked the task type,
    chat id, URL, verification mode, chat type, required bot status, and expiry
    against the persisted campaign.
    """

    task_type: TaskType
    chat_id: int
    target_url: str | None
    verification_mode: VerifierMode
    chat_type: str
    chat_username: str | None
    bot_status: str
    checked_at: datetime
    bot_rights: tuple[str, ...] = ()


def requires_target_preflight(task_type: TaskType) -> bool:
    return task_type in PREFLIGHT_TASK_TYPES


def requires_chat_admin(task_type: TaskType, verification_mode: VerifierMode) -> bool:
    """Return whether the selected mode needs bot administrator rights.

    Subscriptions always use ``getChatMember`` on the bot and therefore need an
    administrator. Automatic reaction and boost verification call admin-only Bot
    API methods. Manual modes use screenshots and need an accessible target, not
    administrator rights.
    """
    if task_type in {TaskType.SUBSCRIBE_CHANNEL, TaskType.SUBSCRIBE_GROUP}:
        return True
    return verification_mode is VerifierMode.AUTOMATIC


def _admin_required(request: TargetPreflightRequest) -> bool:
    return requires_chat_admin(request.task_type, request.verification_mode)


def _expected_chat_types(task_type: TaskType) -> frozenset[str]:
    if task_type is TaskType.SUBSCRIBE_GROUP:
        return frozenset({"group", "supergroup"})
    return frozenset({"channel"})


def _url_username(url: str | None, *, allow_query: bool = False) -> str | None:
    """Return the public username from a validated Telegram URL."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
        return None
    if parts.username or parts.password or parts.fragment:
        return None
    if parts.query and not allow_query:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if not segments:
        return None
    candidate = segments[0]
    if candidate.lower() in _URL_RESERVED_PATHS:
        return None
    if _URL_USERNAME_RE.match(candidate) is None:
        return None
    return candidate


def _map_chat_error(exc: TelegramCallError) -> TargetPreflightError:
    if exc.failure is TelegramFailure.CHAT_NOT_FOUND:
        return TargetPreflightError("target_not_found")
    if exc.failure is TelegramFailure.BOT_NOT_ADMIN:
        return TargetPreflightError("bot_not_admin")
    if exc.failure is TelegramFailure.BOT_REMOVED:
        return TargetPreflightError("target_unavailable")
    if exc.failure is TelegramFailure.INVALID_REQUEST:
        return TargetPreflightError("target_invalid")
    if exc.failure in {
        TelegramFailure.RATE_LIMITED,
        TelegramFailure.NETWORK,
        TelegramFailure.SERVER,
    }:
        return TargetPreflightError("telegram_unavailable")
    return TargetPreflightError("telegram_error")


def _map_member_error(exc: TelegramCallError) -> TargetPreflightError:
    if exc.failure is TelegramFailure.CHAT_NOT_FOUND:
        return TargetPreflightError("target_not_found")
    if exc.failure is TelegramFailure.BOT_NOT_ADMIN:
        return TargetPreflightError("bot_not_admin")
    if exc.failure is TelegramFailure.BOT_REMOVED:
        return TargetPreflightError("bot_not_member")
    return _map_chat_error(exc)


class TargetPreflightService:
    """Verify a campaign target through the injectable Telegram gateway."""

    def __init__(
        self,
        gateway: TelegramGateway,
        *,
        reaction_updates_enabled: bool,
        now: datetime | None = None,
    ) -> None:
        self._gateway = gateway
        self._reaction_updates_enabled = reaction_updates_enabled
        self._now = now

    async def verify(self, request: TargetPreflightRequest) -> TargetPreflightApproval:
        if request.task_type not in PREFLIGHT_TASK_TYPES:
            raise TargetPreflightError("preflight_not_required")
        if request.chat_id == 0:
            raise TargetPreflightError("target_invalid")

        chat = await self._get_chat(request.chat_id)
        if chat.chat_type not in _expected_chat_types(request.task_type):
            raise TargetPreflightError("target_type_mismatch")

        if request.target_url is not None:
            url_username = _url_username(
                request.target_url,
                allow_query=request.task_type is TaskType.REACTION,
            )
            if url_username is None:
                raise TargetPreflightError("target_url_invalid")
            if not chat.username:
                # The URL claims a public identity that Telegram cannot confirm.
                raise TargetPreflightError("target_url_mismatch")
            if url_username.lower() != chat.username.lower():
                raise TargetPreflightError("target_url_mismatch")

        if (
            request.task_type is TaskType.REACTION
            and request.verification_mode is VerifierMode.AUTOMATIC
            and not self._reaction_updates_enabled
        ):
            raise TargetPreflightError("reaction_updates_unavailable")

        member = await self._get_bot_member(request.chat_id)
        if _admin_required(request) and not member.is_admin:
            raise TargetPreflightError("bot_not_admin")

        return TargetPreflightApproval(
            task_type=request.task_type,
            chat_id=request.chat_id,
            target_url=request.target_url,
            verification_mode=request.verification_mode,
            chat_type=chat.chat_type,
            chat_username=chat.username or None,
            bot_status=member.status,
            checked_at=self._now or datetime.now(UTC),
            bot_rights=member.admin_rights,
        )

    async def _get_chat(self, chat_id: int) -> ChatInfo:
        try:
            return await self._gateway.get_chat(chat_id)
        except TelegramCallError as exc:
            raise _map_chat_error(exc) from exc

    async def _get_bot_member(self, chat_id: int) -> ChatMemberState:
        try:
            return await self._gateway.get_bot_chat_member(chat_id)
        except TelegramCallError as exc:
            raise _map_member_error(exc) from exc
