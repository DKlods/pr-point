from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from pr_point.core.config import (
    ConfigurationError,
    Settings,
    format_validation_error,
    redact_dsn,
)


def make_settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_defaults_are_development_safe() -> None:
    settings = make_settings()
    assert settings.environment == "development"
    assert settings.bot_token is None
    assert settings.log_level == "INFO"
    assert settings.default_locale == "ru"
    assert settings.locale_codes == ("ru", "en")
    assert settings.database_url.get_secret_value().startswith("postgresql+asyncpg://")
    assert settings.redis_url.get_secret_value().startswith("redis://")


def test_missing_token_is_a_clear_error() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        make_settings().require_bot_token()
    assert "BOT_TOKEN is not set" in str(excinfo.value)
    assert "BotFather" in str(excinfo.value)


def test_malformed_token_is_rejected_without_echoing_it(fake_token: str) -> None:
    bad = "not-a-token-value"
    with pytest.raises(ConfigurationError) as excinfo:
        make_settings(bot_token=SecretStr(bad)).require_bot_token()
    assert "invalid format" in str(excinfo.value)
    assert bad not in str(excinfo.value)


def test_valid_token_is_returned(fake_token: str) -> None:
    assert make_settings(bot_token=SecretStr(fake_token)).require_bot_token() == fake_token


@pytest.mark.parametrize("level", ["TRACE", "verbose", ""])
def test_invalid_log_level(level: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(log_level=level)


def test_log_level_is_normalized() -> None:
    assert make_settings(log_level="debug").log_level == "DEBUG"


def test_locale_must_be_supported() -> None:
    with pytest.raises(ValidationError):
        make_settings(default_locale="de")


def test_default_locale_must_be_listed() -> None:
    with pytest.raises(ValidationError):
        make_settings(default_locale="en", supported_locales="ru")


def test_supported_locales_are_deduplicated() -> None:
    settings = make_settings(supported_locales="ru,en,ru")
    assert settings.supported_locales == "ru,en"


def test_database_scheme_is_enforced() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=SecretStr("postgresql://user:pass@localhost/db"))


def test_redis_scheme_is_enforced() -> None:
    with pytest.raises(ValidationError):
        make_settings(redis_url=SecretStr("http://localhost:6379"))


def test_safe_summary_contains_no_secrets(fake_token: str) -> None:
    settings = make_settings(
        bot_token=SecretStr(fake_token),
        database_url=SecretStr("postgresql+asyncpg://user:supersecret@db:5432/prpoint"),
        redis_url=SecretStr("redis://:redispass@cache:6379/0"),
    )
    rendered = repr(settings.safe_summary())
    assert fake_token not in rendered
    assert "supersecret" not in rendered
    assert "redispass" not in rendered
    assert "***" in rendered


def test_redact_dsn_keeps_structure() -> None:
    redacted = redact_dsn("postgresql+asyncpg://user:pw@host:5432/db?ssl=require")
    assert redacted == "postgresql+asyncpg://user:***@host:5432/db?ssl=require"


def test_redact_dsn_without_password_is_unchanged() -> None:
    assert redact_dsn("redis://localhost:6379/0") == "redis://localhost:6379/0"


