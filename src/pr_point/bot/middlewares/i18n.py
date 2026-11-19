"""i18n middleware that prefers the locale resolved by ``UserContextMiddleware``."""

from __future__ import annotations

from typing import Any

from aiogram.types import TelegramObject
from aiogram.utils.i18n.middleware import I18nMiddleware

from pr_point.core.i18n import i18n
from pr_point.core.locales import normalize_locale


class UserLocaleI18nMiddleware(I18nMiddleware):
    def __init__(self) -> None:
        super().__init__(i18n=i18n)

    async def get_locale(self, event: TelegramObject, data: dict[str, Any]) -> str | None:
        locale = data.get("locale")
        if isinstance(locale, str):
            return locale
        user = data.get("event_from_user")
        return normalize_locale(getattr(user, "language_code", None))
