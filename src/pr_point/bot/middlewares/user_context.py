"""Resolve the persisted user before handlers and expose it in update data."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from aiogram.types import User as TelegramUser
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.users import UserService
from pr_point.core.locales import normalize_locale

logger = logging.getLogger(__name__)


def _telegram_user(event: TelegramObject) -> TelegramUser | None:
    if isinstance(event, (Message, CallbackQuery)):
        return event.from_user
    return None


class UserContextMiddleware(BaseMiddleware):
    """Load ``users`` by Telegram ID; never creates a row.

    Registration happens only in the ``/start`` handler, so a deep-link payload
    can be applied exactly once and a random message cannot create an account.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        telegram_user = _telegram_user(event)
        data["session_factory"] = self._session_factory
        data["user"] = None
        data["locale"] = normalize_locale(telegram_user.language_code if telegram_user else None)
        if telegram_user is not None:
            try:
                async with self._session_factory() as session:
                    user = await UserService(session).get_by_telegram_id(telegram_user.id)
            except SQLAlchemyError:
                logger.exception("user_context.lookup_failed telegram_id=%s", telegram_user.id)
            else:
                if user is not None:
                    data["user"] = user
                    data["locale"] = user.locale
        return await handler(event, data)
