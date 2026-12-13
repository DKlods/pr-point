"""Approved persistent menu: stable action IDs mapped to localized labels."""

from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from pr_point.core.i18n import translate
from pr_point.core.locales import SUPPORTED_LOCALES

# Stable, language-neutral action IDs. Message IDs are the single source of copy.
MENU_ACTIONS: tuple[str, ...] = (
    "menu.earn",
    "menu.advertise",
    "menu.cheques",
    "menu.account",
    "menu.mandatory_subscriptions",
    "menu.statistics",
    "menu.useful_links",
    "menu.instructions",
)

ACCOUNT_ACTION = "menu.account"
EARN_ACTION = "menu.earn"
ADVERTISE_ACTION = "menu.advertise"
CHEQUES_ACTION = "menu.cheques"
MANDATORY_ACTION = "menu.mandatory_subscriptions"
IMPLEMENTED_ACTIONS: frozenset[str] = frozenset(
    {
        ACCOUNT_ACTION,
        EARN_ACTION,
        ADVERTISE_ACTION,
        CHEQUES_ACTION,
        MANDATORY_ACTION,
    }
)


def menu_label(action: str, locale: str) -> str:
    return translate(action, locale=locale)


def action_for_label(text: str | None) -> str | None:
    """Resolve a localized ReplyKeyboard label to its stable action ID."""
    if not text:
        return None
    for action in MENU_ACTIONS:
        for locale in SUPPORTED_LOCALES:
            if text == menu_label(action, locale):
                return action
    return None


def build_main_menu(locale: str) -> ReplyKeyboardMarkup:
    labels = [menu_label(action, locale) for action in MENU_ACTIONS]
    rows = [labels[index : index + 2] for index in range(0, len(labels), 2)]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label) for label in row] for row in rows],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=translate("menu.placeholder", locale=locale),
    )
