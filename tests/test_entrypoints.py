from __future__ import annotations

import pytest

from pr_point.bot.__main__ import main as bot_main
from pr_point.workers.__main__ import main as worker_main


def test_bot_check_succeeds_with_valid_shaped_token(
    monkeypatch: pytest.MonkeyPatch, fake_token: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", fake_token)
    assert bot_main(["--check"]) == 0


def test_bot_exits_2_without_token() -> None:
    assert bot_main(["--check"]) == 2


def test_bot_exits_2_for_malformed_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "abc")
    assert bot_main(["--check"]) == 2


def test_bot_exits_2_for_invalid_settings(monkeypatch: pytest.MonkeyPatch, fake_token: str) -> None:
    monkeypatch.setenv("BOT_TOKEN", fake_token)
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    assert bot_main(["--check"]) == 2


def test_bot_version_exits_zero() -> None:
    with pytest.raises(SystemExit) as excinfo:
        bot_main(["--version"])
    assert excinfo.value.code == 0


def test_worker_check_succeeds() -> None:
    assert worker_main(["--check"]) == 0


def test_worker_exits_2_for_invalid_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_LOCALE", "de")
    assert worker_main(["--check"]) == 2


def test_worker_version_exits_zero() -> None:
    with pytest.raises(SystemExit) as excinfo:
        worker_main(["--version"])
    assert excinfo.value.code == 0


def test_dispatcher_builds_without_handlers() -> None:
    from pr_point.bot.app import build_dispatcher
    from pr_point.core.config import Settings

    dispatcher = build_dispatcher(Settings(_env_file=None))
    assert dispatcher["settings"].default_locale == "ru"
