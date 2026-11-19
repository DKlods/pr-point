"""Structured logging with secret redaction.

The formatter redacts known secret shapes from the final rendered message,
including exception text, so a token cannot leak through ``exc_info``.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

_BOT_TOKEN_RE = re.compile(r"\b\d{5,15}:[A-Za-z0-9_-]{20,}\b")
_URL_CREDENTIALS_RE = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<user>[^:@/\s]+):(?P<password>[^@/\s]+)@"
)
_INVITE_LINK_RE = re.compile(r"(https?://t\.me/(?:\+|joinchat/))[A-Za-z0-9_-]+")
_CHEQUE_PAYLOAD_RE = re.compile(r"(start=cheque_)[A-Z2-7]+")
_INIT_DATA_HASH_RE = re.compile(r"(?i)\b(hash=)[0-9a-f]{32,}")


def redact(text: str) -> str:
    """Mask secret-shaped values while keeping logs diagnosable."""
    text = _BOT_TOKEN_RE.sub("<redacted-bot-token>", text)
    text = _URL_CREDENTIALS_RE.sub(r"\g<scheme>\g<user>:***@", text)
    text = _INVITE_LINK_RE.sub(r"\1<redacted>", text)
    text = _CHEQUE_PAYLOAD_RE.sub(r"\1<redacted>", text)
    return _INIT_DATA_HASH_RE.sub(r"\1<redacted>", text)


class RedactingJsonFormatter(logging.Formatter):
    """Render one JSON object per line with redacted message and traceback."""

    def format(self, record: logging.LogRecord) -> str:
        message = redact(record.getMessage())
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": message,
        }
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))
        for key in ("correlation_id", "user_id", "task_id", "attempt_id"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class RedactingTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Configure the root logger once, for any process type."""
    handler = logging.StreamHandler(sys.stdout)
    if json_output:
        handler.setFormatter(RedactingJsonFormatter())
    else:
        handler.setFormatter(
            RedactingTextFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # aiogram/aiohttp are noisy at DEBUG; keep their default level unless asked.
    logging.getLogger("aiogram").setLevel(max(logging.INFO, root.level))
    logging.getLogger("aiohttp").setLevel(max(logging.INFO, root.level))
