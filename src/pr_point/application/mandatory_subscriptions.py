"""Owner-scoped mandatory-subscription management and verification.

ОП is deliberately separate from Earn: no Points, no ledger entries, and no
settlement side effects. Telegram calls are never made while a database
transaction is open. Handlers open a read session, take a snapshot, release it,
call Telegram, then record the result in a short write transaction.

Global enforcement is opt-in. A config is only treated as a platform gate when
the deployment explicitly names it *and* its owner has the trusted ``admin``
role. Owner-scoped configs can never become a global policy by accident.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.outbox import enqueue_notification
from pr_point.application.verification import (
    SubscriptionVerifier,
    VerificationOutcome,
    VerificationStatus,
)
from pr_point.core.i18n import translate
from pr_point.core.invite_links import (
    InviteLinkCodec,
    InviteLinkError,
    InviteLinkKeyError,
    normalize_invite_link,
)
from pr_point.domain.enums import ManagedChatAccessState, UserRole, UserStatus
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.mandatory import (
    ManagedChat,
    MandatorySubscriptionCheckRun,
    MandatorySubscriptionConfig,
    MandatorySubscriptionItem,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.telegram import (
    ACCESS_FAILURES,
    ADMIN_STATUSES,
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
    TelegramGateway,
)

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_NAME = "default"

# Dedicated Redis namespaces so ОП traffic can be limited independently of Earn.
RATE_SCOPE_VERIFY = "mandatory_verify"
RATE_SCOPE_ADD = "mandatory_add"
RATE_SCOPE_ACCESS_CHECK = "mandatory_access_check"
RATE_SCOPE_CONFIG = "mandatory_config"
RATE_SCOPE_CALLBACK = "mandatory_callback"

_CHANNEL_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_PUBLIC_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/"
    r"([A-Za-z][A-Za-z0-9_]{4,31})(?:/\d+)?/?$",
    re.IGNORECASE,
)
_NUMERIC_CHAT_RE = re.compile(r"^-?\d+$")
_PRIVATE_LINK_HINT_RE = re.compile(
    r"(?:(?:https?://)?(?:www\.)?(?:t|telegram)\.me/)?(?:\+|joinchat/|c/)",
    re.IGNORECASE,
)


class MandatorySubscriptionError(ValueError):
    """A safe, localizable application error."""

    def __init__(self, code: str, *, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


class ManagedChatKind(StrEnum):
    CHANNEL = "channel"
    GROUP = "group"


class AggregateResult(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    PARTIAL = "partial"
    ERROR = "error"

    @property
    def passed(self) -> bool:
        return self is AggregateResult.PASS


@dataclass(frozen=True, slots=True)
class ChatTarget:
    value: int | str


@dataclass(frozen=True, slots=True)
class ResolvedManagedChat:
    chat: ChatInfo
    bot_member: ChatMemberState

    @property
    def access_ok(self) -> bool:
        return self.bot_member.status in ADMIN_STATUSES


@dataclass(frozen=True, slots=True)
class ManagedChatView:
    id: int
    owner_id: int
    telegram_chat_id: int
    chat_type: str
    title: str | None
    username: str | None
    access_state: str
    bot_member_status: str
    can_check_members: bool
    last_checked_at: datetime | None
    removed_at: datetime | None
    has_invite_link: bool
    join_link: str | None
    masked_invite_link: str | None

    @property
    def is_private(self) -> bool:
        return self.username is None

    @property
    def display_title(self) -> str:
        return self.title or self.username or str(self.telegram_chat_id)

    @property
    def is_active(self) -> bool:
        return (
            self.removed_at is None
            and self.can_check_members
            and self.access_state == ManagedChatAccessState.OK.value
        )

    @property
    def can_resume(self) -> bool:
        """A fresh check confirmed access and only an explicit Resume remains.

        A manually paused resource is also resumable after a successful check.
        Restoration and a successful check never enable a resource by
        themselves; this property only tells the UI which action is meaningful.
        """
        return (
            self.removed_at is None
            and self.access_state != ManagedChatAccessState.OK.value
            and self.can_check_members
            and self.bot_member_status in ADMIN_STATUSES
        )


@dataclass(frozen=True, slots=True)
class MandatoryItemView:
    managed_chat_id: int
    sort_order: int
    is_required: bool
    chat: ManagedChatView


@dataclass(frozen=True, slots=True)
class ConfigView:
    id: int
    owner_id: int
    name: str
    is_active: bool
    items: tuple[MandatoryItemView, ...] = ()

    @property
    def required_items(self) -> tuple[MandatoryItemView, ...]:
        return tuple(item for item in self.items if item.is_required)


@dataclass(frozen=True, slots=True)
class OwnerHome:
    config: ConfigView | None
    configs: tuple[ConfigView, ...]
    managed_chats: tuple[ManagedChatView, ...]


@dataclass(frozen=True, slots=True)
class CheckTarget:
    managed_chat_id: int
    telegram_chat_id: int
    title: str
    chat_type: str
    is_required: bool
    sort_order: int
    join_link: str | None
    blocked: VerificationStatus | None = None
    blocked_detail: str | None = None
    # Snapshot token used to detect a resource mutation (pause, block,
    # removal, re-add, access check) that happened while Telegram was being
    # called. ``updated_at`` changes on every ORM update of the row.
    chat_updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CheckPlan:
    config_id: int
    owner_id: int
    name: str
    targets: tuple[CheckTarget, ...]
    config_updated_at: datetime | None = None
    require_active: bool = True
    require_trusted_admin: bool = False


@dataclass(frozen=True, slots=True)
class VerificationItem:
    managed_chat_id: int
    telegram_chat_id: int
    title: str
    chat_type: str
    is_required: bool
    sort_order: int
    join_link: str | None
    result: VerificationStatus
    member_status: str | None = None
    retry_after: int | None = None
    detail: str | None = None

    @property
    def definitively_missing(self) -> bool:
        return self.result in {
            VerificationStatus.NOT_MEMBER,
            VerificationStatus.PENDING_REQUEST,
        }

    @property
    def unresolved(self) -> bool:
        return not self.result.passed and not self.definitively_missing


@dataclass(frozen=True, slots=True)
class VerificationReport:
    config_id: int
    owner_id: int
    name: str
    result: AggregateResult
    items: tuple[VerificationItem, ...]
    checked_at: datetime
    run_id: int | None = None
    reason: str | None = None

    @property
    def passed(self) -> bool:
        return self.result is AggregateResult.PASS

    @property
    def required_items(self) -> tuple[VerificationItem, ...]:
        return tuple(item for item in self.items if item.is_required)

    @property
    def can_verify_again(self) -> bool:
        return bool(self.items)

    @property
    def has_temporary(self) -> bool:
        return any(item.result.temporary for item in self.items)


@dataclass(frozen=True, slots=True)
class CheckRunView:
    result: str
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class TrustedGlobalPolicy:
    config_id: int
    owner_id: int
    name: str


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _view_chat(chat: ManagedChat, codec: InviteLinkCodec | None) -> ManagedChatView:
    join_link: str | None = None
    masked: str | None = None
    if chat.username:
        join_link = f"https://t.me/{chat.username}"
    elif chat.invite_link_ciphertext is not None:
        masked = "https://t.me/+••••••••"
        if codec is not None:
            try:
                join_link = codec.decrypt(chat.invite_link_ciphertext)
            except InviteLinkError, InviteLinkKeyError:
                # A rotated or missing key must not break the management screen.
                join_link = None
    return ManagedChatView(
        id=chat.id,
        owner_id=chat.owner_id,
        telegram_chat_id=chat.telegram_chat_id,
        chat_type=chat.chat_type,
        title=chat.title,
        username=chat.username,
        access_state=chat.access_state.value,
        bot_member_status=chat.bot_member_status,
        can_check_members=chat.can_check_members,
        last_checked_at=chat.last_checked_at,
        removed_at=chat.removed_at,
        has_invite_link=chat.invite_link_ciphertext is not None,
        join_link=join_link,
        masked_invite_link=masked,
    )


def parse_chat_target(raw: str | None) -> ChatTarget:
    """Parse a public username/link or an explicit numeric chat id.

    Private invite links are rejected as *targets*: ``getChat`` cannot resolve
    an invite token, so pretending to add one would hide the fact that the bot
    has no verified access. The owner must add the bot first and supply the
    real chat id, or wait for the bot to discover the chat via
    ``my_chat_member``.
    """
    value = (raw or "").strip()
    if not value:
        raise MandatorySubscriptionError("invalid_target")
    if _PRIVATE_LINK_HINT_RE.search(value):
        raise MandatorySubscriptionError("private_link_unsupported")
    if _NUMERIC_CHAT_RE.fullmatch(value):
        try:
            chat_id = int(value)
        except ValueError:
            raise MandatorySubscriptionError("invalid_target") from None
        if chat_id == 0:
            raise MandatorySubscriptionError("invalid_target")
        return ChatTarget(value=chat_id)
    link_match = _PUBLIC_LINK_RE.fullmatch(value)
    if link_match:
        return ChatTarget(value=link_match.group(1))
    username = value[1:] if value.startswith("@") else value
    if _CHANNEL_USERNAME_RE.fullmatch(username):
        return ChatTarget(value=username)
    raise MandatorySubscriptionError("invalid_target")


def _expected_types(kind: ManagedChatKind) -> frozenset[str]:
    if kind is ManagedChatKind.CHANNEL:
        return frozenset({"channel"})
    return frozenset({"group", "supergroup"})


def aggregate_result(items: Sequence[VerificationItem]) -> AggregateResult:
    """Derive the aggregate from per-resource outcomes.

    Only required items gate access. A definite missing membership is a ``fail``
    because the participant has an actionable step. A mix of passed and
    unresolved required items is ``partial``. When every required item is
    unresolved because of an API/permission problem, the result is ``error`` and
    never a successful check.
    """
    required = [item for item in items if item.is_required]
    if not required:
        return AggregateResult.PASS if items else AggregateResult.ERROR
    if all(item.result.passed for item in required):
        return AggregateResult.PASS
    if any(item.definitively_missing for item in required):
        return AggregateResult.FAIL
    if any(item.result.passed for item in required):
        return AggregateResult.PARTIAL
    return AggregateResult.ERROR


class MandatorySubscriptionService:
    """Database-only operations. The caller owns the transaction."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        codec: InviteLinkCodec | None = None,
        clock=None,
    ) -> None:
        self.session = session
        self.codec = codec
        self._clock = clock

    async def _now(self) -> datetime:
        if self._clock is None:
            return datetime.now(UTC)
        return await self._clock.now(self.session)

    # ------------------------------------------------------------- owners

    async def _lock_owner(self, owner_id: int) -> User | None:
        return (
            await self.session.execute(select(User).where(User.id == owner_id).with_for_update())
        ).scalar_one_or_none()

    async def ensure_config(self, owner_id: int, name: str = DEFAULT_CONFIG_NAME) -> ConfigView:
        owner = await self._lock_owner(owner_id)
        if owner is None:
            raise MandatorySubscriptionError("owner_not_found")
        if owner.status is not UserStatus.ACTIVE:
            raise MandatorySubscriptionError("owner_inactive")
        config = (
            await self.session.execute(
                select(MandatorySubscriptionConfig)
                .where(
                    MandatorySubscriptionConfig.owner_id == owner_id,
                    MandatorySubscriptionConfig.name == name,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if config is None:
            config = MandatorySubscriptionConfig(owner_id=owner_id, name=name, is_active=True)
            self.session.add(config)
            await self.session.flush()
        return await self._config_view(config)

    async def _config_view(self, config: MandatorySubscriptionConfig) -> ConfigView:
        items = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem)
                    .where(MandatorySubscriptionItem.config_id == config.id)
                    .order_by(
                        MandatorySubscriptionItem.sort_order,
                        MandatorySubscriptionItem.managed_chat_id,
                    )
                )
            ).scalars()
        )
        chat_ids = [item.managed_chat_id for item in items]
        chats: dict[int, ManagedChat] = {}
        if chat_ids:
            rows = (
                await self.session.execute(select(ManagedChat).where(ManagedChat.id.in_(chat_ids)))
            ).scalars()
            chats = {chat.id: chat for chat in rows}
        item_views = tuple(
            MandatoryItemView(
                managed_chat_id=item.managed_chat_id,
                sort_order=item.sort_order,
                is_required=item.is_required,
                chat=_view_chat(chats[item.managed_chat_id], self.codec),
            )
            for item in items
            if item.managed_chat_id in chats
        )
        return ConfigView(
            id=config.id,
            owner_id=config.owner_id,
            name=config.name,
            is_active=config.is_active,
            items=item_views,
        )

    async def list_configs(self, owner_id: int) -> list[ConfigView]:
        rows = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionConfig)
                    .where(MandatorySubscriptionConfig.owner_id == owner_id)
                    .order_by(MandatorySubscriptionConfig.id)
                )
            ).scalars()
        )
        return [await self._config_view(row) for row in rows]

    async def _owned_config(
        self, owner_id: int, config_id: int, *, lock: bool = False
    ) -> MandatorySubscriptionConfig:
        query = select(MandatorySubscriptionConfig).where(
            MandatorySubscriptionConfig.id == config_id,
            MandatorySubscriptionConfig.owner_id == owner_id,
        )
        if lock:
            query = query.with_for_update()
        config = (await self.session.execute(query)).scalar_one_or_none()
        if config is None:
            raise MandatorySubscriptionError("config_not_found")
        return config

    async def _owned_chat(
        self, owner_id: int, managed_chat_id: int, *, lock: bool = False
    ) -> ManagedChat:
        query = select(ManagedChat).where(
            ManagedChat.id == managed_chat_id,
            ManagedChat.owner_id == owner_id,
        )
        if lock:
            query = query.with_for_update()
        chat = (await self.session.execute(query)).scalar_one_or_none()
        if chat is None:
            raise MandatorySubscriptionError("chat_not_found")
        return chat

    async def home(self, owner_id: int) -> OwnerHome:
        configs = await self.list_configs(owner_id)
        managed = await self.list_managed_chats(owner_id)
        return OwnerHome(
            config=configs[0] if configs else None,
            configs=tuple(configs),
            managed_chats=tuple(managed),
        )

    async def list_managed_chats(
        self, owner_id: int, *, include_removed: bool = False
    ) -> list[ManagedChatView]:
        query = select(ManagedChat).where(ManagedChat.owner_id == owner_id)
        if not include_removed:
            query = query.where(ManagedChat.removed_at.is_(None))
        rows = list(
            (
                await self.session.execute(query.order_by(ManagedChat.created_at, ManagedChat.id))
            ).scalars()
        )
        return [_view_chat(row, self.codec) for row in rows]

    async def get_chat(self, owner_id: int, managed_chat_id: int) -> ManagedChatView:
        chat = await self._owned_chat(owner_id, managed_chat_id)
        return _view_chat(chat, self.codec)

    # ------------------------------------------------------------- items

    async def add_item(
        self,
        owner_id: int,
        config_id: int,
        managed_chat_id: int,
        *,
        required: bool = True,
    ) -> ConfigView:
        config = await self._owned_config(owner_id, config_id, lock=True)
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if chat.removed_at is not None:
            raise MandatorySubscriptionError("chat_removed")
        existing = (
            await self.session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config.id,
                    MandatorySubscriptionItem.managed_chat_id == chat.id,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            next_order = (
                await self.session.execute(
                    select(
                        func.coalesce(func.max(MandatorySubscriptionItem.sort_order), -1) + 1
                    ).where(MandatorySubscriptionItem.config_id == config.id)
                )
            ).scalar_one()
            self.session.add(
                MandatorySubscriptionItem(
                    config_id=config.id,
                    managed_chat_id=chat.id,
                    sort_order=int(next_order),
                    is_required=required,
                )
            )
        else:
            existing.is_required = required
        await self.session.flush()
        return await self._config_view(config)

    async def remove_item(self, owner_id: int, config_id: int, managed_chat_id: int) -> ConfigView:
        config = await self._owned_config(owner_id, config_id, lock=True)
        await self.session.execute(
            delete(MandatorySubscriptionItem).where(
                MandatorySubscriptionItem.config_id == config.id,
                MandatorySubscriptionItem.managed_chat_id == managed_chat_id,
            )
        )
        await self.session.flush()
        return await self._config_view(config)

    async def set_item_required(
        self,
        owner_id: int,
        config_id: int,
        managed_chat_id: int,
        required: bool,
    ) -> ConfigView:
        config = await self._owned_config(owner_id, config_id, lock=True)
        item = (
            await self.session.execute(
                select(MandatorySubscriptionItem)
                .where(
                    MandatorySubscriptionItem.config_id == config.id,
                    MandatorySubscriptionItem.managed_chat_id == managed_chat_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if item is None:
            raise MandatorySubscriptionError("item_not_found")
        item.is_required = required
        await self.session.flush()
        return await self._config_view(config)

    async def move_item(
        self, owner_id: int, config_id: int, managed_chat_id: int, direction: str
    ) -> ConfigView:
        if direction not in {"up", "down"}:
            raise MandatorySubscriptionError("invalid_action")
        config = await self._owned_config(owner_id, config_id, lock=True)
        items = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem)
                    .where(MandatorySubscriptionItem.config_id == config.id)
                    .order_by(
                        MandatorySubscriptionItem.sort_order,
                        MandatorySubscriptionItem.managed_chat_id,
                    )
                    .with_for_update()
                )
            ).scalars()
        )
        index = next(
            (
                position
                for position, item in enumerate(items)
                if item.managed_chat_id == managed_chat_id
            ),
            None,
        )
        if index is None:
            raise MandatorySubscriptionError("item_not_found")
        other = index - 1 if direction == "up" else index + 1
        if other < 0 or other >= len(items):
            return await self._config_view(config)
        # ``uq_subscription_item_order`` forbids two rows sharing an order while
        # swapping. Park every row above all current values, flush, then assign
        # the final contiguous order.
        temporary_base = max(item.sort_order for item in items) + len(items) + 1
        for position, item in enumerate(items):
            item.sort_order = temporary_base + position
        await self.session.flush()
        items[index], items[other] = items[other], items[index]
        for position, item in enumerate(items):
            item.sort_order = position
        await self.session.flush()
        return await self._config_view(config)

    async def set_config_active(self, owner_id: int, config_id: int, active: bool) -> ConfigView:
        config = await self._owned_config(owner_id, config_id, lock=True)
        config.is_active = active
        await self.session.flush()
        return await self._config_view(config)

    async def resume_config(self, owner_id: int, config_id: int) -> ConfigView:
        config = await self._owned_config(owner_id, config_id, lock=True)
        items = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config.id
                    )
                )
            ).scalars()
        )
        if not items:
            raise MandatorySubscriptionError("no_items")
        for item in items:
            chat = await self.session.get(ManagedChat, item.managed_chat_id)
            if (
                chat is None
                or chat.removed_at is not None
                or not chat.can_check_members
                or chat.access_state is not ManagedChatAccessState.OK
            ):
                raise MandatorySubscriptionError("resume_needs_check")
        config.is_active = True
        await self.session.flush()
        return await self._config_view(config)

    # ------------------------------------------------------ managed chats

    async def persist_managed_chat(
        self, owner_id: int, resolved: ResolvedManagedChat
    ) -> ManagedChatView:
        owner = await self._lock_owner(owner_id)
        if owner is None:
            raise MandatorySubscriptionError("owner_not_found")
        now = await self._now()
        access_ok = resolved.access_ok
        state = (
            ManagedChatAccessState.OK if access_ok else _access_state(resolved.bot_member.status)
        )
        existing = (
            await self.session.execute(
                select(ManagedChat)
                .where(
                    ManagedChat.owner_id == owner_id,
                    ManagedChat.telegram_chat_id == resolved.chat.chat_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = ManagedChat(
                owner_id=owner_id,
                telegram_chat_id=resolved.chat.chat_id,
                chat_type=resolved.chat.chat_type,
                title=resolved.chat.title,
                username=resolved.chat.username,
                bot_member_status=resolved.bot_member.status,
                can_check_members=access_ok,
                access_state=state,
                last_checked_at=now,
            )
            self.session.add(existing)
        else:
            existing.chat_type = resolved.chat.chat_type
            existing.title = resolved.chat.title
            existing.username = resolved.chat.username
            existing.bot_member_status = resolved.bot_member.status
            existing.last_checked_at = now
            if existing.removed_at is not None:
                # An explicit re-add after owner removal may reactivate the
                # chat because the caller has just re-resolved it with Telegram.
                existing.removed_at = None
                existing.can_check_members = access_ok
                existing.access_state = state
            elif existing.access_state is ManagedChatAccessState.PAUSED:
                # Re-adding the same target is not an explicit Resume. A manual
                # pause survives even a fresh Telegram observation.
                existing.can_check_members = access_ok
            elif access_ok:
                # A blocked resource stays blocked until the owner resumes it;
                # a repeat add must not silently re-enable it.
                existing.can_check_members = True
            else:
                existing.can_check_members = False
                existing.access_state = state
        await self.session.flush()
        await self.session.refresh(existing)
        return _view_chat(existing, self.codec)

    async def set_invite_link(
        self,
        owner_id: int,
        managed_chat_id: int,
        raw_link: str | None,
    ) -> ManagedChatView:
        if self.codec is None:
            raise MandatorySubscriptionError("invite_secret_missing")
        normalized = normalize_invite_link(raw_link)
        if normalized is None:
            raise MandatorySubscriptionError("invite_link_invalid")
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if chat.username:
            raise MandatorySubscriptionError("invite_public_chat")
        chat.invite_link_ciphertext = self.codec.encrypt(normalized)
        chat.invite_link_fingerprint = self.codec.fingerprint(normalized)
        chat.invite_link_updated_at = await self._now()
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def clear_invite_link(self, owner_id: int, managed_chat_id: int) -> ManagedChatView:
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        chat.invite_link_ciphertext = None
        chat.invite_link_fingerprint = None
        chat.invite_link_updated_at = None
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def apply_access(
        self,
        owner_id: int,
        managed_chat_id: int,
        bot_member: ChatMemberState,
    ) -> ManagedChatView:
        """Record a successful Telegram access observation.

        This updates observed permission metadata and records that a fresh
        check has completed. It never enables a paused or access-loss resource
        by itself: the lifecycle state stays paused/blocked until the owner
        performs an explicit Resume.
        """
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if chat.removed_at is not None:
            # A late Telegram observation must never resurrect an owner-removed
            # resource.
            return _view_chat(chat, self.codec)
        access_ok = bot_member.status in ADMIN_STATUSES
        chat.bot_member_status = bot_member.status
        chat.can_check_members = access_ok
        chat.last_checked_at = await self._now()
        if chat.access_state is not ManagedChatAccessState.PAUSED and not access_ok:
            chat.access_state = _access_state(bot_member.status)
        # A healthy observation on an already active chat keeps it active.
        # A healthy observation on a blocked chat records the fresh check but
        # keeps the lifecycle blocked until Resume.
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def apply_access_failure(
        self, owner_id: int, managed_chat_id: int, exc: TelegramCallError
    ) -> ManagedChatView:
        """Persist only definitive access failures.

        Transient transport failures are not evidence of permission loss and
        leave every persisted field untouched. The caller still surfaces the
        classified error and any ``retry_after`` to the owner.
        """
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if exc.failure not in ACCESS_FAILURES or chat.removed_at is not None:
            return _view_chat(chat, self.codec)
        chat.bot_member_status = _failure_status(exc.failure)
        chat.can_check_members = False
        chat.last_checked_at = await self._now()
        if chat.access_state is not ManagedChatAccessState.PAUSED:
            chat.access_state = _failure_state(exc.failure)
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def pause_chat(self, owner_id: int, managed_chat_id: int) -> ManagedChatView:
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if chat.removed_at is not None:
            raise MandatorySubscriptionError("chat_removed")
        chat.access_state = ManagedChatAccessState.PAUSED
        # A pause invalidates any earlier successful check; Resume must be
        # preceded by a fresh Check access.
        chat.can_check_members = False
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def resume_chat(self, owner_id: int, managed_chat_id: int) -> ManagedChatView:
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        if chat.removed_at is not None:
            raise MandatorySubscriptionError("resume_needs_check")
        if chat.access_state is ManagedChatAccessState.OK:
            return _view_chat(chat, self.codec)
        if (
            not chat.can_check_members
            or chat.bot_member_status not in ADMIN_STATUSES
            or chat.access_state
            not in {
                ManagedChatAccessState.PAUSED,
                ManagedChatAccessState.MISSING_RIGHTS,
                ManagedChatAccessState.CHAT_NOT_FOUND,
                ManagedChatAccessState.KICKED,
                ManagedChatAccessState.UNKNOWN,
            }
        ):
            raise MandatorySubscriptionError("resume_needs_check")
        chat.access_state = ManagedChatAccessState.OK
        chat.can_check_members = True
        await self.session.flush()
        await self.session.refresh(chat)
        return _view_chat(chat, self.codec)

    async def remove_chat(self, owner_id: int, managed_chat_id: int) -> None:
        chat = await self._owned_chat(owner_id, managed_chat_id, lock=True)
        owner_configs = select(MandatorySubscriptionConfig.id).where(
            MandatorySubscriptionConfig.owner_id == owner_id
        )
        await self.session.execute(
            delete(MandatorySubscriptionItem).where(
                MandatorySubscriptionItem.managed_chat_id == chat.id,
                MandatorySubscriptionItem.config_id.in_(owner_configs),
            )
        )
        chat.removed_at = await self._now()
        chat.access_state = ManagedChatAccessState.PAUSED
        chat.can_check_members = False
        await self.session.flush()

    # --------------------------------------------------------- verification

    async def prepare_check(
        self,
        config_id: int,
        *,
        require_active: bool = True,
        require_trusted_admin: bool = False,
    ) -> CheckPlan:
        config = (
            await self.session.execute(
                select(MandatorySubscriptionConfig).where(
                    MandatorySubscriptionConfig.id == config_id
                )
            )
        ).scalar_one_or_none()
        if config is None:
            raise MandatorySubscriptionError("config_not_found")
        if require_active and not config.is_active:
            raise MandatorySubscriptionError("config_paused")
        items = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem)
                    .where(MandatorySubscriptionItem.config_id == config.id)
                    .order_by(
                        MandatorySubscriptionItem.sort_order,
                        MandatorySubscriptionItem.managed_chat_id,
                    )
                )
            ).scalars()
        )
        chat_ids = [item.managed_chat_id for item in items]
        chats: dict[int, ManagedChat] = {}
        if chat_ids:
            rows = (
                await self.session.execute(select(ManagedChat).where(ManagedChat.id.in_(chat_ids)))
            ).scalars()
            chats = {chat.id: chat for chat in rows}
        targets: list[CheckTarget] = []
        for item in items:
            chat = chats.get(item.managed_chat_id)
            if chat is None:
                targets.append(
                    CheckTarget(
                        managed_chat_id=item.managed_chat_id,
                        telegram_chat_id=0,
                        title="",
                        chat_type="unknown",
                        is_required=item.is_required,
                        sort_order=item.sort_order,
                        join_link=None,
                        blocked=VerificationStatus.CHAT_NOT_FOUND,
                        blocked_detail="managed_chat_missing",
                    )
                )
                continue
            view = _view_chat(chat, self.codec)
            blocked: VerificationStatus | None = None
            detail: str | None = None
            if chat.removed_at is not None:
                blocked = VerificationStatus.BOT_REMOVED
                detail = "managed_chat_removed"
            elif chat.access_state is ManagedChatAccessState.KICKED:
                blocked = VerificationStatus.BOT_REMOVED
                detail = "bot_removed"
            elif chat.access_state is ManagedChatAccessState.PAUSED:
                blocked = VerificationStatus.PERMANENT_FAILURE
                detail = "resource_paused"
            elif chat.access_state is not ManagedChatAccessState.OK:
                # A blocked lifecycle (access loss, unknown, or recovery
                # awaiting Resume) never lets participant verification run,
                # even after a fresh check has confirmed the bot can check.
                blocked = VerificationStatus.BOT_NOT_ADMIN
                detail = "access_not_confirmed"
            elif not chat.can_check_members:
                blocked = VerificationStatus.BOT_NOT_ADMIN
                detail = "bot_cannot_check"
            targets.append(
                CheckTarget(
                    managed_chat_id=item.managed_chat_id,
                    telegram_chat_id=chat.telegram_chat_id,
                    title=view.display_title,
                    chat_type=chat.chat_type,
                    is_required=item.is_required,
                    sort_order=item.sort_order,
                    join_link=view.join_link,
                    blocked=blocked,
                    blocked_detail=detail,
                    chat_updated_at=chat.updated_at,
                )
            )
        return CheckPlan(
            config_id=config.id,
            owner_id=config.owner_id,
            name=config.name,
            targets=tuple(targets),
            config_updated_at=config.updated_at,
            require_active=require_active,
            require_trusted_admin=require_trusted_admin,
        )

    async def record_check(
        self,
        plan: CheckPlan,
        items: Sequence[VerificationItem],
        *,
        user_id: int,
    ) -> VerificationReport:
        """Persist a verification run after revalidating the current policy.

        Telegram is called before this method, so the in-memory plan may be
        stale. This method is the linearization boundary: it locks the policy
        rows, confirms that the plan still matches PostgreSQL, and only then
        allows a successful aggregate to be persisted or returned.
        """
        checked_at = await self._now()
        candidate = aggregate_result(items)
        reason = None
        if not items:
            reason = "no_items"
        elif not any(item.is_required for item in items):
            reason = "no_required_items"

        snapshot_valid, snapshot_changed, chats = await self._validate_snapshot(plan)
        result = candidate if snapshot_valid else AggregateResult.ERROR
        if not snapshot_valid:
            # A mutation while Telegram was in flight is a stale decision. A
            # resource that was already blocked in the snapshot is a current
            # policy that cannot pass; both fail closed but stay auditable.
            reason = "policy_changed" if snapshot_changed else "resource_unavailable"
        run = MandatorySubscriptionCheckRun(
            config_id=plan.config_id,
            user_id=user_id,
            result=result.value,
            checked_at=checked_at,
            details={
                "items": [
                    {
                        "managed_chat_id": item.managed_chat_id,
                        "required": item.is_required,
                        "result": item.result.value,
                        "member_status": item.member_status,
                        "retry_after": item.retry_after,
                        "detail": item.detail,
                    }
                    for item in items
                ],
                "reason": reason,
                "snapshot_valid": snapshot_valid,
                "candidate_result": candidate.value,
            },
        )
        self.session.add(run)
        await self._apply_check_access(plan, items, checked_at, chats)
        await self.session.flush()
        return VerificationReport(
            config_id=plan.config_id,
            owner_id=plan.owner_id,
            name=plan.name,
            result=result,
            items=tuple(items),
            checked_at=checked_at,
            run_id=run.id,
            reason=reason,
        )

    async def _validate_snapshot(
        self, plan: CheckPlan
    ) -> tuple[bool, bool, dict[int, ManagedChat]]:
        """Revalidate the verification snapshot under row locks.

        Returns ``(valid, changed, chats)``. ``valid`` means the candidate
        aggregate may be persisted; ``changed`` distinguishes a concurrent
        policy mutation from a policy that was already unable to pass.

        Lock order is ``users`` -> config -> managed chats -> items. Every
        mutation service takes the config lock before changing items and locks
        chats before deleting items, so holding the config and chats keeps the
        policy stable until this transaction commits. No Telegram call is made
        here.
        """
        owner = (
            await self.session.execute(
                select(User)
                .where(User.id == plan.owner_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        config = (
            await self.session.execute(
                select(MandatorySubscriptionConfig)
                .where(MandatorySubscriptionConfig.id == plan.config_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if config is None:
            raise MandatorySubscriptionError("config_not_found")

        plan_chat_ids = {target.managed_chat_id for target in plan.targets}
        current_item_ids = set(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem.managed_chat_id).where(
                        MandatorySubscriptionItem.config_id == plan.config_id
                    )
                )
            ).scalars()
        )
        chat_ids = sorted(plan_chat_ids | current_item_ids)
        chats: dict[int, ManagedChat] = {}
        if chat_ids:
            rows = (
                await self.session.execute(
                    select(ManagedChat)
                    .where(ManagedChat.id.in_(chat_ids))
                    .order_by(ManagedChat.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars()
            chats = {chat.id: chat for chat in rows}
        items = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionItem)
                    .where(MandatorySubscriptionItem.config_id == plan.config_id)
                    .order_by(MandatorySubscriptionItem.managed_chat_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )

        valid = True
        changed = False
        if config.owner_id != plan.owner_id:
            # The config row no longer belongs to the verified owner.
            valid = False
            changed = True
        if config.name != plan.name:
            valid = False
            changed = True
        if plan.config_updated_at is not None and config.updated_at != plan.config_updated_at:
            valid = False
            changed = True
        if plan.require_active and not config.is_active:
            valid = False
            changed = True
        if plan.require_trusted_admin:
            if owner is None or owner.role is not UserRole.ADMIN:
                valid = False
                changed = True
            if not any(item.is_required for item in items):
                valid = False
                changed = True

        current: dict[int, tuple[int | None, bool]] = {}
        for item in items:
            chat = chats.get(item.managed_chat_id)
            if chat is None:
                valid = False
                changed = True
                current[item.managed_chat_id] = (None, item.is_required)
                continue
            if chat.owner_id != plan.owner_id:
                valid = False
                changed = True
            current[item.managed_chat_id] = (chat.telegram_chat_id, item.is_required)
        planned = {
            target.managed_chat_id: (target.telegram_chat_id, target.is_required)
            for target in plan.targets
        }
        if current != planned:
            valid = False
            changed = True

        for target in plan.targets:
            # Resource identity and owner removal are policy-mapping facts and
            # apply to every item, required or optional. The exact item mapping
            # above already catches membership/flag/telegram-id changes.
            chat = chats.get(target.managed_chat_id)
            if chat is None or chat.owner_id != plan.owner_id:
                valid = False
                changed = True
                continue
            if chat.telegram_chat_id != target.telegram_chat_id:
                valid = False
                changed = True
            if chat.removed_at is not None:
                valid = False
                changed = True
            if not target.is_required:
                # ADR-115: only required items gate access. Optional resources
                # are recorded and shown, but their pause, blocked lifecycle,
                # failed fresh check, or access-state transition must not turn a
                # successful required-resource check into ERROR.
                continue
            if target.chat_updated_at is not None and chat.updated_at != target.chat_updated_at:
                # A concurrent mutation affecting a required resource is stale.
                valid = False
                changed = True
            lifecycle_ok = chat.access_state is ManagedChatAccessState.OK and chat.can_check_members
            if not lifecycle_ok:
                valid = False
                if target.blocked is None:
                    # The snapshot saw a healthy required resource; only a
                    # concurrent mutation can make this stale.
                    changed = True
        return valid, changed, chats

    async def _apply_check_access(
        self,
        plan: CheckPlan,
        items: Sequence[VerificationItem],
        checked_at: datetime,
        chats: dict[int, ManagedChat],
    ) -> None:
        """Record access problems observed during a participant check.

        ``chats`` contains the rows already locked and re-read by
        :meth:`_validate_snapshot`, so a pause that committed while Telegram
        was in flight is never overwritten.
        """
        by_chat = {item.managed_chat_id: item for item in items}
        for target in plan.targets:
            if target.blocked is not None:
                # This target was blocked locally before Telegram was called;
                # the outcome is not a new access observation.
                continue
            item = by_chat.get(target.managed_chat_id)
            if item is None or not item.result.access_problem:
                continue
            chat = chats.get(target.managed_chat_id)
            if chat is None or chat.owner_id != plan.owner_id or chat.removed_at is not None:
                continue
            chat.bot_member_status = item.member_status or item.result.value
            chat.can_check_members = False
            if chat.access_state is not ManagedChatAccessState.PAUSED:
                chat.access_state = (
                    ManagedChatAccessState.CHAT_NOT_FOUND
                    if item.result is VerificationStatus.CHAT_NOT_FOUND
                    else ManagedChatAccessState.MISSING_RIGHTS
                )
                if item.result is VerificationStatus.BOT_REMOVED:
                    chat.access_state = ManagedChatAccessState.KICKED
            chat.last_checked_at = checked_at

    async def latest_run(self, config_id: int, user_id: int) -> VerificationReport | None:
        run = (
            await self.session.execute(
                select(MandatorySubscriptionCheckRun)
                .where(
                    MandatorySubscriptionCheckRun.config_id == config_id,
                    MandatorySubscriptionCheckRun.user_id == user_id,
                )
                .order_by(
                    MandatorySubscriptionCheckRun.checked_at.desc(),
                    MandatorySubscriptionCheckRun.id.desc(),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return _report_from_run(run) if run is not None else None

    async def recent_runs(self, config_id: int, *, limit: int = 10) -> list[CheckRunView]:
        rows = list(
            (
                await self.session.execute(
                    select(MandatorySubscriptionCheckRun)
                    .where(MandatorySubscriptionCheckRun.config_id == config_id)
                    .order_by(
                        MandatorySubscriptionCheckRun.checked_at.desc(),
                        MandatorySubscriptionCheckRun.id.desc(),
                    )
                    .limit(limit)
                )
            ).scalars()
        )
        return [CheckRunView(result=row.result, checked_at=row.checked_at) for row in rows]

    # -------------------------------------------------------------- global

    async def trusted_global_policy(self, config_id: int | None) -> TrustedGlobalPolicy | None:
        """Return a policy only when the deployment explicitly selects it.

        ``MANDATORY_GLOBAL_CONFIG_ID`` is operator-controlled. The config owner
        must also hold the trusted ``admin`` role and the config must contain at
        least one *required* resource. An empty or optional-only config is never
        a gate; blocking every user on it would be an unrecoverable loop.
        """
        if config_id is None:
            return None
        config = (
            await self.session.execute(
                select(MandatorySubscriptionConfig).where(
                    MandatorySubscriptionConfig.id == config_id
                )
            )
        ).scalar_one_or_none()
        if config is None or not config.is_active:
            return None
        owner = await self.session.get(User, config.owner_id)
        if owner is None or owner.role is not UserRole.ADMIN:
            logger.warning(
                "mandatory.global_policy_rejected config_id=%s reason=untrusted_owner",
                config_id,
            )
            return None
        required_count = (
            await self.session.execute(
                select(func.count())
                .select_from(MandatorySubscriptionItem)
                .where(
                    MandatorySubscriptionItem.config_id == config.id,
                    MandatorySubscriptionItem.is_required.is_(True),
                )
            )
        ).scalar_one()
        if not required_count:
            logger.info(
                "mandatory.global_policy_empty config_id=%s reason=no_required_items",
                config_id,
            )
            return None
        return TrustedGlobalPolicy(config_id=config.id, owner_id=config.owner_id, name=config.name)


def _access_state(member_status: str) -> ManagedChatAccessState:
    if member_status in ADMIN_STATUSES:
        return ManagedChatAccessState.OK
    if member_status in {"kicked", "left"}:
        return ManagedChatAccessState.KICKED
    if member_status in {"member", "restricted"}:
        return ManagedChatAccessState.MISSING_RIGHTS
    return ManagedChatAccessState.UNKNOWN


def _failure_state(failure: TelegramFailure) -> ManagedChatAccessState:
    if failure is TelegramFailure.CHAT_NOT_FOUND:
        return ManagedChatAccessState.CHAT_NOT_FOUND
    if failure is TelegramFailure.BOT_REMOVED:
        return ManagedChatAccessState.KICKED
    return ManagedChatAccessState.MISSING_RIGHTS


def _failure_status(failure: TelegramFailure) -> str:
    if failure is TelegramFailure.BOT_REMOVED:
        return "kicked"
    return failure.value


def _report_from_run(run: MandatorySubscriptionCheckRun) -> VerificationReport:
    details = run.details if isinstance(run.details, dict) else {}
    raw_items = details.get("items")
    items: list[VerificationItem] = []
    for raw in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            status = VerificationStatus(str(raw.get("result")))
        except ValueError:
            continue
        items.append(
            VerificationItem(
                managed_chat_id=_optional_int(raw.get("managed_chat_id")) or 0,
                telegram_chat_id=0,
                title="",
                chat_type="unknown",
                is_required=bool(raw.get("required", True)),
                sort_order=len(items),
                join_link=None,
                result=status,
                member_status=_optional_str(raw.get("member_status")),
                retry_after=_optional_int(raw.get("retry_after")),
                detail=_optional_str(raw.get("detail")),
            )
        )
    try:
        aggregate = AggregateResult(run.result)
    except ValueError:
        aggregate = AggregateResult.ERROR
    return VerificationReport(
        config_id=run.config_id,
        owner_id=0,
        name="",
        result=aggregate,
        items=tuple(items),
        checked_at=run.checked_at,
        run_id=run.id,
        reason=_optional_str(details.get("reason")),
    )


# --------------------------------------------------------------- orchestration


async def resolve_managed_chat(
    gateway: TelegramGateway, raw: str | None, kind: ManagedChatKind
) -> ResolvedManagedChat:
    """Resolve a target with Telegram before any database write."""
    target = parse_chat_target(raw)
    try:
        chat = await gateway.get_chat(target.value)
    except TelegramCallError as exc:
        raise MandatorySubscriptionError(
            f"telegram_{exc.failure.value}", retry_after=exc.retry_after
        ) from exc
    if chat.chat_type not in _expected_types(kind):
        raise MandatorySubscriptionError("type_mismatch")
    try:
        bot_member = await gateway.get_bot_chat_member(chat.chat_id)
    except TelegramCallError as exc:
        raise MandatorySubscriptionError(
            f"telegram_{exc.failure.value}", retry_after=exc.retry_after
        ) from exc
    if bot_member.status not in ADMIN_STATUSES:
        if bot_member.status == "kicked":
            raise MandatorySubscriptionError("bot_removed")
        raise MandatorySubscriptionError("bot_not_admin")
    return ResolvedManagedChat(chat=chat, bot_member=bot_member)


async def register_managed_chat(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: TelegramGateway,
    owner_id: int,
    raw: str | None,
    kind: ManagedChatKind,
    *,
    codec: InviteLinkCodec | None = None,
) -> ManagedChatView:
    resolved = await resolve_managed_chat(gateway, raw, kind)
    async with UnitOfWork(session_factory) as uow:
        return await MandatorySubscriptionService(uow.session, codec=codec).persist_managed_chat(
            owner_id, resolved
        )


async def refresh_managed_chat_access(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: TelegramGateway,
    owner_id: int,
    managed_chat_id: int,
    *,
    codec: InviteLinkCodec | None = None,
) -> ManagedChatView:
    async with session_factory() as session:
        chat = await MandatorySubscriptionService(session, codec=codec).get_chat(
            owner_id, managed_chat_id
        )
    try:
        bot_member = await gateway.get_bot_chat_member(chat.telegram_chat_id)
    except TelegramCallError as exc:
        # Only definitive access failures are evidence about the bot's rights.
        # A rate limit, network/server error, invalid request, or unknown
        # adapter failure must not overwrite a healthy or blocked state.
        if exc.failure in ACCESS_FAILURES:
            async with UnitOfWork(session_factory) as uow:
                await MandatorySubscriptionService(uow.session, codec=codec).apply_access_failure(
                    owner_id, managed_chat_id, exc
                )
        raise MandatorySubscriptionError(
            f"telegram_{exc.failure.value}", retry_after=exc.retry_after
        ) from exc
    async with UnitOfWork(session_factory) as uow:
        return await MandatorySubscriptionService(uow.session, codec=codec).apply_access(
            owner_id, managed_chat_id, bot_member
        )


async def run_mandatory_check(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: TelegramGateway,
    config_id: int,
    *,
    user_id: int,
    telegram_id: int,
    codec: InviteLinkCodec | None = None,
    require_active: bool = True,
    require_trusted_admin: bool = False,
) -> VerificationReport:
    """Snapshot, release the transaction, call Telegram, then revalidate and record."""
    async with session_factory() as session:
        plan = await MandatorySubscriptionService(session, codec=codec).prepare_check(
            config_id,
            require_active=require_active,
            require_trusted_admin=require_trusted_admin,
        )
    verifier = SubscriptionVerifier(gateway)
    results: list[VerificationItem] = []
    for target in plan.targets:
        if target.blocked is not None:
            outcome = VerificationOutcome(target.blocked, detail=target.blocked_detail)
        else:
            outcome = await verifier.verify_membership(target.telegram_chat_id, telegram_id)
        results.append(
            VerificationItem(
                managed_chat_id=target.managed_chat_id,
                telegram_chat_id=target.telegram_chat_id,
                title=target.title,
                chat_type=target.chat_type,
                is_required=target.is_required,
                sort_order=target.sort_order,
                join_link=target.join_link,
                result=outcome.status,
                member_status=outcome.member_status,
                retry_after=outcome.retry_after,
                detail=outcome.detail,
            )
        )
    async with UnitOfWork(session_factory) as uow:
        return await MandatorySubscriptionService(uow.session, codec=codec).record_check(
            plan,
            results,
            user_id=user_id,
        )


async def global_gate_report(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: TelegramGateway,
    config_id: int | None,
    *,
    user_id: int,
    telegram_id: int,
    codec: InviteLinkCodec | None = None,
) -> VerificationReport | None:
    """Return a participant report only for an explicitly trusted policy.

    The trusted-owner and active-policy conditions are revalidated again at the
    final write boundary, after Telegram returns.
    """
    if config_id is None:
        return None
    async with session_factory() as session:
        policy = await MandatorySubscriptionService(session, codec=codec).trusted_global_policy(
            config_id
        )
    if policy is None:
        return None
    return await run_mandatory_check(
        session_factory,
        gateway,
        policy.config_id,
        user_id=user_id,
        telegram_id=telegram_id,
        codec=codec,
        require_trusted_admin=True,
    )


async def notify_managed_chat_access_change(
    session: AsyncSession,
    *,
    managed_chat: ManagedChat,
    member_status: str,
    update_id: int,
    occurred_at: datetime,
) -> None:
    """Durable, idempotent owner notice for a managed chat.

    Restoration never resumes a paused config automatically; the text and the
    state machine both require an explicit access check and Resume.
    """
    owner = await session.get(User, managed_chat.owner_id)
    if owner is None:
        return
    lost = member_status not in ADMIN_STATUSES
    reason_key = f"mandatory.access_reason.{member_status}"
    reason = translate(reason_key, locale=owner.locale)
    if reason == reason_key:
        reason = translate("mandatory.access_reason.unknown", locale=owner.locale)
    await enqueue_notification(
        session,
        event_type=("mandatory.access_lost" if lost else "mandatory.access_restored"),
        template_key=(
            "notify.mandatory_access_lost" if lost else "notify.mandatory_access_restored"
        ),
        idempotency_key=(f"mandatory.access:{managed_chat.id}:{update_id}:{member_status}"),
        locale=owner.locale,
        recipient_user_id=owner.id,
        telegram_chat_id=owner.telegram_id,
        params={
            "chat_id": managed_chat.telegram_chat_id,
            "title": managed_chat.title or "",
            "reason": reason,
        },
    )
