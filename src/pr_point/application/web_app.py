"""Telegram Mini App ``initData`` validation for ``web_app`` tasks.

The validator follows Telegram's documented HMAC-SHA256 scheme:

    secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token)
    expected    = HMAC_SHA256(key=secret_key, msg=data_check_string)

Only ``hash`` is excluded from ``data_check_string``. The comparison is
constant time. ``auth_date`` is bounded against the authoritative PostgreSQL
clock, not a client timestamp.

A valid ``initData`` proves Telegram identity and payload integrity. It does not
by itself prove that an arbitrary external business action happened. This module
therefore consumes a server-issued, single-use nonce that is bound to one
attempt; external Mini Apps that cannot send a trusted completion are expected
to use the explicitly declared manual review flow instead.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import (
    ACTIVE_ATTEMPT_STATUSES,
    AttemptNotActiveError,
    AttemptNotFoundError,
    EarnError,
)
from pr_point.application.nonces import new_web_app_nonce
from pr_point.application.settlement import (
    ReleaseOutcome,
    SettlementOutcome,
    SettlementService,
)
from pr_point.domain.enums import AttemptStatus, TaskType, VerifierMode
from pr_point.domain.policies import (
    WEB_APP_AUTH_MAX_AGE_SECONDS,
    WEB_APP_AUTH_MAX_FUTURE_SKEW_SECONDS,
    WEB_APP_NONCE_TTL_SECONDS,
)
from pr_point.infrastructure.db.models.campaign import Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt

NONCE_PREFIX = "wa1"
MAX_INIT_DATA_LENGTH = 16_384


class InitDataError(EarnError):
    code = "web_app_init_data_invalid"

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class WebAppNonceError(EarnError):
    code = "web_app_nonce_invalid"


@dataclass(frozen=True, slots=True)
class TelegramWebAppUser:
    id: int
    auth_date: int = 0
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = None
    is_premium: bool = False


@dataclass(frozen=True, slots=True)
class WebAppConfirmationResult:
    attempt_id: int
    task_id: int
    settlement: SettlementOutcome
    user_id: int


def parse_init_data(init_data: str) -> dict[str, str]:
    if not init_data or not isinstance(init_data, str):
        raise InitDataError("init_data_missing")
    if len(init_data) > MAX_INIT_DATA_LENGTH:
        raise InitDataError("init_data_too_large")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except ValueError as exc:
        raise InitDataError("init_data_malformed") from exc
    data: dict[str, str] = {}
    for key, value in pairs:
        if not key or key in data:
            # Duplicate or empty keys make the signed payload ambiguous.
            raise InitDataError("init_data_malformed")
        data[key] = value
    return data


def _data_check_string(data: dict[str, str]) -> str:
    return "\n".join(
        f"{key}={value}" for key, value in sorted(data.items(), key=lambda item: item[0])
    )


def validate_init_data(
    init_data: str,
    *,
    bot_token: str | None,
    now: datetime,
    max_age_seconds: int = WEB_APP_AUTH_MAX_AGE_SECONDS,
    future_skew_seconds: int = WEB_APP_AUTH_MAX_FUTURE_SKEW_SECONDS,
) -> TelegramWebAppUser:
    """Validate the signature, freshness, and Telegram user of ``initData``."""
    if not bot_token:
        raise InitDataError("init_data_secret_missing")
    data = parse_init_data(init_data)
    supplied_hash = data.pop("hash", None)
    if not supplied_hash:
        raise InitDataError("init_data_hash_missing")
    if not supplied_hash.isascii():
        # hmac.compare_digest rejects non-ASCII str operands; hostile input must
        # be a validation failure, not an unhandled TypeError.
        raise InitDataError("init_data_hash_invalid")
    auth_date_raw = data.get("auth_date")
    user_raw = data.get("user")
    if auth_date_raw is None or user_raw is None:
        raise InitDataError("init_data_fields_missing")

    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected = hmac.new(
        secret_key,
        _data_check_string(data).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, supplied_hash):
        raise InitDataError("init_data_hash_invalid")

    try:
        auth_date = int(auth_date_raw)
    except (TypeError, ValueError) as exc:
        raise InitDataError("init_data_auth_date_invalid") from exc
    moment = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    now_epoch = int(moment.timestamp())
    if auth_date > now_epoch + future_skew_seconds:
        raise InitDataError("init_data_auth_date_future")
    if now_epoch - auth_date > max_age_seconds:
        raise InitDataError("init_data_auth_date_stale")

    try:
        user_payload = json.loads(user_raw)
    except (TypeError, ValueError) as exc:
        raise InitDataError("init_data_user_invalid") from exc
    if not isinstance(user_payload, dict):
        raise InitDataError("init_data_user_invalid")
    try:
        telegram_id = int(user_payload["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InitDataError("init_data_user_invalid") from exc
    if telegram_id <= 0:
        raise InitDataError("init_data_user_invalid")
    return TelegramWebAppUser(
        id=telegram_id,
        auth_date=auth_date,
        first_name=_optional_str(user_payload.get("first_name")),
        last_name=_optional_str(user_payload.get("last_name")),
        username=_optional_str(user_payload.get("username")),
        language_code=_optional_str(user_payload.get("language_code")),
        is_premium=bool(user_payload.get("is_premium", False)),
    )


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def encode_web_app_nonce(attempt_id: int, nonce: str) -> str:
    if attempt_id <= 0 or not nonce:
        raise WebAppNonceError("web_app_nonce_invalid")
    return f"{NONCE_PREFIX}.{attempt_id}.{nonce}"


def parse_web_app_nonce(value: str) -> tuple[int, str]:
    if not value or len(value) > 128:
        raise WebAppNonceError("web_app_nonce_invalid")
    parts = value.split(".")
    if len(parts) != 3 or parts[0] != NONCE_PREFIX:
        raise WebAppNonceError("web_app_nonce_invalid")
    try:
        attempt_id = int(parts[1])
    except ValueError as exc:
        raise WebAppNonceError("web_app_nonce_invalid") from exc
    nonce = parts[2]
    if attempt_id <= 0 or not nonce:
        raise WebAppNonceError("web_app_nonce_invalid")
    return attempt_id, nonce


def web_app_state(payload: dict[str, object] | None) -> dict[str, object]:
    state = (payload or {}).get("web_app")
    return dict(state) if isinstance(state, dict) else {}


class WebAppService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        bot_token: str | None,
        clock: Clock | None = None,
        auth_max_age_seconds: int = WEB_APP_AUTH_MAX_AGE_SECONDS,
        nonce_ttl_seconds: int = WEB_APP_NONCE_TTL_SECONDS,
    ) -> None:
        self.session = session
        self.bot_token = bot_token
        self.clock = clock or DatabaseClock()
        self.auth_max_age_seconds = auth_max_age_seconds
        self.nonce_ttl_seconds = nonce_ttl_seconds

    async def confirm(
        self,
        *,
        init_data: str,
        nonce: str,
        expected_user_id: int | None = None,
        task_id: int | None = None,
    ) -> WebAppConfirmationResult:
        attempt_id, raw_nonce = parse_web_app_nonce(nonce)
        attempt = await self._lock_attempt(attempt_id)
        if attempt is None:
            raise AttemptNotFoundError("attempt does not exist")
        current = await self.clock.now(self.session)

        init_user = validate_init_data(
            init_data,
            bot_token=self.bot_token,
            now=current,
            max_age_seconds=self.auth_max_age_seconds,
        )
        if expected_user_id is not None and init_user.id != expected_user_id:
            raise InitDataError("init_data_user_mismatch")

        user = await self.session.get(User, attempt.user_id)
        if user is None:
            raise InitDataError("attempt_owner_missing")
        if user.telegram_id != init_user.id:
            raise InitDataError("init_data_user_mismatch")

        task = (
            await self.session.execute(select(Task).where(Task.id == attempt.task_id))
        ).scalar_one_or_none()
        if task is None or task.task_type is not TaskType.WEB_APP:
            raise InitDataError("attempt_is_not_web_app")
        if task_id is not None and task.id != task_id:
            raise InitDataError("init_data_task_mismatch")
        if task.verifier_mode is not VerifierMode.WEB_APP:
            raise InitDataError("web_app_not_automatic")

        state = web_app_state(attempt.verifier_payload)
        stored_nonce = state.get("nonce")
        if not isinstance(stored_nonce, str) or not hmac.compare_digest(stored_nonce, raw_nonce):
            raise WebAppNonceError("web_app_nonce_mismatch")

        if attempt.status is AttemptStatus.SETTLED:
            settlement = await SettlementService(self.session, clock=self.clock).settle_attempt(
                attempt.id,
                user_id=user.id,
                verifier_result={
                    "result": "pass",
                    "method": "web_app_init_data",
                    "auth_date": init_user.auth_date,
                    "replayed": True,
                },
            )
            return WebAppConfirmationResult(attempt.id, task.id, settlement, user.id)
        if attempt.status is AttemptStatus.EXPIRED:
            return WebAppConfirmationResult(
                attempt.id,
                task.id,
                _expired_outcome(attempt),
                user.id,
            )
        if attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            raise AttemptNotActiveError(f"attempt is {attempt.status.value}")

        if state.get("used_at"):
            raise WebAppNonceError("web_app_nonce_replayed")
        issued_at_epoch = state.get("issued_at_epoch")
        try:
            issued = int(issued_at_epoch)
        except (TypeError, ValueError) as exc:
            raise WebAppNonceError("web_app_nonce_invalid") from exc
        now_epoch = int(current.timestamp())
        if issued > now_epoch + WEB_APP_AUTH_MAX_FUTURE_SKEW_SECONDS:
            raise WebAppNonceError("web_app_nonce_invalid")
        if now_epoch - issued > self.nonce_ttl_seconds:
            raise WebAppNonceError("web_app_nonce_expired")

        if attempt.expires_at <= current:
            released = await SettlementService(self.session, clock=self.clock).release_attempt(
                attempt.id,
                status=AttemptStatus.EXPIRED,
                failure_code="expired",
                user_id=user.id,
            )
            return WebAppConfirmationResult(
                attempt.id,
                task.id,
                _as_outcome(released),
                user.id,
            )

        updated_state = dict(state)
        updated_state["used_at"] = current.isoformat()
        updated_state["used_by_telegram_id"] = init_user.id
        payload = dict(attempt.verifier_payload or {})
        payload["web_app"] = updated_state
        attempt.verifier_payload = payload
        await self.session.flush()

        settlement = await SettlementService(self.session, clock=self.clock).settle_attempt(
            attempt.id,
            user_id=user.id,
            verifier_result={
                "result": "pass",
                "method": "web_app_init_data",
                "task_id": task.id,
                "auth_date": init_user.auth_date,
                "identity_verified": True,
                # initData proves the Telegram account and payload integrity.
                # It is not, by itself, proof of an arbitrary business action.
                "business_action_attested": False,
                "nonce_consumed": True,
            },
        )
        return WebAppConfirmationResult(attempt.id, task.id, settlement, user.id)

    async def _lock_attempt(self, attempt_id: int) -> TaskAttempt | None:
        return (
            await self.session.execute(
                select(TaskAttempt)
                .where(TaskAttempt.id == attempt_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()


def _expired_outcome(attempt: TaskAttempt) -> SettlementOutcome:
    return SettlementOutcome(
        attempt_id=attempt.id,
        status=attempt.status.value,
        completion_id=None,
        reward_points=0,
        platform_fee_points=0,
        fee_rate_bps=attempt.fee_rate_bps,
        fee_waiver_id=None,
        duplicate=False,
        expired=True,
        released=False,
    )


def _as_outcome(release: ReleaseOutcome) -> SettlementOutcome:
    return SettlementOutcome(
        attempt_id=release.attempt_id,
        status=release.status,
        completion_id=None,
        reward_points=0,
        platform_fee_points=0,
        fee_rate_bps=0,
        fee_waiver_id=None,
        duplicate=False,
        expired=release.status == AttemptStatus.EXPIRED.value,
        released=release.released,
    )


__all__ = [
    "InitDataError",
    "TelegramWebAppUser",
    "WebAppConfirmationResult",
    "WebAppNonceError",
    "WebAppService",
    "encode_web_app_nonce",
    "new_web_app_nonce",
    "parse_init_data",
    "parse_web_app_nonce",
    "validate_init_data",
    "web_app_state",
]
