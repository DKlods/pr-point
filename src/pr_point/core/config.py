"""Typed application configuration.

Secrets are never stored as plain ``str`` and are never included in
``safe_summary`` or log output.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from pr_point.domain.policies import (
    DEFAULT_VIEW_CONFIRM_DELAY_SECONDS,
    MAX_MANUAL_CAPTION_LENGTH,
    MAX_VIEW_CONFIRM_DELAY_SECONDS,
    MIN_VIEW_CONFIRM_DELAY_SECONDS,
    WEB_APP_ATTESTATION_TTL_SECONDS,
    WEB_APP_AUTH_MAX_AGE_SECONDS,
    WEB_APP_NONCE_TTL_SECONDS,
)

SUPPORTED_LOCALES: tuple[str, ...] = ("ru", "en")
DEFAULT_LOCALE = "ru"

_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}
_BOT_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{20,}$")


class ConfigurationError(RuntimeError):
    """Raised when the environment cannot produce a safe, runnable process."""


def redact_dsn(dsn: str) -> str:
    """Return a DSN with any password replaced by ``***``."""
    try:
        parts = urlsplit(dsn)
    except ValueError:
        return "<invalid-dsn>"
    if not parts.password:
        return dsn
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    netloc = f"{parts.username or ''}:***@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class Settings(BaseSettings):
    """Environment-driven settings.

    Every field has a development-safe default except ``bot_token``, which is
    required only by the bot process.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Literal["development", "test", "production"] = "development"
    bot_token: SecretStr | None = None

    # Server-side HMAC key for view-post confirmation callbacks. It must not be
    # committed and is required in production. A missing key fails closed:
    # view-post attempts cannot start and confirmation callbacks are rejected.
    view_confirm_secret: SecretStr | None = None

    # Master secret for cheque bearer codes. Keys for the lookup digest, the
    # reversible ciphertext, and short-lived claim tokens are derived from it
    # with HKDF. This is key version 0, the original format; keeping it means
    # already-issued cheques and deep links remain valid. A missing secret
    # disables cheque creation/claim-by-code and is rejected in production
    # unless a replacement version is configured. It is never rendered/logged.
    cheque_secret: SecretStr | None = None

    # Additional retained cheque key versions, as a JSON object of
    # ``{"1": "<at-least-32-characters>", ...}``. Version 0 is always
    # ``CHEQUE_SECRET`` and must not be repeated here. Keep old versions until
    # no outstanding cheque depends on them (see docs/SECURITY.md).
    cheque_keys: dict[int, SecretStr] = Field(default_factory=dict)

    # Key version used for newly created cheques. It must exist in
    # ``CHEQUE_SECRET`` (0) or ``CHEQUE_KEYS``. Existing cheques always use the
    # version stored on their row.
    cheque_active_key_version: int = Field(default=0, ge=0, le=65535)

    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://prpoint:prpoint@127.0.0.1:5432/prpoint"
    )
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")

    log_level: str = "INFO"
    log_json: bool = True
    default_locale: str = DEFAULT_LOCALE
    supported_locales: str = "ru,en"

    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    redis_max_connections: int = Field(default=20, ge=1, le=200)
    startup_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    polling_timeout_seconds: int = Field(default=10, ge=1, le=60)
    worker_heartbeat_seconds: float = Field(default=10.0, gt=0, le=300)
    worker_heartbeat_ttl_seconds: int = Field(default=30, ge=5, le=600)

    health_host: str = "127.0.0.1"
    health_port: int = Field(default=8080, ge=1, le=65535)

    # Phase 4 Earn policy. Values are injected from the environment and are
    # snapshotted onto attempts where they affect money or timing.
    task_attempt_ttl_minutes: int = Field(default=60, ge=1, le=1440)
    view_post_confirm_delay_seconds: int = Field(
        default=DEFAULT_VIEW_CONFIRM_DELAY_SECONDS,
        ge=MIN_VIEW_CONFIRM_DELAY_SECONDS,
        le=MAX_VIEW_CONFIRM_DELAY_SECONDS,
    )
    report_comment_max_length: int = Field(default=500, ge=0, le=2000)
    report_duplicate_window_minutes: int = Field(default=60, ge=0, le=1440)
    rate_limit_start_per_minute: int = Field(default=5, ge=1, le=600)
    rate_limit_verify_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_confirm_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_report_per_hour: int = Field(default=5, ge=1, le=600)
    rate_limit_hide_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_callback_per_minute: int = Field(default=60, ge=1, le=6000)
    rate_limit_screenshot_per_hour: int = Field(default=10, ge=1, le=600)
    rate_limit_cheque_claim_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_mandatory_verify_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_mandatory_add_per_minute: int = Field(default=5, ge=1, le=600)
    rate_limit_mandatory_check_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_mandatory_config_per_minute: int = Field(default=20, ge=1, le=600)
    rate_limit_mandatory_callback_per_minute: int = Field(default=60, ge=1, le=6000)

    # Optional platform-wide mandatory-subscription gate. It stays disabled
    # unless an operator sets this to an existing config whose owner has the
    # trusted ``admin`` role. A participant's own config can never become a
    # global policy. See docs/DECISIONS.md (ADR-113).
    mandatory_global_config_id: int | None = Field(default=None, ge=1)

    # Update types requested from Telegram. ``message_reaction`` is required for
    # automatic reaction tasks; removing it disables that mode instead of
    # silently accepting reaction tasks that can never be verified.
    telegram_allowed_updates: str = (
        "message,callback_query,my_chat_member,message_reaction,"
        "pre_checkout_query,channel_post,edited_channel_post"
    )

    # Automatic Web App confirmation requires a live server-side integrator that
    # calls ``WebAppService.confirm``. Without it, Web App tasks are limited to
    # the explicitly declared manual review flow.
    web_app_enabled: bool = False

    # Server-to-server completion attestation secret. It authenticates the
    # integrator, never the Mini App client. Automatic Web App confirmation is
    # rejected until this is configured.
    web_app_attestation_secret: SecretStr | None = None

    # Phase 6 verification policy. Mini App initData is short lived; its nonce
    # is single use. Both are checked against the PostgreSQL clock.
    web_app_auth_max_age_seconds: int = Field(default=WEB_APP_AUTH_MAX_AGE_SECONDS, ge=60, le=900)
    web_app_nonce_ttl_seconds: int = Field(default=WEB_APP_NONCE_TTL_SECONDS, ge=60, le=3600)
    web_app_attestation_ttl_seconds: int = Field(
        default=WEB_APP_ATTESTATION_TTL_SECONDS, ge=30, le=900
    )
    manual_caption_max_length: int = Field(default=MAX_MANUAL_CAPTION_LENGTH, ge=0, le=2000)

    # Phase 12 auto-source queue policy (D4). These defaults are conservative
    # and independent of the number of worker processes.
    auto_queue_max_rows: int = Field(default=100, ge=1, le=10_000)
    auto_deferral_max_age_hours: int = Field(default=24, ge=1, le=168)
    auto_work_lease_seconds: int = Field(default=120, ge=10, le=3600)

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in _LOG_LEVELS:
            allowed = ", ".join(sorted(_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of: {allowed}")
        return normalized

    @field_validator("default_locale")
    @classmethod
    def _validate_default_locale(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in SUPPORTED_LOCALES:
            raise ValueError(f"DEFAULT_LOCALE must be one of: {', '.join(SUPPORTED_LOCALES)}")
        return normalized

    @field_validator("supported_locales")
    @classmethod
    def _validate_supported_locales(cls, value: str) -> str:
        codes = [part.strip().lower() for part in value.split(",") if part.strip()]
        if not codes:
            raise ValueError("SUPPORTED_LOCALES must contain at least one locale")
        unknown = sorted(set(codes) - set(SUPPORTED_LOCALES))
        if unknown:
            raise ValueError("SUPPORTED_LOCALES contains unsupported codes: " + ", ".join(unknown))
        return ",".join(dict.fromkeys(codes))

    @field_validator("cheque_secret")
    @classmethod
    def _validate_cheque_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        secret = value.get_secret_value()
        if len(secret) < 32:
            raise ValueError("CHEQUE_SECRET must be at least 32 characters")
        return value

    @field_validator("cheque_keys")
    @classmethod
    def _validate_cheque_keys(cls, value: dict[int, SecretStr]) -> dict[int, SecretStr]:
        for version, secret in value.items():
            if not 1 <= version <= 65535:
                raise ValueError("CHEQUE_KEYS version must be between 1 and 65535")
            if len(secret.get_secret_value()) < 32:
                raise ValueError(f"CHEQUE_KEYS version {version} must be at least 32 characters")
        return value

    @field_validator("view_confirm_secret")
    @classmethod
    def _validate_view_confirm_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        secret = value.get_secret_value()
        if len(secret) < 32:
            raise ValueError("VIEW_CONFIRM_SECRET must be at least 32 characters")
        return value

    @field_validator("web_app_attestation_secret")
    @classmethod
    def _validate_web_app_attestation_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        secret = value.get_secret_value()
        if len(secret) < 32:
            raise ValueError("WEB_APP_ATTESTATION_SECRET must be at least 32 characters")
        return value

    @field_validator("telegram_allowed_updates")
    @classmethod
    def _validate_allowed_updates(cls, value: str) -> str:
        allowed = {
            "message",
            "callback_query",
            "my_chat_member",
            "message_reaction",
            "pre_checkout_query",
            "channel_post",
            "edited_channel_post",
        }
        items = [part.strip() for part in value.split(",") if part.strip()]
        if not items:
            raise ValueError("TELEGRAM_ALLOWED_UPDATES must contain at least one update type")
        unknown = sorted(set(items) - allowed)
        if unknown:
            raise ValueError(
                "TELEGRAM_ALLOWED_UPDATES contains unsupported values: " + ", ".join(unknown)
            )
        if "message" not in items or "callback_query" not in items:
            raise ValueError("TELEGRAM_ALLOWED_UPDATES must include message and callback_query")
        return ",".join(dict.fromkeys(items))

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: SecretStr) -> SecretStr:
        dsn = value.get_secret_value()
        if not dsn.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg:// scheme")
        return value

    @field_validator("redis_url")
    @classmethod
    def _validate_redis_url(cls, value: SecretStr) -> SecretStr:
        dsn = value.get_secret_value()
        if not (dsn.startswith("redis://") or dsn.startswith("rediss://")):
            raise ValueError("REDIS_URL must use the redis:// or rediss:// scheme")
        return value

    @model_validator(mode="after")
    def _validate_locale_consistency(self) -> Settings:
        if self.default_locale not in self.locale_codes:
            raise ValueError("DEFAULT_LOCALE must be listed in SUPPORTED_LOCALES")
        if self.environment == "production" and self.view_confirm_secret is None:
            raise ValueError("VIEW_CONFIRM_SECRET is required in production")
        material = self.cheque_key_material()
        if material and self.cheque_active_key_version not in material:
            raise ValueError(
                "CHEQUE_ACTIVE_KEY_VERSION has no matching CHEQUE_SECRET/CHEQUE_KEYS entry"
            )
        if self.environment == "production" and not material:
            raise ValueError("CHEQUE_SECRET or CHEQUE_KEYS is required in production")
        if self.web_app_enabled and self.web_app_attestation_secret is None:
            raise ValueError("WEB_APP_ATTESTATION_SECRET is required when WEB_APP_ENABLED is true")
        return self

    @property
    def locale_codes(self) -> tuple[str, ...]:
        return tuple(self.supported_locales.split(","))

    @property
    def view_confirm_secret_value(self) -> str | None:
        """Return the secret for service wiring without exposing it in summaries."""
        if self.view_confirm_secret is None:
            return None
        return self.view_confirm_secret.get_secret_value()

    @property
    def bot_token_value(self) -> str | None:
        """Return the token for Web App signature checks without logging it."""
        if self.bot_token is None:
            return None
        return self.bot_token.get_secret_value()

    @property
    def cheque_secret_value(self) -> str | None:
        """Return the legacy (version 0) cheque secret, never for logs."""
        if self.cheque_secret is None:
            return None
        return self.cheque_secret.get_secret_value()

    def cheque_key_material(self) -> dict[int, str]:
        """Return ``{version: secret}`` for codec wiring. Never log the result."""
        material: dict[int, str] = {}
        if self.cheque_secret is not None:
            material[0] = self.cheque_secret.get_secret_value()
        for version, secret in self.cheque_keys.items():
            material[version] = secret.get_secret_value()
        return material

    @property
    def cheque_configured(self) -> bool:
        return self.cheque_active_key_version in self.cheque_key_material()

    @property
    def web_app_attestation_secret_value(self) -> str | None:
        """Return the integrator secret for attestation checks, never for logs."""
        if self.web_app_attestation_secret is None:
            return None
        return self.web_app_attestation_secret.get_secret_value()

    @property
    def web_app_attestation_configured(self) -> bool:
        return self.web_app_attestation_secret is not None

    @property
    def allowed_updates_list(self) -> tuple[str, ...]:
        return tuple(self.telegram_allowed_updates.split(","))

    @property
    def reaction_updates_enabled(self) -> bool:
        return "message_reaction" in self.allowed_updates_list

    def require_bot_token(self) -> str:
        """Return the bot token or raise a safe, actionable error."""
        if self.bot_token is None:
            raise ConfigurationError(
                "BOT_TOKEN is not set. Copy .env.example to .env and provide a real "
                "token from @BotFather. The bot will not start with a placeholder."
            )
        token = self.bot_token.get_secret_value().strip()
        if not token:
            raise ConfigurationError("BOT_TOKEN is empty. Provide a real token from @BotFather.")
        if not _BOT_TOKEN_RE.match(token):
            raise ConfigurationError(
                "BOT_TOKEN has an invalid format. Expected '<digits>:<secret>'. "
                "The value is not printed for security reasons."
            )
        return token

    def safe_summary(self) -> dict[str, object]:
        """A loggable view that never contains a secret."""
        return {
            "environment": self.environment,
            "bot_token_set": self.bot_token is not None,
            "view_confirm_secret_set": self.view_confirm_secret is not None,
            "cheque_secret_set": self.cheque_secret is not None,
            "cheque_key_versions": sorted(self.cheque_key_material()),
            "cheque_active_key_version": self.cheque_active_key_version,
            "mandatory_global_config_set": self.mandatory_global_config_id is not None,
            "web_app_attestation_secret_set": self.web_app_attestation_secret is not None,
            "database_dsn": redact_dsn(self.database_url.get_secret_value()),
            "redis_dsn": redact_dsn(self.redis_url.get_secret_value()),
            "log_level": self.log_level,
            "default_locale": self.default_locale,
            "supported_locales": list(self.locale_codes),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def format_validation_error(exc: ValidationError) -> str:
    """Describe a settings validation error without echoing secret inputs.

    Pydantic includes ``input_value`` in its default rendering. That can leak
    a token or DSN password into logs, so only locations and messages are
    returned here.
    """
    problems: list[str] = []
    for error in exc.errors(include_url=False, include_input=False):
        location = ".".join(str(part) for part in error["loc"])
        problems.append(f"{location}: {error['msg']}")
    return "; ".join(problems) or "invalid configuration"
