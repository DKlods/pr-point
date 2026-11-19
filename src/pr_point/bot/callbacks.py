"""Opaque inline-callback payloads with ownership and staleness checks."""

from __future__ import annotations

import time

from aiogram.filters.callback_data import CallbackData

from pr_point.core.locales import SUPPORTED_LOCALES

STALE_CALLBACK_SECONDS = 900
_FUTURE_SKEW_SECONDS = 60

SCREENS: frozenset[str] = frozenset({"account", "language", "menu"})


class NavCallback(CallbackData, prefix="nav"):
    screen: str
    owner: int
    issued: int


class LocaleCallback(CallbackData, prefix="loc"):
    locale: str
    owner: int
    issued: int


def issued_now() -> int:
    return int(time.time())


def nav_callback(screen: str, telegram_id: int, *, issued: int | None = None) -> NavCallback:
    if screen not in SCREENS:
        raise ValueError(f"unknown screen: {screen}")
    return NavCallback(
        screen=screen,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def locale_callback(locale: str, telegram_id: int, *, issued: int | None = None) -> LocaleCallback:
    if locale not in SUPPORTED_LOCALES:
        raise ValueError(f"unsupported locale: {locale}")
    return LocaleCallback(
        locale=locale,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def _fresh(issued: int, now: int) -> bool:
    age = now - issued
    return -_FUTURE_SKEW_SECONDS <= age <= STALE_CALLBACK_SECONDS


def is_valid_nav(callback: NavCallback, actor_telegram_id: int, now: int | None = None) -> bool:
    current = issued_now() if now is None else now
    return (
        callback.screen in SCREENS
        and callback.owner == actor_telegram_id
        and _fresh(callback.issued, current)
    )


def is_valid_locale(
    callback: LocaleCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    current = issued_now() if now is None else now
    return (
        callback.locale in SUPPORTED_LOCALES
        and callback.owner == actor_telegram_id
        and _fresh(callback.issued, current)
    )
