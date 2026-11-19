"""Shared handler helpers: profile loading and expired-callback handling."""

from __future__ import annotations

from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.users import ProfileView, UserService
from pr_point.bot.menu import build_main_menu
from pr_point.bot.screens import render_main_menu
from pr_point.core.i18n import translate


async def load_profile(
    session_factory: async_sessionmaker[AsyncSession], user_id: int
) -> ProfileView:
    async with session_factory() as session:
        return await UserService(session).get_profile(user_id)


async def reject_callback(callback: CallbackQuery, locale: str) -> None:
    """Tell the user the screen expired and refresh the persistent menu."""
    await callback.answer(translate("nav.expired", locale=locale), show_alert=True)
    if callback.message is not None:
        await callback.message.answer(
            render_main_menu(locale),
            reply_markup=build_main_menu(locale),
        )
