"""Owner management and participant verification for mandatory subscription.

Handlers are thin: ownership, ordering, access state, and verification semantics
live in :mod:`pr_point.application.mandatory_subscriptions`. Every callback is
re-validated for structure, freshness, Telegram ownership, and internal resource
ownership; callback payloads are never trusted as authorization.
"""

from __future__ import annotations

import logging

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.mandatory_subscriptions import (
    RATE_SCOPE_ACCESS_CHECK,
    RATE_SCOPE_ADD,
    RATE_SCOPE_CALLBACK,
    RATE_SCOPE_CONFIG,
    RATE_SCOPE_VERIFY,
    ManagedChatKind,
    MandatorySubscriptionError,
    MandatorySubscriptionService,
    global_gate_report,
    refresh_managed_chat_access,
    register_managed_chat,
    run_mandatory_check,
)
from pr_point.bot.callbacks import MandatoryCallback, is_valid_mandatory
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.screens import (
    mandatory_chat_keyboard,
    mandatory_confirm_keyboard,
    mandatory_home_keyboard,
    mandatory_verify_keyboard,
    render_mandatory_add_prompt,
    render_mandatory_chat,
    render_mandatory_confirm_remove,
    render_mandatory_history,
    render_mandatory_home,
    render_mandatory_invite_prompt,
    render_mandatory_verify,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.core.invite_links import InviteLinkCodec, InviteLinkError
from pr_point.core.locales import SUPPORTED_LOCALES
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import (
    DisabledRateLimiter,
    RateLimitResult,
)
from pr_point.infrastructure.telegram import (
    AiogramTelegramGateway,
    TelegramGateway,
)

logger = logging.getLogger(__name__)


class MandatoryStates(StatesGroup):
    waiting_target = State()
    waiting_invite_link = State()


def _settings(settings: Settings | None) -> Settings:
    return settings or Settings(_env_file=None)


def _limiter(rate_limiter):
    return rate_limiter if rate_limiter is not None else DisabledRateLimiter()


def _gateway(gateway: TelegramGateway | None, bot) -> TelegramGateway | None:
    if gateway is not None:
        return gateway
    if bot is not None:
        return AiogramTelegramGateway(bot)
    return None


def _codec(settings: Settings) -> InviteLinkCodec | None:
    """Derive invite-link keys from the retained cheque key material.

    No new deployment secret is introduced. Key versions and rotation follow
    the cheque keyring. A deployment without key material keeps private invite
    links disabled instead of storing plaintext.
    """
    material = settings.cheque_key_material()
    if not material:
        return None
    try:
        return InviteLinkCodec(keys=material, active_version=settings.cheque_active_key_version)
    except InviteLinkError:
        logger.warning("mandatory.invite_codec_unavailable")
        return None


def _error_text(exc: MandatorySubscriptionError, locale: str) -> str:
    key = f"mandatory.error.{exc.code}"
    text = translate(key, locale=locale)
    if text == key:
        return translate("mandatory.error.unavailable", locale=locale)
    return text


def _rate_text(result: RateLimitResult, locale: str, window: int) -> str:
    if result.unavailable:
        return translate("rate.unavailable", locale=locale)
    return translate("rate.limited", locale=locale, seconds=result.retry_after or window)


async def _guard_callback(
    callback: CallbackQuery,
    rate_limiter,
    *,
    scope: str,
    subject: int,
    limit: int,
    window: int,
    locale: str,
) -> bool:
    result = await _limiter(rate_limiter).check(
        scope=scope, subject=subject, limit=limit, window_seconds=window
    )
    if result.allowed:
        return True
    await callback.answer(_rate_text(result, locale, window), show_alert=True)
    return False


async def _guard_message(
    message: Message,
    rate_limiter,
    *,
    scope: str,
    subject: int,
    limit: int,
    window: int,
    locale: str,
) -> bool:
    result = await _limiter(rate_limiter).check(
        scope=scope, subject=subject, limit=limit, window_seconds=window
    )
    if result.allowed:
        return True
    await message.answer(_rate_text(result, locale, window))
    return False


async def _load_home(
    session_factory: async_sessionmaker[AsyncSession],
    user_id: int,
    codec: InviteLinkCodec | None,
):
    async with session_factory() as session:
        return await MandatorySubscriptionService(session, codec=codec).home(user_id)


async def _trusted_config_id(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    codec: InviteLinkCodec | None,
) -> int | None:
    if settings.mandatory_global_config_id is None:
        return None
    async with session_factory() as session:
        policy = await MandatorySubscriptionService(session, codec=codec).trusted_global_policy(
            settings.mandatory_global_config_id
        )
    return policy.config_id if policy is not None else None


async def _render_home(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    locale: str,
    codec: InviteLinkCodec | None,
) -> None:
    home = await _load_home(session_factory, user.id, codec)
    gate_id = await _trusted_config_id(session_factory, settings, codec)
    await callback.message.edit_text(
        render_mandatory_home(home, locale, gate_available=gate_id is not None),
        reply_markup=mandatory_home_keyboard(
            home, user.telegram_id, locale, gate_available=gate_id is not None
        ),
    )


async def send_mandatory_home(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    settings: Settings | None = None,
    state: FSMContext | None = None,
) -> None:
    if state is not None:
        await state.clear()
    config = _settings(settings)
    codec = _codec(config)
    home = await _load_home(session_factory, user.id, codec)
    gate_id = await _trusted_config_id(session_factory, config, codec)
    await message.answer(
        render_mandatory_home(home, locale, gate_available=gate_id is not None),
        reply_markup=mandatory_home_keyboard(
            home, user.telegram_id, locale, gate_available=gate_id is not None
        ),
    )


async def _edit_chat(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    managed_chat_id: int,
    codec: InviteLinkCodec | None,
) -> None:
    async with session_factory() as session:
        service = MandatorySubscriptionService(session, codec=codec)
        chat = await service.get_chat(user.id, managed_chat_id)
        home = await service.home(user.id)
    await callback.message.edit_text(
        render_mandatory_chat(chat, home.config, locale),
        reply_markup=mandatory_chat_keyboard(chat, home.config, user.telegram_id, locale),
    )


async def _verify(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    gateway: TelegramGateway,
    codec: InviteLinkCodec | None,
    config_id: int,
    *,
    gate: bool,
) -> None:
    report = await run_mandatory_check(
        session_factory,
        gateway,
        config_id,
        user_id=user.id,
        telegram_id=user.telegram_id,
        codec=codec,
    )
    await callback.message.edit_text(
        render_mandatory_verify(report, locale, gate=gate),
        reply_markup=mandatory_verify_keyboard(report, user.telegram_id, locale, gate=gate),
    )


async def handle_mandatory_callback(
    callback: CallbackQuery,
    callback_data: MandatoryCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    settings: Settings | None = None,
    rate_limiter=None,
    telegram_gateway: TelegramGateway | None = None,
    bot=None,
    state: FSMContext | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_mandatory(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return

    config = _settings(settings)
    codec = _codec(config)
    gateway = _gateway(telegram_gateway, bot)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope=RATE_SCOPE_CALLBACK,
        subject=callback.from_user.id,
        limit=config.rate_limit_mandatory_callback_per_minute,
        window=60,
        locale=locale,
    ):
        return

    action = callback_data.action
    ref = callback_data.ref
    try:
        if action in {"home", "back"}:
            if state is not None:
                await state.clear()
            await _render_home(callback, user, session_factory, config, locale, codec)
        elif action in {"add_channel", "add_group"}:
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_ADD,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_add_per_minute,
                window=60,
                locale=locale,
            ):
                return
            kind = ManagedChatKind.CHANNEL if action == "add_channel" else ManagedChatKind.GROUP
            if state is not None:
                await state.set_state(MandatoryStates.waiting_target)
                await state.update_data(kind=kind.value)
            await callback.message.edit_text(render_mandatory_add_prompt(kind.value, locale))
        elif action == "open":
            await _edit_chat(callback, user, session_factory, locale, ref, codec)
        elif action == "check":
            if gateway is None:
                raise MandatorySubscriptionError("unavailable")
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_ACCESS_CHECK,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_check_per_minute,
                window=60,
                locale=locale,
            ):
                return
            try:
                await refresh_managed_chat_access(
                    session_factory, gateway, user.id, ref, codec=codec
                )
            except MandatorySubscriptionError as exc:
                await callback.answer(_error_text(exc, locale), show_alert=True)
                await _edit_chat(callback, user, session_factory, locale, ref, codec)
                return
            await _edit_chat(callback, user, session_factory, locale, ref, codec)
            await callback.answer(translate("mandatory.check.done", locale=locale))
        elif action in {"pause", "resume"}:
            async with UnitOfWork(session_factory) as uow:
                service = MandatorySubscriptionService(uow.session, codec=codec)
                if action == "pause":
                    await service.pause_chat(user.id, ref)
                else:
                    await service.resume_chat(user.id, ref)
            await _edit_chat(callback, user, session_factory, locale, ref, codec)
            await callback.answer()
        elif action == "remove":
            async with session_factory() as session:
                chat = await MandatorySubscriptionService(session, codec=codec).get_chat(
                    user.id, ref
                )
            await callback.message.edit_text(
                render_mandatory_confirm_remove(chat, locale),
                reply_markup=mandatory_confirm_keyboard(ref, user.telegram_id, locale),
            )
        elif action == "remove_confirm":
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_CONFIG,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_config_per_minute,
                window=60,
                locale=locale,
            ):
                return
            async with UnitOfWork(session_factory) as uow:
                await MandatorySubscriptionService(uow.session, codec=codec).remove_chat(
                    user.id, ref
                )
            await _render_home(callback, user, session_factory, config, locale, codec)
            await callback.answer(translate("mandatory.removed", locale=locale))
        elif action in {"invite", "invite_clear"}:
            if action == "invite_clear":
                async with UnitOfWork(session_factory) as uow:
                    await MandatorySubscriptionService(uow.session, codec=codec).clear_invite_link(
                        user.id, ref
                    )
                await _edit_chat(callback, user, session_factory, locale, ref, codec)
                await callback.answer()
                return
            if state is not None:
                await state.set_state(MandatoryStates.waiting_invite_link)
                await state.update_data(managed_chat_id=ref)
            await callback.message.edit_text(render_mandatory_invite_prompt(locale))
        elif action in {"required", "optional"}:
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_CONFIG,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_config_per_minute,
                window=60,
                locale=locale,
            ):
                return
            async with UnitOfWork(session_factory) as uow:
                service = MandatorySubscriptionService(uow.session, codec=codec)
                home = await service.home(user.id)
                if home.config is None:
                    raise MandatorySubscriptionError("config_not_found")
                await service.set_item_required(user.id, home.config.id, ref, action == "required")
            await _edit_chat(callback, user, session_factory, locale, ref, codec)
            await callback.answer()
        elif action in {"up", "down", "item_remove", "item_add"}:
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_CONFIG,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_config_per_minute,
                window=60,
                locale=locale,
            ):
                return
            async with UnitOfWork(session_factory) as uow:
                service = MandatorySubscriptionService(uow.session, codec=codec)
                home = await service.home(user.id)
                if home.config is None:
                    raise MandatorySubscriptionError("config_not_found")
                if action == "item_remove":
                    await service.remove_item(user.id, home.config.id, ref)
                elif action == "item_add":
                    await service.add_item(user.id, home.config.id, ref, required=True)
                else:
                    await service.move_item(user.id, home.config.id, ref, action)
            await _edit_chat(callback, user, session_factory, locale, ref, codec)
            await callback.answer()
        elif action in {"config_pause", "config_resume"}:
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_CONFIG,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_config_per_minute,
                window=60,
                locale=locale,
            ):
                return
            async with UnitOfWork(session_factory) as uow:
                service = MandatorySubscriptionService(uow.session, codec=codec)
                if action == "config_pause":
                    await service.set_config_active(user.id, ref, False)
                else:
                    await service.resume_config(user.id, ref)
            await _render_home(callback, user, session_factory, config, locale, codec)
            await callback.answer()
        elif action == "history":
            async with session_factory() as session:
                service = MandatorySubscriptionService(session, codec=codec)
                owned = await service.list_configs(user.id)
                if not any(row.id == ref for row in owned):
                    raise MandatorySubscriptionError("config_not_found")
                runs = await service.recent_runs(ref)
            await callback.message.edit_text(
                render_mandatory_history(runs, locale),
                reply_markup=mandatory_home_keyboard(
                    await _load_home(session_factory, user.id, codec),
                    user.telegram_id,
                    locale,
                ),
            )
            await callback.answer()
        elif action == "verify":
            if gateway is None:
                raise MandatorySubscriptionError("unavailable")
            if not await _guard_callback(
                callback,
                rate_limiter,
                scope=RATE_SCOPE_VERIFY,
                subject=callback.from_user.id,
                limit=config.rate_limit_mandatory_verify_per_minute,
                window=60,
                locale=locale,
            ):
                return
            home = await _load_home(session_factory, user.id, codec)
            own = home.config.id if home.config is not None else None
            gate_id = await _trusted_config_id(session_factory, config, codec)
            if ref and ref not in {own, gate_id}:
                await reject_callback(callback, locale)
                return
            config_id = ref or own or gate_id
            if config_id is None:
                raise MandatorySubscriptionError("config_not_found")
            gate = gate_id is not None and config_id == gate_id
            await _verify(
                callback,
                user,
                session_factory,
                locale,
                gateway,
                codec,
                config_id,
                gate=gate,
            )
            await callback.answer()
        else:
            await reject_callback(callback, locale)
    except MandatorySubscriptionError as exc:
        await callback.answer(_error_text(exc, locale), show_alert=True)


