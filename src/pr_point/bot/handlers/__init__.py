"""Register all user-facing routers."""

from aiogram import Dispatcher, Router
from aiogram.filters import CommandStart

from pr_point.bot.callbacks import LocaleCallback, NavCallback


def setup_routers(dispatcher: Dispatcher) -> None:
    """Create fresh routers per dispatcher so tests can build several safely."""
    from pr_point.bot.handlers import menu, start

    start_router = Router(name="start")
    start_router.message.register(start.handle_start, CommandStart())

    menu_router = Router(name="menu")
    menu_router.message.register(menu.handle_menu_text)
    menu_router.callback_query.register(menu.handle_nav, NavCallback.filter())
    menu_router.callback_query.register(menu.handle_locale, LocaleCallback.filter())

    # /start must run before the catch-all menu text router.
    dispatcher.include_router(start_router)
    dispatcher.include_router(menu_router)
