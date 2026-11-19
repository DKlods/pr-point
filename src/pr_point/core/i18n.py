"""aiogram I18n wiring.

Catalogs live inside the package (``pr_point/locales``) so an installed wheel
always carries its translations. ``ru`` is the default and fallback locale.
"""

from __future__ import annotations

from aiogram.utils.i18n import I18n

from pr_point.core.locales import DEFAULT_LOCALE, LOCALES_DIR

i18n = I18n(
    path=str(LOCALES_DIR),
    default_locale=DEFAULT_LOCALE,
    domain="messages",
)


def translate(key: str, *, locale: str | None = None, **values: object) -> str:
    """Return a catalog message for an explicit locale and format placeholders ``{name}``."""
    text = i18n.gettext(key, locale=locale)
    if values:
        return text.format(**values)
    return text


__all__ = ["i18n", "translate"]