def test_validation_error_omits_input_values(fake_token: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        make_settings(database_url=SecretStr(f"mysql://user:{fake_token}@host/db"))
    message = format_validation_error(excinfo.value)
    assert "DATABASE_URL".lower() in message.lower()
    assert fake_token not in message
    assert "mysql://" not in message


def test_health_port_bounds() -> None:
    with pytest.raises(ValidationError):
        make_settings(health_port=0)


def test_view_delay_range_and_default() -> None:
    assert make_settings().view_post_confirm_delay_seconds == 10
    assert make_settings(view_post_confirm_delay_seconds=1).view_post_confirm_delay_seconds == 1
    assert make_settings(view_post_confirm_delay_seconds=300).view_post_confirm_delay_seconds == 300
    for value in (0, -1, 301):
        with pytest.raises(ValidationError):
            make_settings(view_post_confirm_delay_seconds=value)


def test_view_confirm_secret_is_required_in_production() -> None:
    with pytest.raises(ValidationError):
        make_settings(environment="production")
    settings = make_settings(
        environment="production",
        view_confirm_secret=SecretStr("x" * 32),
        cheque_secret=SecretStr("c" * 32),
    )
    assert settings.view_confirm_secret_value == "x" * 32


def test_cheque_secret_is_required_in_production() -> None:
    with pytest.raises(ValidationError):
        make_settings(
            environment="production",
            view_confirm_secret=SecretStr("x" * 32),
        )
    settings = make_settings(
        environment="production",
        view_confirm_secret=SecretStr("x" * 32),
        cheque_secret=SecretStr("c" * 32),
    )
    assert settings.cheque_secret_value == "c" * 32
    assert settings.cheque_configured is True
    assert settings.safe_summary()["cheque_secret_set"] is True
    assert "c" * 32 not in repr(settings.safe_summary())


def test_cheque_secret_has_a_minimum_length() -> None:
    with pytest.raises(ValidationError):
        make_settings(cheque_secret=SecretStr("short"))
    secret = "q" * 32
    settings = make_settings(cheque_secret=SecretStr(secret))
    assert settings.cheque_secret_value == secret
    assert settings.cheque_configured is True


def test_cheque_key_versions_are_validated_and_never_rendered() -> None:
    legacy = "l" * 32
    current = "n" * 32
    settings = make_settings(
        cheque_secret=SecretStr(legacy),
        cheque_keys={2: SecretStr(current)},
        cheque_active_key_version=2,
    )
    assert settings.cheque_key_material() == {0: legacy, 2: current}
    assert settings.cheque_configured is True
    summary = repr(settings.safe_summary())
    assert legacy not in summary
    assert current not in summary
    assert settings.safe_summary()["cheque_key_versions"] == [0, 2]
    assert settings.safe_summary()["cheque_active_key_version"] == 2

    with pytest.raises(ValidationError):
        make_settings(cheque_keys={0: SecretStr(current)})
    with pytest.raises(ValidationError):
        make_settings(cheque_keys={65536: SecretStr(current)})
    short_key = "short-key-value-that-must-not-leak"
    with pytest.raises(ValidationError) as key_excinfo:
        make_settings(cheque_keys={1: SecretStr(short_key)})
    assert short_key not in format_validation_error(key_excinfo.value)
    with pytest.raises(ValidationError):
        make_settings(
            cheque_secret=SecretStr(legacy),
            cheque_keys={2: SecretStr(current)},
            cheque_active_key_version=3,
        )


def test_cheque_keys_can_replace_the_legacy_secret_in_production() -> None:
    current = "k" * 32
    settings = make_settings(
        environment="production",
        view_confirm_secret=SecretStr("x" * 32),
        cheque_keys={4: SecretStr(current)},
        cheque_active_key_version=4,
    )
    assert settings.cheque_secret_value is None
    assert settings.cheque_configured is True
    assert settings.cheque_key_material() == {4: current}
    assert current not in repr(settings.safe_summary())


def test_view_confirm_secret_has_a_minimum_length_and_stays_secret() -> None:
    with pytest.raises(ValidationError):
        make_settings(view_confirm_secret=SecretStr("short"))
    secret = "s" * 40
    settings = make_settings(view_confirm_secret=SecretStr(secret))
    assert settings.view_confirm_secret_value == secret
    assert settings.safe_summary()["view_confirm_secret_set"] is True
    assert secret not in repr(settings.safe_summary())


def test_phase6_defaults_are_fail_closed() -> None:
    settings = make_settings()
    assert "message_reaction" in settings.allowed_updates_list
    assert settings.reaction_updates_enabled
    assert settings.web_app_enabled is False
    assert settings.web_app_attestation_secret is None
    assert settings.web_app_attestation_configured is False
    assert settings.web_app_auth_max_age_seconds == 300
    assert settings.web_app_nonce_ttl_seconds == 900
    assert settings.web_app_attestation_ttl_seconds == 300
    assert settings.rate_limit_screenshot_per_hour == 10
    assert settings.manual_caption_max_length == 500


def test_web_app_enabled_requires_attestation_secret() -> None:
    with pytest.raises(ValidationError):
        make_settings(web_app_enabled=True)
    with pytest.raises(ValidationError):
        make_settings(web_app_attestation_secret="too-short")
    secret = "x" * 32
    settings = make_settings(
        web_app_enabled=True,
        web_app_attestation_secret=secret,
    )
    assert settings.web_app_attestation_configured is True
    assert settings.web_app_attestation_secret_value == secret
    assert settings.safe_summary()["web_app_attestation_secret_set"] is True
    assert secret not in repr(settings.safe_summary())


def test_allowed_updates_reject_unknown_or_missing_core_types() -> None:
    assert make_settings(
        telegram_allowed_updates="message,callback_query,message_reaction"
    ).reaction_updates_enabled
    disabled = make_settings(telegram_allowed_updates="message,callback_query")
    assert not disabled.reaction_updates_enabled
    for value in (
        "message,callback_query,not_a_real_update",
        "message",
        "callback_query",
        "",
    ):
        with pytest.raises(ValidationError):
            make_settings(telegram_allowed_updates=value)
