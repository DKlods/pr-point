"""Locale resolution without a database dependency.

Phase 1 resolves a locale from Telegram's ``language_code`` (or an explicit
value). Phase 3 replaces the resolver with one backed by ``users.locale`` and a
Redis cache, without changing the middleware contract.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from aiogram.types import TelegramObject

LOCALES_DIR = Path(__file__).resolve().parents[1] / "locales"
DEFAULT_LOCALE = "ru"
SUPPORTED_LOCALES: tuple[str, ...] = ("ru", "en")


def normalize_locale(language_code: str | None, default: str = DEFAULT_LOCALE) -> str:
    """Map a Telegram language code to a supported locale, else fallback."""
    if language_code:
        primary = language_code.replace("_", "-").split("-", 1)[0].strip().lower()
        if primary in SUPPORTED_LOCALES:
            return primary
    return default if default in SUPPORTED_LOCALES else DEFAULT_LOCALE


class LocaleResolver(Protocol):
    """Resolve the locale for one update.

    Returning ``None`` means "use the middleware default".
    """

    async def resolve(self, event: TelegramObject, data: dict[str, object]) -> str | None: ...


class TelegramLocaleResolver:
    """Use ``event_from_user.language_code``; fall back to the configured locale."""

    def __init__(self, default_locale: str = DEFAULT_LOCALE) -> None:
        self.default_locale = (
            default_locale if default_locale in SUPPORTED_LOCALES else DEFAULT_LOCALE
        )

    async def resolve(self, event: TelegramObject, data: dict[str, object]) -> str | None:
        user = data.get("event_from_user")
        language_code = getattr(user, "language_code", None)
        return normalize_locale(language_code, self.default_locale)


class StaticLocaleResolver:
    """Deterministic resolver for tests and future explicit-locale flows."""

    def __init__(self, locale: str) -> None:
        if locale not in SUPPORTED_LOCALES:
            raise ValueError(f"unsupported locale: {locale}")
        self.locale = locale

    async def resolve(self, event: TelegramObject, data: dict[str, object]) -> str | None:
        return self.locale
