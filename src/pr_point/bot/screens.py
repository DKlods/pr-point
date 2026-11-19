"""Pure screen renderers shared by handlers and tests."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from pr_point.application.users import ProfileView
from pr_point.bot.callbacks import LocaleCallback, issued_now, nav_callback
from pr_point.core.i18n import translate
from pr_point.core.locales import SUPPORTED_LOCALES

_LEVEL_CODES = ("starter", "bronze", "silver", "gold", "platinum")


def level_name(code: str | None, locale: str) -> str:
    if code is None:
        return translate("common.not_available", locale=locale)
    key = f"level.{code}.name" if code in _LEVEL_CODES else None
    if key is None:
        return code
    text = translate(key, locale=locale)
    return code if text == key else text


def telegram_display(profile: ProfileView) -> str:
    if profile.username:
        return f"@{profile.username}"
    name = " ".join(part for part in (profile.first_name, profile.last_name) if part)
    return name or str(profile.telegram_id)


def render_main_menu(locale: str, name: str | None = None) -> str:
    return translate(
        "menu.title", locale=locale, name=name or translate("common.friend", locale=locale)
    )


def render_account(profile: ProfileView, locale: str) -> str:
    language = translate(f"common.language.{profile.locale}", locale=locale)
    premium = translate(
        "common.yes" if profile.is_premium else "common.no",
        locale=locale,
    )
    lines = [
        translate("account.title", locale=locale),
        translate("account.id", locale=locale, user_id=profile.user_id),
        translate("account.telegram", locale=locale, telegram=telegram_display(profile)),
        translate("account.language", locale=locale, language=language),
        translate("account.premium", locale=locale, premium=premium),
        translate("account.points", locale=locale, points=profile.balance),
        translate(
            "account.level",
            locale=locale,
            level=level_name(profile.level_code, locale),
            completed=profile.completed_tasks_count,
        ),
    ]
    if profile.next_level_code is not None and profile.next_level_threshold is not None:
        lines.append(
            translate(
                "account.next_level",
                locale=locale,
                level=level_name(profile.next_level_code, locale),
                threshold=profile.next_level_threshold,
            )
        )
    return "\n".join(lines)


def account_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    language = nav_callback("language", telegram_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("account.button.language", locale=locale),
                    callback_data=language.pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=nav_callback("menu", telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=nav_callback("menu", telegram_id).pack(),
                ),
            ],
        ]
    )


def render_language(locale: str) -> str:
    return "\n".join(
        [
            translate("language.title", locale=locale),
            translate(
                "language.current",
                locale=locale,
                language=translate(f"common.language.{locale}", locale=locale),
            ),
            translate("language.hint", locale=locale),
        ]
    )


def language_keyboard(current_locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()

    def label(code: str) -> str:
        prefix = "✅ " if code == current_locale else ""
        return prefix + translate(f"common.language.{code}", locale=current_locale)

    rows = [
        [
            InlineKeyboardButton(
                text=label(code),
                callback_data=LocaleCallback(
                    locale=code,
                    owner=telegram_id,
                    issued=issued,
                ).pack(),
            )
        ]
        for code in SUPPORTED_LOCALES
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=current_locale),
                callback_data=nav_callback("account", telegram_id).pack(),
            ),
            InlineKeyboardButton(
                text=translate("common.cancel", locale=current_locale),
                callback_data=nav_callback("menu", telegram_id).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