async def handle_mandatory_text(
    message: Message,
    state: FSMContext,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    settings: Settings | None = None,
    rate_limiter=None,
    telegram_gateway: TelegramGateway | None = None,
    bot=None,
) -> None:
    if user is None or session_factory is None or message.from_user is None:
        return
    config = _settings(settings)
    data = await state.get_data()
    codec = _codec(config)
    current = await state.get_state()
    if current is not None and any(
        (message.text or "").strip() == translate("common.cancel", locale=candidate)
        for candidate in SUPPORTED_LOCALES
    ):
        await send_mandatory_home(
            message,
            user,
            session_factory,
            locale,
            settings=config,
            state=state,
        )
        return
    if current == MandatoryStates.waiting_target.state:
        if not await _guard_message(
            message,
            rate_limiter,
            scope=RATE_SCOPE_ADD,
            subject=message.from_user.id,
            limit=config.rate_limit_mandatory_add_per_minute,
            window=60,
            locale=locale,
        ):
            return
        gateway = _gateway(telegram_gateway, bot)
        if gateway is None:
            await message.answer(translate("mandatory.error.unavailable", locale=locale))
            return
        kind = ManagedChatKind(data.get("kind", ManagedChatKind.CHANNEL.value))
        try:
            chat = await register_managed_chat(
                session_factory, gateway, user.id, message.text, kind, codec=codec
            )
            async with UnitOfWork(session_factory) as uow:
                service = MandatorySubscriptionService(uow.session, codec=codec)
                home = await service.ensure_config(user.id)
                await service.add_item(user.id, home.id, chat.id, required=True)
            await state.clear()
        except MandatorySubscriptionError as exc:
            await message.answer(_error_text(exc, locale))
            return
        async with session_factory() as session:
            home = await MandatorySubscriptionService(session, codec=codec).home(user.id)
        await message.answer(
            render_mandatory_chat(chat, home.config, locale),
            reply_markup=mandatory_chat_keyboard(chat, home.config, message.from_user.id, locale),
        )
        return
    if current == MandatoryStates.waiting_invite_link.state:
        if not await _guard_message(
            message,
            rate_limiter,
            scope=RATE_SCOPE_CONFIG,
            subject=message.from_user.id,
            limit=config.rate_limit_mandatory_config_per_minute,
            window=60,
            locale=locale,
        ):
            return
        managed_chat_id = int(data.get("managed_chat_id") or 0)
        if managed_chat_id <= 0:
            await state.clear()
            await message.answer(translate("mandatory.error.unavailable", locale=locale))
            return
        try:
            async with UnitOfWork(session_factory) as uow:
                chat = await MandatorySubscriptionService(uow.session, codec=codec).set_invite_link(
                    user.id, managed_chat_id, message.text
                )
        except MandatorySubscriptionError as exc:
            await message.answer(_error_text(exc, locale))
            return
        await state.clear()
        async with session_factory() as session:
            service = MandatorySubscriptionService(session, codec=codec)
            home = await service.home(user.id)
        await message.answer(
            render_mandatory_chat(chat, home.config, locale),
            reply_markup=mandatory_chat_keyboard(chat, home.config, message.from_user.id, locale),
        )


