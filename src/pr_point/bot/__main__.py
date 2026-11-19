"""Bot process entry point.

Run ``pr-point-bot --check`` to validate configuration and imports without
contacting Telegram.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from pydantic import ValidationError

from pr_point import __version__
from pr_point.bot.app import (
    BotAuthenticationError,
    StartupDependencyError,
    build_dispatcher,
    run_bot,
)
from pr_point.core.config import ConfigurationError, Settings, format_validation_error
from pr_point.core.i18n import i18n
from pr_point.core.logging import configure_logging

logger = logging.getLogger("pr_point.bot")


def _validate_locales() -> None:
    missing = [code for code in ("ru", "en") if code not in i18n.available_locales]
    if missing:
        raise ConfigurationError(
            "Compiled locale catalogs are missing for: "
            + ", ".join(missing)
            + ". Run: uv run pybabel compile -d src/pr_point/locales -D messages"
        )
    for locale in ("ru", "en"):
        text = i18n.gettext("common.ready", locale=locale)
        if not text or text == "common.ready":
            raise ConfigurationError(f"Locale catalog for '{locale}' has no common.ready entry")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pr-point-bot", description="PR Point Telegram bot")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration, catalogs, and wiring, then exit without polling",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = Settings()
    except ValidationError as exc:
        configure_logging("ERROR", json_output=False)
        logger.error("startup.invalid_configuration error=%s", format_validation_error(exc))
        return 2

    configure_logging(settings.log_level, json_output=settings.log_json)
    logger.info("startup.settings %s", settings.safe_summary())

    try:
        token = settings.require_bot_token()
    except ConfigurationError as exc:
        logger.error("startup.missing_credential error=%s", exc)
        return 2

    if args.check:
        try:
            _validate_locales()
            build_dispatcher(settings)
        except ConfigurationError as exc:
            logger.error("startup.check_failed error=%s", exc)
            return 2
        logger.info("startup.check_ok locales=%s", list(i18n.available_locales))
        return 0

    try:
        asyncio.run(run_bot(settings, token))
    except KeyboardInterrupt:  # pragma: no cover - interactive Ctrl+C
        logger.info("bot.interrupted")
        return 130
    except BotAuthenticationError as exc:
        logger.error("startup.authentication_failed error=%s", exc)
        return 3
    except StartupDependencyError as exc:
        logger.error("startup.dependency_unavailable error=%s", exc)
        return 4
    except Exception:
        logger.exception("startup.unhandled_error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
