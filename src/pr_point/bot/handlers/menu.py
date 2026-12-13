"""Persistent-menu text routing and the account/language inline screens."""

from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.history import TransactionHistoryService
from pr_point.application.levels import get_levels_view
from pr_point.application.users import UserService
from pr_point.bot.callbacks import (
    HistoryCallback,
    LocaleCallback,
    NavCallback,
    is_valid_history,
    is_valid_locale,
    is_valid_nav,
)
from pr_point.bot.handlers.common import load_profile, reject_callback
from pr_point.bot.menu import (
    ACCOUNT_ACTION,
    ADVERTISE_ACTION,
    CHEQUES_ACTION,
    EARN_ACTION,
    IMPLEMENTED_ACTIONS,
    MANDATORY_ACTION,
    action_for_label,
    build_main_menu,
    menu_label,
)
from pr_point.bot.screens import (
    account_keyboard,
    history_keyboard,
    language_keyboard,
    levels_keyboard,
    referral_keyboard,
    render_account,
    render_history,
    render_language,
    render_levels,
    render_main_menu,
    render_referral,
)
from pr_point.core.i18n import translate
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.unit_of_work import UnitOfWork


async def _send_account(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    bot_username: str | None = None,
) -> None:
    profile = await load_profile(session_factory, user.id)
    await message.answer(
        render_account(profile, locale, bot_username=bot_username),
        reply_markup=account_keyboard(message.from_user.id, locale),
    )


async def handle_menu_text(
    message: Message,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    bot_username: str | None = None,
    settings=None,
) -> None:
    action = action_for_label(message.text)
    if action is None:
        await message.answer(
            translate("menu.unknown", locale=locale),
            reply_markup=build_main_menu(locale),
        )
        return

    if action not in IMPLEMENTED_ACTIONS:
        await message.answer(
            translate("menu.unavailable", locale=locale, action=menu_label(action, locale)),
            reply_markup=build_main_menu(locale),
        )
        return

    if user is None or session_factory is None:
        await message.answer(translate("start.registration_required", locale=locale))
        return

    if state is not None:
        await state.clear()

    if action == ACCOUNT_ACTION:
        await _send_account(message, user, session_factory, locale, bot_username)
    elif action == EARN_ACTION:
        from pr_point.bot.handlers.earn import send_earn_home

        await send_earn_home(message, user, session_factory, locale)
    elif action == ADVERTISE_ACTION:
        from pr_point.bot.handlers.advertise import send_advertise_home

        await send_advertise_home(message, user, session_factory, locale, state)
    elif action == CHEQUES_ACTION:
        from pr_point.bot.handlers.cheques import send_cheques_home

        await send_cheques_home(message, user, locale, state)
    elif action == MANDATORY_ACTION:
        from pr_point.bot.handlers.mandatory import send_mandatory_home

        await send_mandatory_home(
            message, user, session_factory, locale, settings=settings, state=state
        )


async def handle_nav(
    callback: CallbackQuery,
    callback_data: NavCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    bot_username: str | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_nav(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return

    if state is not None:
        await state.clear()

    if callback_data.screen == "account":
        profile = await load_profile(session_factory, user.id)
        await callback.message.edit_text(
            render_account(profile, locale, bot_username=bot_username),
            reply_markup=account_keyboard(callback.from_user.id, locale),
        )
    elif callback_data.screen == "history":
        async with session_factory() as session:
            page = await TransactionHistoryService(session).list_user_transactions(user.id)
        await callback.message.edit_text(
            render_history(page, locale),
            reply_markup=history_keyboard(page, callback.from_user.id, locale),
        )
    elif callback_data.screen == "referral":
        profile = await load_profile(session_factory, user.id)
        await callback.message.edit_text(
            render_referral(profile, locale, bot_username=bot_username),
            reply_markup=referral_keyboard(callback.from_user.id, locale),
        )
    elif callback_data.screen == "levels":
        async with session_factory() as session:
            stored = await session.get(User, user.id)
            if stored is None:
                await reject_callback(callback, locale)
                return
            view = await get_levels_view(session, stored)
        await callback.message.edit_text(
            render_levels(view, locale),
            reply_markup=levels_keyboard(callback.from_user.id, locale),
        )
    elif callback_data.screen == "language":
        await callback.message.edit_text(
            render_language(locale),
            reply_markup=language_keyboard(locale, callback.from_user.id),
        )
    elif callback_data.screen == "topup":
        from pr_point.bot.handlers.payments import edit_topup_home

        await edit_topup_home(callback, user, session_factory, locale)
    elif callback_data.screen == "earn":
        from pr_point.bot.handlers.earn import edit_earn_home

        await edit_earn_home(callback, user, session_factory, locale)
    elif callback_data.screen == "advertise":
        from pr_point.bot.handlers.advertise import edit_advertise_home

        await edit_advertise_home(callback, locale, state)
    elif callback_data.screen == "my_campaigns":
        from pr_point.bot.handlers.advertise import edit_campaign_list_screen

        await edit_campaign_list_screen(callback, user, session_factory, locale, state)
    elif callback_data.screen == "country":
        from pr_point.bot.handlers.earn import show_country_screen

        await show_country_screen(callback, user, session_factory, locale)
    else:
        await callback.message.edit_text(
            render_main_menu(locale),
            reply_markup=build_main_menu(locale),
        )
    await callback.answer()


async def handle_history(
    callback: CallbackQuery,
    callback_data: HistoryCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_history(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return

    async with session_factory() as session:
        page = await TransactionHistoryService(session).list_user_transactions(
            user.id, page=callback_data.page
        )
    await callback.message.edit_text(
        render_history(page, locale),
        reply_markup=history_keyboard(page, callback.from_user.id, locale),
    )
    await callback.answer()


async def handle_locale(
    callback: CallbackQuery,
    callback_data: LocaleCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_locale(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).set_locale(user.id, callback_data.locale)

    await callback.message.edit_text(
        render_language(user.locale),
        reply_markup=language_keyboard(user.locale, callback.from_user.id),
    )
    await callback.answer(translate("language.saved", locale=user.locale))