async def send_global_gate(
    message: Message,
    user: User,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    locale: str,
    gateway: TelegramGateway | None,
) -> bool:
    """Render the trusted global gate. Returns ``False`` when none is active.

    Any resolution/verification failure returns ``True`` without a menu: a
    failed gate never grants access.
    """
    if settings.mandatory_global_config_id is None:
        return False
    codec = _codec(settings)
    config_id = settings.mandatory_global_config_id
    try:
        async with session_factory() as session:
            policy = await MandatorySubscriptionService(session, codec=codec).trusted_global_policy(
                config_id
            )
    except Exception:
        logger.exception("mandatory.global_policy_lookup_failed")
        await message.answer(translate("mandatory.gate.unavailable", locale=locale))
        return True
    if policy is None:
        return False
    if gateway is None:
        await message.answer(translate("mandatory.gate.unavailable", locale=locale))
        return True
    try:
        report = await global_gate_report(
            session_factory,
            gateway,
            config_id,
            user_id=user.id,
            telegram_id=user.telegram_id,
            codec=codec,
        )
    except Exception:
        logger.exception("mandatory.global_gate_failed config_id=%s", config_id)
        await message.answer(translate("mandatory.gate.unavailable", locale=locale))
        return True
    if report is None:
        # The policy was trusted when the gate started but is no longer a
        # trusted, active gate. Deny instead of silently granting access.
        logger.warning("mandatory.global_gate_unresolved config_id=%s", config_id)
        await message.answer(translate("mandatory.gate.unavailable", locale=locale))
        return True
    if report.passed:
        return False
    await message.answer(
        render_mandatory_verify(report, locale, gate=True),
        reply_markup=mandatory_verify_keyboard(report, user.telegram_id, locale, gate=True),
    )
    return True
