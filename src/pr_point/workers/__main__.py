"""Worker process entry point.

Run ``pr-point-worker --check`` to validate configuration and imports without
contacting PostgreSQL, Redis, or Telegram.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from pydantic import ValidationError

from pr_point import __version__
from pr_point.core.config import Settings, format_validation_error
from pr_point.core.i18n import i18n
from pr_point.core.logging import configure_logging
from pr_point.workers.runtime import WorkerDependencyError, run_worker

logger = logging.getLogger("pr_point.worker")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pr-point-worker", description="PR Point background worker"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration and imports, then exit without connecting",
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

    if args.check:
        logger.info("startup.check_ok locales=%s", list(i18n.available_locales))
        return 0

    try:
        asyncio.run(run_worker(settings))
    except KeyboardInterrupt:  # pragma: no cover - interactive Ctrl+C
        logger.info("worker.interrupted")
        return 130
    except WorkerDependencyError as exc:
        logger.error("startup.dependency_unavailable error=%s", exc)
        return 4
    except Exception:
        logger.exception("startup.unhandled_error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
