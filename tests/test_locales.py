from __future__ import annotations

import re
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

from pr_point.core.i18n import i18n
from pr_point.core.locales import (
    DEFAULT_LOCALE,
    LOCALES_DIR,
    SUPPORTED_LOCALES,
    StaticLocaleResolver,
    TelegramLocaleResolver,
    normalize_locale,
)

PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")


def catalog_path(locale: str) -> Path:
    return LOCALES_DIR / locale / "LC_MESSAGES" / "messages.po"


def load_catalog(locale: str) -> dict[str, set[str]]:
    with catalog_path(locale).open("rb") as handle:
        catalog = read_po(handle)
    messages: dict[str, set[str]] = {}
    for message in catalog:
        if not message.id:
            continue
        text = message.string if isinstance(message.string, str) else " ".join(message.string)
        messages[message.id] = set(PLACEHOLDER_RE.findall(text))
    return messages


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ru", "ru"),
        ("en-US", "en"),
        ("en_GB", "en"),
        ("RU", "ru"),
        ("de", "ru"),
        (None, "ru"),
        ("", "ru"),
        ("kz", "ru"),
    ],
)
def test_normalize_locale(code: str | None, expected: str) -> None:
    assert normalize_locale(code) == expected


def test_normalize_locale_supports_custom_default() -> None:
    assert normalize_locale("de", default="en") == "en"


def test_localization_policy_constants() -> None:
    assert DEFAULT_LOCALE == "ru"
    assert SUPPORTED_LOCALES == ("ru", "en")


def test_catalogs_have_identical_message_ids() -> None:
    ru = load_catalog("ru")
    en = load_catalog("en")
    assert ru.keys() == en.keys()
    assert ru, "catalogs must not be empty"


def test_catalogs_have_placeholder_parity() -> None:
    ru = load_catalog("ru")
    en = load_catalog("en")
    mismatched = {key: (ru[key], en[key]) for key in ru if ru[key] != en[key]}
    assert not mismatched, f"placeholder mismatch: {mismatched}"


def test_compiled_catalogs_are_loaded() -> None:
    assert {"ru", "en"}.issubset(set(i18n.available_locales))
    assert i18n.gettext("common.ready", locale="ru") == "Готово."
    assert i18n.gettext("common.ready", locale="en") == "Ready."


def test_unknown_key_is_returned_verbatim() -> None:
    assert i18n.gettext("does.not.exist", locale="ru") == "does.not.exist"


async def test_telegram_resolver_uses_language_code() -> None:
    class User:
        language_code = "en"

    resolver = TelegramLocaleResolver("ru")
    assert await resolver.resolve(object(), {"event_from_user": User()}) == "en"


async def test_telegram_resolver_falls_back_without_user() -> None:
    resolver = TelegramLocaleResolver("ru")
    assert await resolver.resolve(object(), {}) == "ru"


async def test_static_resolver() -> None:
    assert await StaticLocaleResolver("en").resolve(object(), {}) == "en"
    with pytest.raises(ValueError):
        StaticLocaleResolver("de")
