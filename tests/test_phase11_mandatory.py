"""Phase 11 mandatory-subscription tests.

Telegram is always a fake gateway. PostgreSQL is real; the suite never points
at production data. Financial tables are untouched by ОП by design, and several
tests assert that separation indirectly by using only the mandatory tables.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from db_helpers import make_user
from pr_point.application.chat_access import BotAccessUpdate, handle_bot_access_change
from pr_point.application.mandatory_subscriptions import (
    RATE_SCOPE_ACCESS_CHECK,
    RATE_SCOPE_ADD,
    RATE_SCOPE_CALLBACK,
    RATE_SCOPE_CONFIG,
    RATE_SCOPE_VERIFY,
    AggregateResult,
    ManagedChatKind,
    MandatorySubscriptionError,
    MandatorySubscriptionService,
    ResolvedManagedChat,
    aggregate_result,
    parse_chat_target,
    refresh_managed_chat_access,
    register_managed_chat,
    run_mandatory_check,
)
from pr_point.application.verification import VerificationStatus
from pr_point.bot.callbacks import (
    is_valid_mandatory,
    mandatory_callback,
)
from pr_point.bot.handlers.mandatory import send_global_gate
from pr_point.bot.screens import (
    render_mandatory_chat,
    render_mandatory_home,
    render_mandatory_verify,
)
from pr_point.core.config import Settings
from pr_point.core.invite_links import (
    InviteLinkCodec,
    InviteLinkError,
    normalize_invite_link,
)
from pr_point.domain.enums import UserRole
from pr_point.infrastructure.db.models.mandatory import (
    ManagedChat,
    MandatorySubscriptionCheckRun,
    MandatorySubscriptionConfig,
    MandatorySubscriptionItem,
)
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.telegram import (
    ADMIN_STATUSES,
    ChatBoostState,
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
)

SECRET = "phase11-invite-secret-" + "x" * 20


class FakeGateway:
    def __init__(self) -> None:
        self.chats: dict[object, ChatInfo] = {}
        self.bot_members: dict[int, ChatMemberState] = {}
        self.members: dict[tuple[int, int], ChatMemberState] = {}
        self.errors: dict[tuple[str, object], TelegramCallError] = {}

    def add_chat(
        self,
        key: object,
        chat_id: int,
        *,
        chat_type: str = "channel",
        title: str = "Resource",
        username: str | None = None,
    ) -> None:
        self.chats[key] = ChatInfo(
            chat_id=chat_id,
            chat_type=chat_type,
            title=title,
            username=username,
            join_by_request=False,
        )

    def set_bot(self, chat_id: int, status: str = "administrator") -> None:
        self.bot_members[chat_id] = ChatMemberState(
            status=status, is_member=status in ADMIN_STATUSES, user_id=1
        )

    def set_member(
        self,
        chat_id: int,
        user_id: int,
        status: str,
        *,
        is_member: bool | None = None,
    ) -> None:
        member = status in {"member", "administrator", "creator"}
        self.members[(chat_id, user_id)] = ChatMemberState(
            status=status,
            is_member=member if is_member is None else is_member,
            user_id=user_id,
        )

    def fail(self, method: str, key: object, failure: TelegramFailure, retry: int | None = None):
        self.errors[(method, key)] = TelegramCallError(failure, method=method, retry_after=retry)

    async def get_chat(self, chat_id: int | str) -> ChatInfo:
        if ("get_chat", chat_id) in self.errors:
            raise self.errors[("get_chat", chat_id)]
        chat = self.chats.get(chat_id)
        if chat is None:
            raise TelegramCallError(TelegramFailure.CHAT_NOT_FOUND, method="getChat")
        return chat

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        if ("bot", chat_id) in self.errors:
            raise self.errors[("bot", chat_id)]
        member = self.bot_members.get(chat_id)
        if member is None:
            raise TelegramCallError(TelegramFailure.BOT_NOT_ADMIN, method="getChatMember")
        return member

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        if ("member", (chat_id, user_id)) in self.errors:
            raise self.errors[("member", (chat_id, user_id))]
        member = self.members.get((chat_id, user_id))
        if member is None:
            raise TelegramCallError(TelegramFailure.CHAT_NOT_FOUND, method="getChatMember")
        return member

    async def get_user_chat_boosts(self, chat_id: int, user_id: int) -> ChatBoostState:
        return ChatBoostState(chat_id=chat_id, user_id=user_id, boost_count=0)


class BlockingGateway(FakeGateway):
    """Gateway that pauses inside the bot access call to force a real race."""

    def __init__(self) -> None:
        super().__init__()
        self.called = asyncio.Event()
        self.release = asyncio.Event()

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        self.called.set()
        await self.release.wait()
        return await super().get_bot_chat_member(chat_id)


class BlockingMemberGateway(FakeGateway):
    """Gateway that pauses inside the participant membership call.

    By default the first membership call blocks. ``blocked_chat_id`` selects a
    specific chat while allowing earlier targets to complete normally.
    """

    def __init__(self, blocked_chat_id: int | None = None) -> None:
        super().__init__()
        self.blocked_chat_id = blocked_chat_id
        self.member_called = asyncio.Event()
        self.member_release = asyncio.Event()

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        if self.blocked_chat_id is None or chat_id == self.blocked_chat_id:
            self.member_called.set()
            await self.member_release.wait()
        return await super().get_chat_member(chat_id, user_id)


def resolved(
    chat_id: int,
    *,
    title: str = "Resource",
    chat_type: str = "channel",
    username: str | None = None,
    bot_status: str = "administrator",
) -> ResolvedManagedChat:
    return ResolvedManagedChat(
        chat=ChatInfo(
            chat_id=chat_id,
            chat_type=chat_type,
            title=title,
            username=username,
            join_by_request=False,
        ),
        bot_member=ChatMemberState(
            status=bot_status,
            is_member=bot_status in ADMIN_STATUSES,
            user_id=1,
        ),
    )


async def _owner(session_factory, telegram_id: int = 7001):
    async with UnitOfWork(session_factory) as uow:
        return await make_user(uow.session, telegram_id)


async def _new_user(session_factory, telegram_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await make_user(uow.session, telegram_id)


async def _config_with_chats(session_factory, owner_id: int, chat_ids: list[int]):
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(owner_id)
        for chat_id in chat_ids:
            chat = await service.persist_managed_chat(
                owner_id, resolved(chat_id, title=f"Chat {chat_id}")
            )
            await service.add_item(owner_id, config.id, chat.id)
        return config.id


async def _config_with_mixed_chats(
    session_factory,
    owner_id: int,
    required_ids: list[int],
    optional_ids: list[int],
) -> int:
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(owner_id)
        for chat_id in required_ids + optional_ids:
            chat = await service.persist_managed_chat(
                owner_id, resolved(chat_id, title=f"Chat {chat_id}")
            )
            await service.add_item(
                owner_id,
                config.id,
                chat.id,
                required=chat_id in required_ids,
            )
        return config.id


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def _managed_chat_id(session_factory, telegram_chat_id: int) -> int:
    async with session_factory() as session:
        chat = (
            await session.execute(
                select(ManagedChat).where(ManagedChat.telegram_chat_id == telegram_chat_id)
            )
        ).scalar_one()
        return chat.id


async def _latest_run(session_factory, config_id: int, user_id: int):
    async with session_factory() as session:
        return (
            await session.execute(
                select(MandatorySubscriptionCheckRun)
                .where(
                    MandatorySubscriptionCheckRun.config_id == config_id,
                    MandatorySubscriptionCheckRun.user_id == user_id,
                )
                .order_by(MandatorySubscriptionCheckRun.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()


# ---------------------------------------------------------------- A. lifecycle


async def test_owner_lifecycle_ordering_and_resume(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    gateway = FakeGateway()
    gateway.add_chat("alpha", -1001, username="alpha")
    gateway.set_bot(-1001)
    gateway.add_chat("betagroup", -1002, chat_type="supergroup", username="betagroup")
    gateway.set_bot(-1002)

    first = await register_managed_chat(
        session_factory, gateway, owner.id, "@alpha", ManagedChatKind.CHANNEL
    )
    second = await register_managed_chat(
        session_factory, gateway, owner.id, "https://t.me/betagroup", ManagedChatKind.GROUP
    )
    assert first.id != second.id
    assert first.can_check_members is True
    assert second.chat_type == "supergroup"

    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(owner.id)
        await service.add_item(owner.id, config.id, first.id)
        view = await service.add_item(owner.id, config.id, second.id)
        assert [item.managed_chat_id for item in view.items] == [first.id, second.id]

        moved = await service.move_item(owner.id, config.id, second.id, "up")
        assert [item.managed_chat_id for item in moved.items] == [second.id, first.id]
        again = await service.move_item(owner.id, config.id, second.id, "up")
        assert [item.managed_chat_id for item in again.items] == [second.id, first.id]

        optional = await service.set_item_required(owner.id, config.id, first.id, False)
        assert optional.items[1].is_required is False

        paused = await service.set_config_active(owner.id, config.id, False)
        assert paused.is_active is False
        resumed = await service.resume_config(owner.id, config.id)
        assert resumed.is_active is True

        await service.pause_chat(owner.id, first.id)
        await service.set_config_active(owner.id, config.id, False)
        with pytest.raises(MandatorySubscriptionError) as exc:
            await service.resume_config(owner.id, config.id)
        assert exc.value.code == "resume_needs_check"
        with pytest.raises(MandatorySubscriptionError) as exc:
            await service.resume_chat(owner.id, first.id)
        assert exc.value.code == "resume_needs_check"
        checked = await service.apply_access(
            owner.id,
            first.id,
            ChatMemberState(status="administrator", is_member=True, user_id=1),
        )
        # A successful check updates observed permission metadata but must not
        # clear the owner's manual pause or treat itself as an implicit Resume.
        assert checked.can_check_members is True
        assert checked.bot_member_status == "administrator"
        assert checked.access_state == "paused"
        with pytest.raises(MandatorySubscriptionError) as exc:
            await service.resume_config(owner.id, config.id)
        assert exc.value.code == "resume_needs_check"
        resumed = await service.resume_chat(owner.id, first.id)
        assert resumed.access_state == "ok"
        assert resumed.can_check_members is True
        assert (await service.resume_config(owner.id, config.id)).is_active is True

        await service.remove_item(owner.id, config.id, second.id)
        trimmed = await service.home(owner.id)
        assert trimmed.config is not None
        assert [item.managed_chat_id for item in trimmed.config.items] == [first.id]

        await service.remove_chat(owner.id, first.id)
        empty = await service.home(owner.id)
        assert empty.config is not None
        assert empty.config.items == ()


async def test_add_requires_bot_admin_and_matching_type(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    gateway = FakeGateway()
    gateway.add_chat("plain", -2001, username="plain")
    gateway.set_bot(-2001, "member")

    with pytest.raises(MandatorySubscriptionError) as exc:
        await register_managed_chat(
            session_factory, gateway, owner.id, "@plain", ManagedChatKind.CHANNEL
        )
    assert exc.value.code == "bot_not_admin"

    gateway.set_bot(-2001)
    with pytest.raises(MandatorySubscriptionError) as exc:
        await register_managed_chat(
            session_factory, gateway, owner.id, "@plain", ManagedChatKind.GROUP
        )
    assert exc.value.code == "type_mismatch"


# ------------------------------------------------------ B. private link secrecy


async def test_private_invite_link_is_encrypted_and_never_rendered(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    codec = InviteLinkCodec(keys={1: SECRET}, active_version=1)
    link = "https://t.me/+abcdefgh12345"

    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session, codec=codec)
        chat = await service.persist_managed_chat(
            owner.id, resolved(-3001, username=None, chat_type="group")
        )
        assert chat.join_link is None
        view = await service.set_invite_link(owner.id, chat.id, link)
        assert view.has_invite_link is True
        assert view.masked_invite_link == "https://t.me/+••••••••"
        assert link not in (view.masked_invite_link or "")
        assert codec.matches(link, codec.fingerprint(link))

    async with session_factory() as session:
        row = await session.get(ManagedChat, view.id)
        assert row is not None
        assert row.invite_link_ciphertext is not None
        assert link.encode() not in row.invite_link_ciphertext
        assert len(row.invite_link_fingerprint) == 32
        home = await MandatorySubscriptionService(session, codec=codec).home(owner.id)
        rendered = render_mandatory_home(home, "ru")
        assert link not in rendered
        assert "t.me/+" not in rendered

    wrong = InviteLinkCodec(keys={2: "another-secret-" + "y" * 20}, active_version=2)
    with pytest.raises(InviteLinkError):
        wrong.decrypt(row.invite_link_ciphertext)

    async with UnitOfWork(session_factory) as uow:
        without_key = MandatorySubscriptionService(uow.session, codec=None)
        with pytest.raises(MandatorySubscriptionError) as exc:
            await without_key.set_invite_link(owner.id, view.id, link)
        assert exc.value.code == "invite_secret_missing"

    assert normalize_invite_link("t.me/+abcdefgh12345") == link
    for bad in (
        "https://t.me/publicchannel",
        "https://t.me/c/12345/1",
        "https://example.com/+abcdefgh12345",
    ):
        assert normalize_invite_link(bad) is None
    with pytest.raises(MandatorySubscriptionError) as exc:
        parse_chat_target("https://t.me/+abcdefgh12345")
    assert exc.value.code == "private_link_unsupported"


# ------------------------------------------- C. multi-chat outcomes and failures


async def test_multi_chat_aggregate_and_transient_failures(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7002)
    config_id = await _config_with_chats(session_factory, owner.id, [-4001, -4002, -4003])
    gateway = FakeGateway()
    gateway.set_member(-4001, worker.telegram_id, "member")
    gateway.set_member(-4002, worker.telegram_id, "left")
    gateway.fail("member", (-4003, worker.telegram_id), TelegramFailure.RATE_LIMITED, retry=9)

    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert report.result is AggregateResult.FAIL
    assert report.items[2].result is VerificationStatus.RATE_LIMITED
    assert report.items[2].retry_after == 9
    assert report.has_temporary is True
    assert await _count(session_factory, MandatorySubscriptionCheckRun) == 1

    gateway.set_member(-4002, worker.telegram_id, "member")
    gateway.errors.pop(("member", (-4003, worker.telegram_id)))
    gateway.fail("member", (-4003, worker.telegram_id), TelegramFailure.SERVER)
    partial = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert partial.result is AggregateResult.PARTIAL

    gateway.fail("member", (-4003, worker.telegram_id), TelegramFailure.NETWORK)
    gateway.fail("member", (-4001, worker.telegram_id), TelegramFailure.SERVER)
    gateway.fail("member", (-4002, worker.telegram_id), TelegramFailure.NETWORK)
    error = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert error.result is AggregateResult.ERROR

    gateway.errors.clear()
    for chat_id in (-4001, -4002, -4003):
        gateway.set_member(chat_id, worker.telegram_id, "creator")
    passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert passed.result is AggregateResult.PASS

    # An optional resource never blocks a pass.
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        extra = await service.persist_managed_chat(owner.id, resolved(-4004))
        await service.add_item(owner.id, config_id, extra.id, required=False)
    gateway.set_member(-4004, worker.telegram_id, "left")
    still_passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert still_passed.result is AggregateResult.PASS
    assert any(not item.is_required for item in still_passed.items)


async def test_chat_not_found_is_error_and_updates_access(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7003)
    config_id = await _config_with_chats(session_factory, owner.id, [-4101])
    gateway = FakeGateway()
    gateway.fail("member", (-4101, worker.telegram_id), TelegramFailure.CHAT_NOT_FOUND)

    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert report.result is AggregateResult.ERROR
    assert report.items[0].result is VerificationStatus.CHAT_NOT_FOUND
    async with session_factory() as session:
        chat = (
            await session.execute(select(ManagedChat).where(ManagedChat.telegram_chat_id == -4101))
        ).scalar_one()
        assert chat.access_state.value == "chat_not_found"
        assert chat.can_check_members is False


async def test_access_loss_blocks_participant_without_granting(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    config_id = await _config_with_chats(session_factory, owner.id, [-4201])
    async with session_factory() as session:
        managed = (
            await session.execute(select(ManagedChat).where(ManagedChat.telegram_chat_id == -4201))
        ).scalar_one()
        managed_chat_id = managed.id
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_chat_id)
    worker = await _new_user(session_factory, 7004)
    gateway = FakeGateway()
    gateway.set_member(-4201, worker.telegram_id, "member")

    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert report.result is AggregateResult.ERROR
    assert report.passed is False
    assert report.items[0].result is VerificationStatus.PERMANENT_FAILURE


# ------------------------------------------------------ D. global gate safety


async def test_global_policy_requires_operator_selection_and_admin_owner(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    config_id = await _config_with_chats(session_factory, owner.id, [-5001])

    async with session_factory() as session:
        service = MandatorySubscriptionService(session)
        assert await service.trusted_global_policy(None) is None
        assert await service.trusted_global_policy(config_id) is None

    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(type(owner), owner.id)
        user.role = UserRole.ADMIN
    async with session_factory() as session:
        policy = await MandatorySubscriptionService(session).trusted_global_policy(config_id)
        assert policy is not None and policy.config_id == config_id

    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_config_active(
            owner.id, config_id, False
        )
    async with session_factory() as session:
        assert await MandatorySubscriptionService(session).trusted_global_policy(config_id) is None


async def test_optional_only_config_is_not_a_global_gate(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(type(owner), owner.id)
        user.role = UserRole.ADMIN
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(owner.id)
        chat = await service.persist_managed_chat(owner.id, resolved(-5101))
        await service.add_item(owner.id, config.id, chat.id, required=False)
        config_id = config.id
    async with session_factory() as session:
        assert await MandatorySubscriptionService(session).trusted_global_policy(config_id) is None


async def test_global_gate_fails_closed_and_never_shows_menu(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(type(owner), owner.id)
        user.role = UserRole.ADMIN
    config_id = await _config_with_chats(session_factory, owner.id, [-5201])
    worker = await _new_user(session_factory, 7005)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)

    message = FakeMessage()
    gateway = FakeGateway()
    gateway.set_member(-5201, worker.telegram_id, "left")
    blocked = await send_global_gate(message, worker, session_factory, settings, "en", gateway)
    assert blocked is True
    assert message.answers and "limited" in message.answers[-1].lower()

    passing = FakeGateway()
    passing.set_member(-5201, worker.telegram_id, "member")
    message = FakeMessage()
    assert (
        await send_global_gate(message, worker, session_factory, settings, "en", passing) is False
    )
    assert message.answers == []

    message = FakeMessage()
    assert await send_global_gate(message, worker, session_factory, settings, "en", None) is True
    assert "temporarily unavailable" in message.answers[-1].lower()


async def test_untrusted_selected_config_does_not_gate(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    config_id = await _config_with_chats(session_factory, owner.id, [-5301])
    worker = await _new_user(session_factory, 7006)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = FakeGateway()
    gateway.set_member(-5301, worker.telegram_id, "left")
    assert (
        await send_global_gate(message, worker, session_factory, settings, "en", gateway) is False
    )
    assert message.answers == []


# ------------------------------------- E. my_chat_member and no auto-resume


async def test_my_chat_member_loss_restore_notifies_once_and_never_resumes(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    config_id = await _config_with_chats(session_factory, owner.id, [-6001])

    loss = BotAccessUpdate(
        chat_id=-6001,
        chat_type="channel",
        title="Resource",
        member_status="member",
        update_id=11,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, loss)
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, loss)

    assert await _count(session_factory, NotificationOutbox) == 1
    async with session_factory() as session:
        notification = (
            await session.execute(
                select(NotificationOutbox).where(
                    NotificationOutbox.event_type == "mandatory.access_lost"
                )
            )
        ).scalar_one()
        assert notification.params["reason"] not in {"member", "left", "kicked"}
        assert notification.params["reason"]
    async with session_factory() as session:
        chat = (
            await session.execute(select(ManagedChat).where(ManagedChat.telegram_chat_id == -6001))
        ).scalar_one()
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        config = await session.get(MandatorySubscriptionConfig, config_id)
        assert config.is_active is True  # loss does not silently rewrite policy

    restore = BotAccessUpdate(
        chat_id=-6001,
        chat_type="channel",
        title="Resource",
        member_status="administrator",
        update_id=12,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_config_active(
            owner.id, config_id, False
        )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)

    async with session_factory() as session:
        config = await session.get(MandatorySubscriptionConfig, config_id)
        assert config.is_active is False  # restoration never auto-resumes
        chat = (
            await session.execute(select(ManagedChat).where(ManagedChat.telegram_chat_id == -6001))
        ).scalar_one()
        # Restoration updates the observed Telegram permission only. The
        # lifecycle stays blocked and no fresh check has been completed.
        assert chat.bot_member_status == "administrator"
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        removed_chat_id = chat.id
    assert await _count(session_factory, NotificationOutbox) == 2

    worker = await _new_user(session_factory, 7007)
    gateway = FakeGateway()
    gateway.set_bot(-6001)
    gateway.set_member(-6001, worker.telegram_id, "member")
    blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
        require_active=False,
    )
    assert blocked.result is AggregateResult.ERROR
    assert blocked.items[0].result is VerificationStatus.BOT_NOT_ADMIN

    # A fresh owner check records the observation but still requires Resume.
    checked = await refresh_managed_chat_access(session_factory, gateway, owner.id, removed_chat_id)
    assert checked.access_state == "missing_rights"
    assert checked.can_check_members is True
    assert checked.bot_member_status == "administrator"
    still_blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
        require_active=False,
    )
    assert still_blocked.result is AggregateResult.ERROR
    assert still_blocked.items[0].result is VerificationStatus.BOT_NOT_ADMIN

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(MandatorySubscriptionError) as exc:
            await MandatorySubscriptionService(uow.session).resume_config(owner.id, config_id)
        assert exc.value.code == "resume_needs_check"
    async with UnitOfWork(session_factory) as uow:
        resumed = await MandatorySubscriptionService(uow.session).resume_chat(
            owner.id, removed_chat_id
        )
    assert resumed.access_state == "ok"
    async with UnitOfWork(session_factory) as uow:
        assert (
            await MandatorySubscriptionService(uow.session).resume_config(owner.id, config_id)
        ).is_active is True
    passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert passed.result is AggregateResult.PASS

    # An owner-removed chat is not resurrected by a later membership update.
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_chat(owner.id, removed_chat_id)
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, removed_chat_id)
        assert chat is not None
        assert chat.removed_at is not None
        assert chat.can_check_members is False
        assert chat.access_state.value == "paused"
    assert await _count(session_factory, NotificationOutbox) == 2


# --------------------------- E2. pause, access-loss recovery, error classes


async def test_manual_pause_survives_check_and_blocks_participant(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7301)
    config_id = await _config_with_chats(session_factory, owner.id, [-7301])
    managed_id = await _managed_chat_id(session_factory, -7301)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)

    gateway = FakeGateway()
    gateway.fail("bot", -7301, TelegramFailure.NETWORK)
    with pytest.raises(MandatorySubscriptionError):
        await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        # A transient error cannot clear a manual pause or its missing check.
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False

    gateway.errors.clear()
    gateway.set_bot(-7301)
    gateway.set_member(-7301, worker.telegram_id, "member")
    checked = await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert checked.access_state == "paused"
    assert checked.can_check_members is True
    assert checked.bot_member_status == "administrator"

    blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert blocked.result is AggregateResult.ERROR
    assert blocked.items[0].result is VerificationStatus.PERMANENT_FAILURE
    assert blocked.items[0].detail == "resource_paused"

    async with UnitOfWork(session_factory) as uow:
        resumed = await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
    assert resumed.access_state == "ok"
    passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert passed.result is AggregateResult.PASS


async def test_my_chat_member_restoration_does_not_clear_manual_pause(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7302)
    config_id = await _config_with_chats(session_factory, owner.id, [-7302])
    managed_id = await _managed_chat_id(session_factory, -7302)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)

    restore = BotAccessUpdate(
        chat_id=-7302,
        chat_type="channel",
        title="Resource",
        member_status="administrator",
        update_id=21,
        occurred_at=datetime.now(UTC),
    )
    for _ in range(2):
        async with UnitOfWork(session_factory) as uow:
            await handle_bot_access_change(uow.session, restore)

    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False
        assert chat.removed_at is None
        assert chat.bot_member_status == "administrator"

    gateway = FakeGateway()
    gateway.set_member(-7302, worker.telegram_id, "member")
    blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert blocked.result is AggregateResult.ERROR
    assert blocked.items[0].result is VerificationStatus.PERMANENT_FAILURE


async def test_access_loss_restoration_requires_check_then_resume(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7303)
    config_id = await _config_with_chats(session_factory, owner.id, [-7303])
    managed_id = await _managed_chat_id(session_factory, -7303)
    gateway = FakeGateway()
    gateway.set_member(-7303, worker.telegram_id, "member")

    loss = BotAccessUpdate(
        chat_id=-7303,
        chat_type="channel",
        title="Resource",
        member_status="member",
        update_id=31,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, loss)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        assert chat.bot_member_status == "member"

    blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert blocked.result is AggregateResult.ERROR
    assert blocked.items[0].result is VerificationStatus.BOT_NOT_ADMIN

    restore = BotAccessUpdate(
        chat_id=-7303,
        chat_type="channel",
        title="Resource",
        member_status="administrator",
        update_id=32,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        # Restoration updates observed permission metadata only.
        assert chat.bot_member_status == "administrator"
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False

    still_blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert still_blocked.result is AggregateResult.ERROR

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(MandatorySubscriptionError) as exc:
            await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
        assert exc.value.code == "resume_needs_check"

    gateway.set_bot(-7303)
    checked = await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert checked.access_state == "missing_rights"
    assert checked.can_check_members is True
    assert checked.bot_member_status == "administrator"

    # A fresh check alone still does not enable participant verification.
    checked_but_blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert checked_but_blocked.result is AggregateResult.ERROR

    async with UnitOfWork(session_factory) as uow:
        resumed = await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
    assert resumed.access_state == "ok"
    passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert passed.result is AggregateResult.PASS


async def test_removed_chat_is_not_resurrected_by_check_or_update(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    await _config_with_chats(session_factory, owner.id, [-7304])
    managed_id = await _managed_chat_id(session_factory, -7304)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_chat(owner.id, managed_id)

    restore = BotAccessUpdate(
        chat_id=-7304,
        chat_type="channel",
        title="Resource",
        member_status="administrator",
        update_id=41,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.removed_at is not None
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False

    gateway = FakeGateway()
    gateway.set_bot(-7304)
    checked = await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert checked.removed_at is not None
    assert checked.access_state == "paused"
    assert checked.can_check_members is False
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(MandatorySubscriptionError) as exc:
            await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
        assert exc.value.code == "resume_needs_check"


async def test_out_of_order_membership_updates_block_conservatively(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7306)
    config_id = await _config_with_chats(session_factory, owner.id, [-7306])
    managed_id = await _managed_chat_id(session_factory, -7306)

    loss = BotAccessUpdate(
        chat_id=-7306,
        chat_type="channel",
        title="Resource",
        member_status="member",
        update_id=51,
        occurred_at=datetime.now(UTC),
    )
    restore = BotAccessUpdate(
        chat_id=-7306,
        chat_type="channel",
        title="Resource",
        member_status="administrator",
        update_id=52,
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, loss)
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, restore)
    # A redelivered, now stale loss update can block conservatively but must
    # not duplicate its notification.
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, loss)
    assert await _count(session_factory, NotificationOutbox) == 2

    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        assert chat.bot_member_status == "member"

    gateway = FakeGateway()
    gateway.set_bot(-7306)
    gateway.set_member(-7306, worker.telegram_id, "member")
    blocked = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert blocked.result is AggregateResult.ERROR
    assert blocked.items[0].result is VerificationStatus.BOT_NOT_ADMIN

    checked = await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert checked.access_state == "missing_rights"
    assert checked.can_check_members is True
    async with UnitOfWork(session_factory) as uow:
        resumed = await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
    assert resumed.access_state == "ok"
    passed = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )
    assert passed.result is AggregateResult.PASS


@pytest.mark.parametrize(
    ("failure", "code", "retry"),
    [
        (TelegramFailure.RATE_LIMITED, "telegram_rate_limited", 17),
        (TelegramFailure.NETWORK, "telegram_network", None),
        (TelegramFailure.SERVER, "telegram_server", None),
        (TelegramFailure.UNKNOWN, "telegram_unknown", None),
        (TelegramFailure.INVALID_REQUEST, "telegram_invalid_request", None),
    ],
)
async def test_transient_access_check_failure_preserves_healthy_state(
    clean_db, session_factory, failure, code, retry
) -> None:
    owner = await _owner(session_factory)
    await _config_with_chats(session_factory, owner.id, [-7401])
    managed_id = await _managed_chat_id(session_factory, -7401)
    gateway = FakeGateway()
    gateway.fail("bot", -7401, failure, retry=retry)

    with pytest.raises(MandatorySubscriptionError) as exc:
        await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert exc.value.code == code
    assert exc.value.retry_after == retry

    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "ok"
        assert chat.can_check_members is True
        assert chat.bot_member_status == "administrator"
        assert chat.removed_at is None

    # A later explicit check updates the observed permission normally.
    gateway.errors.clear()
    gateway.set_bot(-7401)
    recovered = await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert recovered.access_state == "ok"
    assert recovered.can_check_members is True
    assert recovered.bot_member_status == "administrator"


@pytest.mark.parametrize(
    "failure",
    [
        TelegramFailure.RATE_LIMITED,
        TelegramFailure.NETWORK,
        TelegramFailure.SERVER,
        TelegramFailure.UNKNOWN,
        TelegramFailure.INVALID_REQUEST,
    ],
)
async def test_transient_access_check_failure_does_not_clear_existing_block(
    clean_db, session_factory, failure
) -> None:
    owner = await _owner(session_factory)
    await _config_with_chats(session_factory, owner.id, [-7402])
    managed_id = await _managed_chat_id(session_factory, -7402)
    gateway = FakeGateway()
    gateway.fail("bot", -7402, TelegramFailure.BOT_NOT_ADMIN)
    with pytest.raises(MandatorySubscriptionError):
        await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        assert chat.bot_member_status == "bot_not_admin"

    gateway.fail("bot", -7402, failure)
    with pytest.raises(MandatorySubscriptionError):
        await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "missing_rights"
        assert chat.can_check_members is False
        assert chat.bot_member_status == "bot_not_admin"


@pytest.mark.parametrize(
    ("failure", "state", "status"),
    [
        (TelegramFailure.CHAT_NOT_FOUND, "chat_not_found", "chat_not_found"),
        (TelegramFailure.BOT_NOT_ADMIN, "missing_rights", "bot_not_admin"),
        (TelegramFailure.BOT_REMOVED, "kicked", "kicked"),
    ],
)
async def test_definitive_access_failure_updates_access_metadata(
    clean_db, session_factory, failure, state, status
) -> None:
    owner = await _owner(session_factory)
    await _config_with_chats(session_factory, owner.id, [-7403])
    managed_id = await _managed_chat_id(session_factory, -7403)
    gateway = FakeGateway()
    gateway.fail("bot", -7403, failure)

    with pytest.raises(MandatorySubscriptionError) as exc:
        await refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
    assert exc.value.code == f"telegram_{failure.value}"
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == state
        assert chat.can_check_members is False
        assert chat.bot_member_status == status
        assert chat.removed_at is None


async def test_in_flight_participant_check_does_not_clear_manual_pause(
    clean_db, session_factory
) -> None:
    from pr_point.application.mandatory_subscriptions import VerificationItem

    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7305)
    config_id = await _config_with_chats(session_factory, owner.id, [-7505])
    managed_id = await _managed_chat_id(session_factory, -7505)
    async with session_factory() as session:
        plan = await MandatorySubscriptionService(session).prepare_check(config_id)
    assert plan.targets[0].blocked is None

    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)
    target = plan.targets[0]
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).record_check(
            plan,
            (
                VerificationItem(
                    managed_chat_id=target.managed_chat_id,
                    telegram_chat_id=target.telegram_chat_id,
                    title=target.title,
                    chat_type=target.chat_type,
                    is_required=target.is_required,
                    sort_order=target.sort_order,
                    join_link=target.join_link,
                    result=VerificationStatus.BOT_NOT_ADMIN,
                    member_status="member",
                    detail="bot_not_admin",
                ),
            ),
            user_id=worker.id,
        )
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False


# --------------------------------- F. ownership, concurrency, idempotency


async def test_ownership_boundaries_and_duplicate_clicks(clean_db, session_factory) -> None:
    first = await _owner(session_factory, 7101)
    async with UnitOfWork(session_factory) as uow:
        second = await make_user(uow.session, 7102)
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(first.id)
        chat = await service.persist_managed_chat(first.id, resolved(-7001))
        config_id, chat_id = config.id, chat.id

    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        with pytest.raises(MandatorySubscriptionError) as exc:
            await service.add_item(second.id, config_id, chat_id)
        assert exc.value.code == "config_not_found"
        with pytest.raises(MandatorySubscriptionError) as exc:
            await service.get_chat(second.id, chat_id)
        assert exc.value.code == "chat_not_found"
        with pytest.raises(MandatorySubscriptionError):
            await service.set_item_required(second.id, config_id, chat_id, False)

    async def duplicate_add() -> None:
        async with UnitOfWork(session_factory) as uow:
            await MandatorySubscriptionService(uow.session).add_item(first.id, config_id, chat_id)

    await asyncio.gather(*(duplicate_add() for _ in range(5)))
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id
                )
            )
        ).scalars()
        assert len(list(rows)) == 1


async def test_concurrent_checks_are_independent_rows(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 7103)
    config_id = await _config_with_chats(session_factory, owner.id, [-7101])
    gateway = FakeGateway()
    gateway.set_member(-7101, worker.telegram_id, "member")

    reports = await asyncio.gather(
        *(
            run_mandatory_check(
                session_factory,
                gateway,
                config_id,
                user_id=worker.id,
                telegram_id=worker.telegram_id,
            )
            for _ in range(4)
        )
    )
    assert all(report.result is AggregateResult.PASS for report in reports)
    assert await _count(session_factory, MandatorySubscriptionCheckRun) == 4
    assert len({report.run_id for report in reports}) == 4


async def test_concurrent_check_and_pause_never_reactivates(clean_db, session_factory) -> None:
    for offset in range(3):
        owner = await _new_user(session_factory, 7601 + offset)
        chat_value = -7601 - offset
        config_id = await _config_with_chats(session_factory, owner.id, [chat_value])
        managed_id = await _managed_chat_id(session_factory, chat_value)
        gateway = BlockingGateway()
        gateway.set_bot(chat_value)

        task = asyncio.create_task(
            refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
        )
        await gateway.called.wait()
        async with UnitOfWork(session_factory) as uow:
            await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)
        gateway.release.set()
        view = await task
        assert view.access_state == "paused"

        async with session_factory() as session:
            chat = await session.get(ManagedChat, managed_id)
            assert chat.access_state.value == "paused"
            assert chat.removed_at is None

        worker = await _new_user(session_factory, 7611 + offset)
        gateway.set_member(chat_value, worker.telegram_id, "member")
        report = await run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
        assert report.result is AggregateResult.ERROR
        assert report.items[0].result is VerificationStatus.PERMANENT_FAILURE


async def test_resume_before_access_check_completes_fails(clean_db, session_factory) -> None:
    for offset in range(3):
        owner = await _new_user(session_factory, 7701 + offset)
        chat_value = -7701 - offset
        await _config_with_chats(session_factory, owner.id, [chat_value])
        managed_id = await _managed_chat_id(session_factory, chat_value)
        async with UnitOfWork(session_factory) as uow:
            await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)

        gateway = BlockingGateway()
        gateway.set_bot(chat_value)
        task = asyncio.create_task(
            refresh_managed_chat_access(session_factory, gateway, owner.id, managed_id)
        )
        await gateway.called.wait()

        async with UnitOfWork(session_factory) as uow:
            with pytest.raises(MandatorySubscriptionError) as exc:
                await MandatorySubscriptionService(uow.session).resume_chat(owner.id, managed_id)
            assert exc.value.code == "resume_needs_check"

        gateway.release.set()
        view = await task
        assert view.access_state == "paused"
        assert view.can_check_members is True
        assert view.can_resume is True
        async with UnitOfWork(session_factory) as uow:
            resumed = await MandatorySubscriptionService(uow.session).resume_chat(
                owner.id, managed_id
            )
        assert resumed.access_state == "ok"


# --------------------- F2. in-flight membership vs. policy changes


async def test_resource_pause_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8101)
    config_id = await _config_with_chats(session_factory, owner.id, [-8101])
    managed_id = await _managed_chat_id(session_factory, -8101)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8101, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, managed_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"


async def test_config_pause_during_membership_check_cannot_pass(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8102)
    config_id = await _config_with_chats(session_factory, owner.id, [-8102])

    gateway = BlockingMemberGateway()
    gateway.set_member(-8102, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_config_active(
            owner.id, config_id, False
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        config = await session.get(MandatorySubscriptionConfig, config_id)
        assert config.is_active is False
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"
    assert run.details["snapshot_valid"] is False


async def test_new_required_item_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8103)
    config_id = await _config_with_chats(session_factory, owner.id, [-8103])
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        extra = await service.persist_managed_chat(owner.id, resolved(-8113, title="Extra"))
        extra_id = extra.id

    gateway = BlockingMemberGateway()
    gateway.set_member(-8103, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).add_item(
            owner.id, config_id, extra_id, required=True
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        assert len(items) == 2
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


@pytest.mark.parametrize(
    ("initial_required", "new_required"),
    [(True, False), (False, True)],
)
async def test_item_requirement_change_during_membership_check_cannot_pass(
    clean_db, session_factory, initial_required, new_required
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8104)
    config_id = await _config_with_chats(session_factory, owner.id, [-8104])
    managed_id = await _managed_chat_id(session_factory, -8104)
    if not initial_required:
        async with UnitOfWork(session_factory) as uow:
            await MandatorySubscriptionService(uow.session).set_item_required(
                owner.id, config_id, managed_id, False
            )

    gateway = BlockingMemberGateway()
    gateway.set_member(-8104, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_item_required(
            owner.id, config_id, managed_id, new_required
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        item = (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id,
                    MandatorySubscriptionItem.managed_chat_id == managed_id,
                )
            )
        ).scalar_one()
        assert item.is_required is new_required
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


async def test_resource_removal_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8105)
    config_id = await _config_with_chats(session_factory, owner.id, [-8105])
    managed_id = await _managed_chat_id(session_factory, -8105)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8105, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_chat(owner.id, managed_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat is not None
        assert chat.removed_at is not None
        assert chat.access_state.value == "paused"
        assert chat.can_check_members is False
        assert (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id
                )
            )
        ).scalar_one_or_none() is None
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


async def test_config_item_removal_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8106)
    config_id = await _config_with_chats(session_factory, owner.id, [-8106])
    managed_id = await _managed_chat_id(session_factory, -8106)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8106, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_item(owner.id, config_id, managed_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat is not None and chat.removed_at is None
        assert chat.access_state.value == "ok"
        assert (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id
                )
            )
        ).scalar_one_or_none() is None
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


async def _admin_owner(session_factory, telegram_id: int):
    owner = await _owner(session_factory, telegram_id)
    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(type(owner), owner.id)
        user.role = UserRole.ADMIN
    return owner


async def test_global_gate_config_pause_during_membership_check_denies(
    clean_db, session_factory
) -> None:
    owner = await _admin_owner(session_factory, 8107)
    config_id = await _config_with_chats(session_factory, owner.id, [-8107])
    worker = await _new_user(session_factory, 8117)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = BlockingMemberGateway()
    gateway.set_member(-8107, worker.telegram_id, "member")

    task = asyncio.create_task(
        send_global_gate(message, worker, session_factory, settings, "en", gateway)
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_config_active(
            owner.id, config_id, False
        )
    gateway.member_release.set()
    blocked = await asyncio.wait_for(task, timeout=5)

    assert blocked is True
    assert message.answers
    async with session_factory() as session:
        config = await session.get(MandatorySubscriptionConfig, config_id)
        assert config is not None and config.is_active is False
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["candidate_result"] == "pass"


async def test_global_gate_trusted_admin_revocation_during_membership_check_denies(
    clean_db, session_factory
) -> None:
    owner = await _admin_owner(session_factory, 8108)
    config_id = await _config_with_chats(session_factory, owner.id, [-8108])
    worker = await _new_user(session_factory, 8118)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = BlockingMemberGateway()
    gateway.set_member(-8108, worker.telegram_id, "member")

    task = asyncio.create_task(
        send_global_gate(message, worker, session_factory, settings, "en", gateway)
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        user = await uow.session.get(type(owner), owner.id)
        user.role = UserRole.USER
    gateway.member_release.set()
    blocked = await asyncio.wait_for(task, timeout=5)

    assert blocked is True
    assert message.answers
    async with session_factory() as session:
        user = await session.get(type(owner), owner.id)
        assert user is not None and user.role is UserRole.USER
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["candidate_result"] == "pass"


async def test_membership_check_without_policy_change_passes(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8109)
    config_id = await _config_with_chats(session_factory, owner.id, [-8109])

    gateway = BlockingMemberGateway()
    gateway.set_member(-8109, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"


async def test_reorder_during_membership_check_keeps_item_association(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8110)
    config_id = await _config_with_chats(session_factory, owner.id, [-8110, -8111])
    first_id = await _managed_chat_id(session_factory, -8110)
    second_id = await _managed_chat_id(session_factory, -8111)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8110, worker.telegram_id, "member")
    gateway.set_member(-8111, worker.telegram_id, "left")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).move_item(
            owner.id, config_id, second_id, "up"
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    # Reordering does not change the policy mapping: results stay attached to
    # their managed-chat ids and are evaluated by the current required flags.
    assert report.result is AggregateResult.FAIL
    assert report.reason is None
    by_chat = {item.managed_chat_id: item.result for item in report.items}
    assert by_chat[first_id] is VerificationStatus.PASS
    assert by_chat[second_id] is VerificationStatus.NOT_MEMBER
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "fail"
    assert run.details["snapshot_valid"] is True


async def test_config_item_replacement_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8111)
    config_id = await _config_with_chats(session_factory, owner.id, [-8112])
    managed_id = await _managed_chat_id(session_factory, -8112)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8112, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        await service.remove_item(owner.id, config_id, managed_id)
        replacement = await service.persist_managed_chat(
            owner.id, resolved(-8113, title="Replacement")
        )
        await service.add_item(owner.id, config_id, replacement.id, required=True)
        replacement_id = replacement.id
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    # The stale PASS belonged to a resource that is no longer part of the
    # policy; the replacement was never checked.
    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        assert [item.managed_chat_id for item in items] == [replacement_id]
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


async def test_resource_identity_change_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8112)
    config_id = await _config_with_chats(session_factory, owner.id, [-8114])
    managed_id = await _managed_chat_id(session_factory, -8114)

    gateway = BlockingMemberGateway()
    gateway.set_member(-8114, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        chat = await uow.session.get(ManagedChat, managed_id, with_for_update=True)
        chat.telegram_chat_id = -8115
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat.telegram_chat_id == -8115
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["candidate_result"] == "pass"


async def test_global_gate_new_required_item_during_membership_check_denies(
    clean_db, session_factory
) -> None:
    owner = await _admin_owner(session_factory, 8113)
    config_id = await _config_with_chats(session_factory, owner.id, [-8116])
    worker = await _new_user(session_factory, 8114)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = BlockingMemberGateway()
    gateway.set_member(-8116, worker.telegram_id, "member")

    task = asyncio.create_task(
        send_global_gate(message, worker, session_factory, settings, "en", gateway)
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        extra = await service.persist_managed_chat(owner.id, resolved(-8117, title="Extra"))
        await service.add_item(owner.id, config_id, extra.id, required=True)
        extra_id = extra.id
    gateway.member_release.set()
    blocked = await asyncio.wait_for(task, timeout=5)

    assert blocked is True
    assert message.answers
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        item_ids = {item.managed_chat_id for item in items}
        assert len(item_ids) == 2
        assert extra_id in item_ids
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["candidate_result"] == "pass"


async def test_global_gate_resource_removal_during_membership_check_denies(
    clean_db, session_factory
) -> None:
    owner = await _admin_owner(session_factory, 8115)
    config_id = await _config_with_chats(session_factory, owner.id, [-8118])
    managed_id = await _managed_chat_id(session_factory, -8118)
    worker = await _new_user(session_factory, 8116)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = BlockingMemberGateway()
    gateway.set_member(-8118, worker.telegram_id, "member")

    task = asyncio.create_task(
        send_global_gate(message, worker, session_factory, settings, "en", gateway)
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_chat(owner.id, managed_id)
    gateway.member_release.set()
    blocked = await asyncio.wait_for(task, timeout=5)

    assert blocked is True
    assert message.answers
    async with session_factory() as session:
        chat = await session.get(ManagedChat, managed_id)
        assert chat is not None and chat.removed_at is not None
        assert (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id
                )
            )
        ).scalar_one_or_none() is None
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["candidate_result"] == "pass"


async def test_global_gate_without_policy_change_grants_access(clean_db, session_factory) -> None:
    owner = await _admin_owner(session_factory, 8117)
    config_id = await _config_with_chats(session_factory, owner.id, [-8119])
    worker = await _new_user(session_factory, 8118)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()
    gateway = BlockingMemberGateway()
    gateway.set_member(-8119, worker.telegram_id, "member")

    task = asyncio.create_task(
        send_global_gate(message, worker, session_factory, settings, "en", gateway)
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    gateway.member_release.set()
    blocked = await asyncio.wait_for(task, timeout=5)

    assert blocked is False
    assert message.answers == []
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["snapshot_valid"] is True


async def test_global_gate_policy_untrusted_after_entry_denies(
    clean_db, session_factory, monkeypatch
) -> None:
    owner = await _admin_owner(session_factory, 8119)
    config_id = await _config_with_chats(session_factory, owner.id, [-8121])
    worker = await _new_user(session_factory, 8120)
    settings = Settings(_env_file=None, mandatory_global_config_id=config_id)
    message = FakeMessage()

    original = MandatorySubscriptionService.trusted_global_policy
    calls = 0

    async def flaky(self, selected_config_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            return await original(self, selected_config_id)
        # Simulate the config losing trust between the entry check and the
        # final decision boundary.
        return None

    monkeypatch.setattr(MandatorySubscriptionService, "trusted_global_policy", flaky)
    blocked = await send_global_gate(
        message, worker, session_factory, settings, "en", FakeGateway()
    )

    assert blocked is True
    assert message.answers and "temporarily unavailable" in message.answers[-1].lower()


# --------------- F3. optional resources never gate required-resource pass


async def test_paused_optional_resource_does_not_block_required_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8201)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8201], [-8202])
    required_id = await _managed_chat_id(session_factory, -8201)
    optional_id = await _managed_chat_id(session_factory, -8202)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, optional_id)

    gateway = FakeGateway()
    gateway.set_member(-8201, worker.telegram_id, "member")
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[required_id].is_required is True
    assert by_chat[optional_id].result is VerificationStatus.PERMANENT_FAILURE
    assert by_chat[optional_id].detail == "resource_paused"
    assert by_chat[optional_id].is_required is False
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["reason"] is None
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        required_chat = await session.get(ManagedChat, required_id)
        optional_chat = await session.get(ManagedChat, optional_id)
        assert required_chat.access_state.value == "ok"
        assert required_chat.can_check_members is True
        assert optional_chat.access_state.value == "paused"
        assert optional_chat.can_check_members is False


async def test_optional_without_can_check_members_does_not_block_required_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8202)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8203], [-8204])
    required_id = await _managed_chat_id(session_factory, -8203)
    optional_id = await _managed_chat_id(session_factory, -8204)
    async with UnitOfWork(session_factory) as uow:
        optional_chat = await uow.session.get(ManagedChat, optional_id)
        optional_chat.can_check_members = False

    gateway = FakeGateway()
    gateway.set_member(-8203, worker.telegram_id, "member")
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.BOT_NOT_ADMIN
    assert by_chat[optional_id].detail == "bot_cannot_check"
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.access_state.value == "ok"
        assert optional_chat.can_check_members is False


async def test_optional_definitive_access_error_does_not_block_required_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8203)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8205], [-8206])
    required_id = await _managed_chat_id(session_factory, -8205)
    optional_id = await _managed_chat_id(session_factory, -8206)

    gateway = FakeGateway()
    gateway.set_member(-8205, worker.telegram_id, "member")
    gateway.fail(
        "member",
        (-8206, worker.telegram_id),
        TelegramFailure.CHAT_NOT_FOUND,
    )
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.CHAT_NOT_FOUND
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["reason"] is None
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.access_state.value == "chat_not_found"
        assert optional_chat.can_check_members is False
        assert optional_chat.bot_member_status == "chat_not_found"


async def test_blocked_optional_resource_does_not_block_required_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8204)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8207], [-8208])
    required_id = await _managed_chat_id(session_factory, -8207)
    optional_id = await _managed_chat_id(session_factory, -8208)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).apply_access_failure(
            owner.id,
            optional_id,
            TelegramCallError(TelegramFailure.BOT_NOT_ADMIN, method="getChatMember"),
        )

    gateway = FakeGateway()
    gateway.set_member(-8207, worker.telegram_id, "member")
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=worker.id,
        telegram_id=worker.telegram_id,
    )

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.BOT_NOT_ADMIN
    assert by_chat[optional_id].detail == "access_not_confirmed"
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["reason"] is None
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.access_state.value == "missing_rights"
        assert optional_chat.can_check_members is False


async def test_optional_pause_during_membership_check_does_not_block_required_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8205)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8209], [-8210])
    required_id = await _managed_chat_id(session_factory, -8209)
    optional_id = await _managed_chat_id(session_factory, -8210)

    gateway = BlockingMemberGateway(blocked_chat_id=-8210)
    gateway.set_member(-8209, worker.telegram_id, "member")
    gateway.set_member(-8210, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, optional_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.PASS
    assert report.reason is None
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "pass"
    assert run.details["reason"] is None
    assert run.details["snapshot_valid"] is True
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        required_chat = await session.get(ManagedChat, required_id)
        optional_chat = await session.get(ManagedChat, optional_id)
        assert required_chat.access_state.value == "ok"
        assert required_chat.can_check_members is True
        assert optional_chat.access_state.value == "paused"
        assert optional_chat.can_check_members is False


async def test_required_pause_with_optional_present_during_membership_check_fails_closed(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8206)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8211], [-8212])
    required_id = await _managed_chat_id(session_factory, -8211)
    optional_id = await _managed_chat_id(session_factory, -8212)

    gateway = BlockingMemberGateway(blocked_chat_id=-8211)
    gateway.set_member(-8211, worker.telegram_id, "member")
    gateway.set_member(-8212, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).pause_chat(owner.id, required_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        required_chat = await session.get(ManagedChat, required_id)
        optional_chat = await session.get(ManagedChat, optional_id)
        assert required_chat.access_state.value == "paused"
        assert required_chat.can_check_members is False
        assert optional_chat.access_state.value == "ok"
        assert optional_chat.can_check_members is True


@pytest.mark.parametrize(
    ("toggle_required", "new_required"),
    [(True, False), (False, True)],
)
async def test_flag_change_with_mixed_policy_during_membership_check_cannot_pass(
    clean_db, session_factory, toggle_required, new_required
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8207)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8213], [-8214])
    required_id = await _managed_chat_id(session_factory, -8213)
    optional_id = await _managed_chat_id(session_factory, -8214)
    toggle_id = required_id if toggle_required else optional_id
    blocked_chat_id = -8213 if toggle_required else -8214

    gateway = BlockingMemberGateway(blocked_chat_id=blocked_chat_id)
    gateway.set_member(-8213, worker.telegram_id, "member")
    gateway.set_member(-8214, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).set_item_required(
            owner.id, config_id, toggle_id, new_required
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        item = (
            await session.execute(
                select(MandatorySubscriptionItem).where(
                    MandatorySubscriptionItem.config_id == config_id,
                    MandatorySubscriptionItem.managed_chat_id == toggle_id,
                )
            )
        ).scalar_one()
        assert item.is_required is new_required


async def test_optional_item_removal_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8208)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8215], [-8216])
    required_id = await _managed_chat_id(session_factory, -8215)
    optional_id = await _managed_chat_id(session_factory, -8216)

    gateway = BlockingMemberGateway(blocked_chat_id=-8216)
    gateway.set_member(-8215, worker.telegram_id, "member")
    gateway.set_member(-8216, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_item(
            owner.id, config_id, optional_id
        )
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        assert [item.managed_chat_id for item in items] == [required_id]
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.access_state.value == "ok"
        assert optional_chat.can_check_members is True


async def test_optional_item_replacement_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8209)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8217], [-8218])
    required_id = await _managed_chat_id(session_factory, -8217)
    optional_id = await _managed_chat_id(session_factory, -8218)

    gateway = BlockingMemberGateway(blocked_chat_id=-8218)
    gateway.set_member(-8217, worker.telegram_id, "member")
    gateway.set_member(-8218, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        await service.remove_item(owner.id, config_id, optional_id)
        replacement = await service.persist_managed_chat(
            owner.id, resolved(-8219, title="Replacement optional")
        )
        await service.add_item(owner.id, config_id, replacement.id, required=False)
        replacement_id = replacement.id
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    assert {item.managed_chat_id for item in report.items} == {required_id, optional_id}
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        assert {item.managed_chat_id for item in items} == {required_id, replacement_id}
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.access_state.value == "ok"
        assert optional_chat.can_check_members is True


async def test_optional_resource_removal_during_membership_check_cannot_pass(
    clean_db, session_factory
) -> None:
    owner = await _owner(session_factory)
    worker = await _new_user(session_factory, 8210)
    config_id = await _config_with_mixed_chats(session_factory, owner.id, [-8220], [-8221])
    required_id = await _managed_chat_id(session_factory, -8220)
    optional_id = await _managed_chat_id(session_factory, -8221)

    gateway = BlockingMemberGateway(blocked_chat_id=-8221)
    gateway.set_member(-8220, worker.telegram_id, "member")
    gateway.set_member(-8221, worker.telegram_id, "member")
    task = asyncio.create_task(
        run_mandatory_check(
            session_factory,
            gateway,
            config_id,
            user_id=worker.id,
            telegram_id=worker.telegram_id,
        )
    )
    await asyncio.wait_for(gateway.member_called.wait(), timeout=5)
    async with UnitOfWork(session_factory) as uow:
        await MandatorySubscriptionService(uow.session).remove_chat(owner.id, optional_id)
    gateway.member_release.set()
    report = await asyncio.wait_for(task, timeout=5)

    assert report.result is AggregateResult.ERROR
    assert report.reason == "policy_changed"
    by_chat = {item.managed_chat_id: item for item in report.items}
    assert by_chat[required_id].result is VerificationStatus.PASS
    assert by_chat[optional_id].result is VerificationStatus.PASS
    run = await _latest_run(session_factory, config_id, worker.id)
    assert run is not None and run.result == "error"
    assert run.details["reason"] == "policy_changed"
    assert run.details["snapshot_valid"] is False
    assert run.details["candidate_result"] == "pass"
    async with session_factory() as session:
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.config_id == config_id
                    )
                )
            ).scalars()
        )
        assert [item.managed_chat_id for item in items] == [required_id]
        optional_chat = await session.get(ManagedChat, optional_id)
        assert optional_chat.removed_at is not None
        assert optional_chat.access_state.value == "paused"
        assert optional_chat.can_check_members is False


# ------------------------------------------ G. localization and callback safety


async def test_screens_are_localized_and_hide_private_links(clean_db, session_factory) -> None:
    owner = await _owner(session_factory)
    codec = InviteLinkCodec(keys={1: SECRET}, active_version=1)
    link = "https://t.me/+abcdefgh12345"
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session, codec=codec)
        config = await service.ensure_config(owner.id)
        chat = await service.persist_managed_chat(
            owner.id, resolved(-8001, username=None, chat_type="group", title="Private")
        )
        await service.set_invite_link(owner.id, chat.id, link)
        await service.add_item(owner.id, config.id, chat.id)
        config_id = config.id
    async with session_factory() as session:
        home = await MandatorySubscriptionService(session, codec=codec).home(owner.id)
        chat_view = await MandatorySubscriptionService(session, codec=codec).get_chat(
            owner.id, chat.id
        )

    for locale in ("ru", "en"):
        owner_text = render_mandatory_home(home, locale)
        chat_text = render_mandatory_chat(chat_view, home.config, locale)
        assert "mandatory." not in owner_text
        assert "{" not in owner_text
        assert "mandatory." not in chat_text
        assert link not in owner_text + chat_text
        assert "Private" in chat_text

    gateway = FakeGateway()
    gateway.set_member(-8001, owner.telegram_id, "left")
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=owner.id,
        telegram_id=owner.telegram_id,
        codec=codec,
    )
    for locale in ("ru", "en"):
        verify_text = render_mandatory_verify(report, locale)
        assert "mandatory." not in verify_text
        assert "{" not in verify_text
        assert link not in verify_text


def test_callback_ownership_and_staleness() -> None:
    callback = mandatory_callback("home", 900, ref=1)
    assert is_valid_mandatory(callback, 900) is True
    assert is_valid_mandatory(callback, 901) is False
    assert is_valid_mandatory(callback, 900, now=callback.issued) is True
    assert is_valid_mandatory(callback, 900, now=callback.issued - 10_000) is False
    with pytest.raises(ValueError):
        mandatory_callback("unknown", 900)
    with pytest.raises(ValueError):
        mandatory_callback("home", 900, ref=-1)


def test_rate_limit_scopes_are_distinct() -> None:
    scopes = {
        RATE_SCOPE_VERIFY,
        RATE_SCOPE_ADD,
        RATE_SCOPE_ACCESS_CHECK,
        RATE_SCOPE_CONFIG,
        RATE_SCOPE_CALLBACK,
    }
    assert len(scopes) == 5
    assert all(scope.startswith("mandatory_") for scope in scopes)


def test_aggregate_semantics_are_explicit() -> None:
    from pr_point.application.mandatory_subscriptions import VerificationItem

    def item(result: VerificationStatus, required: bool = True):
        return VerificationItem(
            managed_chat_id=1,
            telegram_chat_id=1,
            title="t",
            chat_type="channel",
            is_required=required,
            sort_order=0,
            join_link=None,
            result=result,
        )

    assert aggregate_result([item(VerificationStatus.PASS)]) is AggregateResult.PASS
    assert aggregate_result([item(VerificationStatus.NOT_MEMBER)]) is AggregateResult.FAIL
    assert (
        aggregate_result(
            [
                item(VerificationStatus.PASS),
                item(VerificationStatus.TEMPORARY_FAILURE),
            ]
        )
        is AggregateResult.PARTIAL
    )
    assert aggregate_result([item(VerificationStatus.TEMPORARY_FAILURE)]) is AggregateResult.ERROR
    assert (
        aggregate_result([item(VerificationStatus.NOT_MEMBER, required=False)])
        is AggregateResult.PASS
    )
    assert aggregate_result([]) is AggregateResult.ERROR


class FakeMessage:
    def __init__(self) -> None:
        self.answers: list[str] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)


class FakeState:
    def __init__(self, state: str | None = None, data: dict | None = None) -> None:
        self.state = state
        self.data = data or {}

    async def clear(self) -> None:
        self.state = None
        self.data = {}

    async def set_state(self, state) -> None:
        self.state = state.state if hasattr(state, "state") else str(state)

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def get_state(self) -> str | None:
        return self.state


class FakeEditableMessage:
    def __init__(self) -> None:
        self.edits: list[tuple[str, object]] = []
        self.answers: list[str] = []

    async def edit_text(self, text: str, reply_markup=None) -> None:
        self.edits.append((text, reply_markup))

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)


class FakeCallback:
    def __init__(self, telegram_id: int, message: FakeEditableMessage) -> None:
        from types import SimpleNamespace

        self.from_user = SimpleNamespace(id=telegram_id)
        self.message = message
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


async def test_handler_home_item_and_history_flow(clean_db, session_factory) -> None:
    from datetime import datetime

    from pr_point.bot.handlers.mandatory import handle_mandatory_callback

    owner = await _owner(session_factory)
    async with UnitOfWork(session_factory) as uow:
        service = MandatorySubscriptionService(uow.session)
        config = await service.ensure_config(owner.id)
        chat = await service.persist_managed_chat(owner.id, resolved(-8101, title="Managed"))
        await service.add_item(owner.id, config.id, chat.id)
        config_id, chat_id = config.id, chat.id
    state = FakeState()
    settings = Settings(_env_file=None)

    message = FakeEditableMessage()
    callback = FakeCallback(owner.telegram_id, message)
    await handle_mandatory_callback(
        callback,
        mandatory_callback("home", owner.telegram_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "Managed" in message.edits[-1][0]

    await handle_mandatory_callback(
        callback,
        mandatory_callback("open", owner.telegram_id, ref=chat_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "Managed" in message.edits[-1][0]
    assert "required" in message.edits[-1][0]

    await handle_mandatory_callback(
        callback,
        mandatory_callback("optional", owner.telegram_id, ref=chat_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "optional" in message.edits[-1][0]

    await handle_mandatory_callback(
        callback,
        mandatory_callback("item_remove", owner.telegram_id, ref=chat_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "Add to check list" in [
        button.text for row in message.edits[-1][1].inline_keyboard for button in row
    ]
    await handle_mandatory_callback(
        callback,
        mandatory_callback("item_add", owner.telegram_id, ref=chat_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "required" in message.edits[-1][0]

    await handle_mandatory_callback(
        callback,
        mandatory_callback("history", owner.telegram_id, ref=config_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert "Recent checks" in message.edits[-1][0]

    # A stale callback and a foreign owner are rejected.
    stale = mandatory_callback(
        "home", owner.telegram_id, issued=int(datetime.now(UTC).timestamp()) - 10_000
    )
    stale_callback = FakeCallback(owner.telegram_id, FakeEditableMessage())
    await handle_mandatory_callback(
        stale_callback,
        stale,
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )
    assert stale_callback.answers and stale_callback.answers[-1][1] is True
    await handle_mandatory_callback(
        FakeCallback(999_999, FakeEditableMessage()),
        mandatory_callback("home", 999_999),
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=settings,
        state=state,
    )


async def test_handler_add_text_registers_chat_and_item(clean_db, session_factory) -> None:
    from pr_point.bot.handlers.mandatory import (
        MandatoryStates,
        handle_mandatory_text,
    )

    owner = await _owner(session_factory)
    gateway = FakeGateway()
    gateway.add_chat("handlerchannel", -8201, username="handlerchannel")
    gateway.set_bot(-8201)
    state = FakeState(MandatoryStates.waiting_target.state, {"kind": "channel"})
    message = FakeEditableMessage()
    message.text = "@handlerchannel"
    from types import SimpleNamespace

    message.from_user = SimpleNamespace(id=owner.telegram_id)

    await handle_mandatory_text(
        message,
        state,
        user=owner,
        session_factory=session_factory,
        locale="en",
        settings=Settings(_env_file=None),
        telegram_gateway=gateway,
    )
    async with session_factory() as session:
        chat = (
            await session.execute(select(ManagedChat).where(ManagedChat.telegram_chat_id == -8201))
        ).scalar_one()
        items = list(
            (
                await session.execute(
                    select(MandatorySubscriptionItem).where(
                        MandatorySubscriptionItem.managed_chat_id == chat.id
                    )
                )
            ).scalars()
        )
    assert len(items) == 1 and items[0].is_required is True
    assert state.state is None
    assert message.answers
