from __future__ import annotations

import json
import logging

from pr_point.core.logging import RedactingJsonFormatter, configure_logging, redact


def test_redacts_bot_token() -> None:
    token = "123456789:" + "A" * 35
    assert token not in redact(f"connecting with {token}")
    assert "<redacted-bot-token>" in redact(token)


def test_redacts_dsn_password() -> None:
    text = redact("postgresql+asyncpg://user:hunter2@db:5432/prpoint")
    assert "hunter2" not in text
    assert "user:***@db" in text


def test_redacts_invite_links() -> None:
    text = redact("https://t.me/+AbCdEfGhIjK")
    assert "AbCdEfGhIjK" not in text
    assert "<redacted>" in text


def test_redacts_cheque_payload() -> None:
    text = redact("tap start=cheque_ABCDEF234567")
    assert "ABCDEF234567" not in text


def test_json_formatter_redacts_exception_text() -> None:
    token = "123456789:" + "B" * 35
    logger = logging.getLogger("tests.redaction")
    record = logger.makeRecord(
        logger.name,
        logging.ERROR,
        __file__,
        1,
        "failed for %s",
        (token,),
        None,
    )
    payload = json.loads(RedactingJsonFormatter().format(record))
    assert payload["level"] == "ERROR"
    assert token not in json.dumps(payload)
    assert "<redacted-bot-token>" in payload["event"]


def test_configure_logging_is_idempotent() -> None:
    configure_logging("INFO", json_output=True)
    configure_logging("DEBUG", json_output=False)
    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert root.level == logging.DEBUG
