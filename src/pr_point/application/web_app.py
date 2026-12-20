"""Telegram Mini App ``initData`` validation for ``web_app`` tasks.

The validator follows Telegram's documented HMAC-SHA256 scheme:

    secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token)
    expected    = HMAC_SHA256(key=secret_key, msg=data_check_string)

Only ``hash`` is excluded from ``data_check_string``. The comparison is
constant time. ``auth_date`` is bounded against the authoritative PostgreSQL
clock, not a client timestamp.

A valid ``initData`` proves Telegram identity and payload integrity. It does not
by itself prove that an arbitrary external business action happened, so it can
never settle an attempt. Automatic settlement additionally requires a
server-to-server completion attestation signed with
``WEB_APP_ATTESTATION_SECRET``. The attestation is bound to the attempt, task,
Telegram user, nonce, result, issue/expiry window, and a unique event id. A Mini
App client can forward it, but cannot mint it. Without the secret, automatic
confirmation fails closed; external Mini Apps use the declared manual review
flow instead.
"""

from __future__ import annotations

import base64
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
    MAX_WEB_APP_ATTESTATION_LENGTH,
    WEB_APP_ATTESTATION_MAX_FUTURE_SKEW_SECONDS,
    WEB_APP_ATTESTATION_TTL_SECONDS,
    WEB_APP_AUTH_MAX_AGE_SECONDS,
    WEB_APP_AUTH_MAX_FUTURE_SKEW_SECONDS,
    WEB_APP_NONCE_TTL_SECONDS,
)
from pr_point.infrastructure.db.models.campaign import Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt

NONCE_PREFIX = "wa1"
ATTESTATION_PREFIX = "wa1a"
ATTESTATION_CONTEXT = "web_app_attestation:v1"
MAX_INIT_DATA_LENGTH = 16_384
ATTESTATION_RESULT_COMPLETED = "completed"


class InitDataError(EarnError):
    code = "web_app_init_data_invalid"

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class WebAppNonceError(EarnError):
    code = "web_app_nonce_invalid"


class WebAppAttestationError(EarnError):
    """A trusted server-side completion attestation is missing or invalid."""

    code = "web_app_attestation_invalid"

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class WebAppAttestation:
    attempt_id: int
    task_id: int
    telegram_user_id: int
    nonce: str
    result: str
    event_id: str
    issued_at: int
    expires_at: int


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


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _attestation_signature(secret: str, payload_b64: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{ATTESTATION_CONTEXT}:{payload_b64}".encode(),
        hashlib.sha256,
    ).hexdigest()


def create_web_app_attestation(
    secret: str | None,
    *,
    attempt_id: int,
    task_id: int,
    telegram_user_id: int,
    nonce: str,
    event_id: str,
    issued_at: datetime,
    expires_at: datetime,
    result: str = ATTESTATION_RESULT_COMPLETED,
) -> str:
    """Build a completion attestation for the trusted server-side integrator.

    This helper is called by the integration that actually observed the
    business action. It must never run inside the Mini App client.
    """
    if not secret:
        raise WebAppAttestationError("web_app_attestation_not_configured")
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=UTC)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    payload = {
        "attempt_id": attempt_id,
        "task_id": task_id,
        "telegram_user_id": telegram_user_id,
        "nonce": nonce,
        "result": result,
        "event_id": event_id,
        "issued_at": int(issued_at.timestamp()),
        "expires_at": int(expires_at.timestamp()),
    }
    payload_b64 = _b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
            "utf-8"
        )
    )
    signature = _attestation_signature(secret, payload_b64)
    return f"{ATTESTATION_PREFIX}.{payload_b64}.{signature}"


def _int_field(payload: dict[str, object], name: str) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebAppAttestationError("web_app_attestation_malformed")
    return value


def _str_field(payload: dict[str, object], name: str, *, max_length: int) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise WebAppAttestationError("web_app_attestation_malformed")
    return value


def decode_web_app_attestation(token: str | None, *, secret: str | None) -> WebAppAttestation:
    """Authenticate and decode an attestation without trusting any claim yet."""
    if not secret:
        raise WebAppAttestationError("web_app_attestation_not_configured")
    if not token or not isinstance(token, str):
        raise WebAppAttestationError("web_app_attestation_missing")
    if len(token) > MAX_WEB_APP_ATTESTATION_LENGTH:
        raise WebAppAttestationError("web_app_attestation_malformed")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != ATTESTATION_PREFIX:
        raise WebAppAttestationError("web_app_attestation_malformed")
    payload_b64, supplied_signature = parts[1], parts[2]
    if not payload_b64 or not supplied_signature or not supplied_signature.isascii():
        raise WebAppAttestationError("web_app_attestation_malformed")
    expected_signature = _attestation_signature(secret, payload_b64)
    if not hmac.compare_digest(expected_signature, supplied_signature):
        raise WebAppAttestationError("web_app_attestation_signature_invalid")
    try:
        decoded = _b64decode(payload_b64)
        payload = json.loads(decoded)
    except (ValueError, UnicodeDecodeError) as exc:
        raise WebAppAttestationError("web_app_attestation_malformed") from exc
    if not isinstance(payload, dict):
        raise WebAppAttestationError("web_app_attestation_malformed")
    return WebAppAttestation(
        attempt_id=_int_field(payload, "attempt_id"),
        task_id=_int_field(payload, "task_id"),
        telegram_user_id=_int_field(payload, "telegram_user_id"),
        nonce=_str_field(payload, "nonce", max_length=128),
        result=_str_field(payload, "result", max_length=32),
        event_id=_str_field(payload, "event_id", max_length=128),
        issued_at=_int_field(payload, "issued_at"),
        expires_at=_int_field(payload, "expires_at"),
    )


def verify_web_app_attestation(
    token: str | None,
    *,
    secret: str | None,
    now: datetime,
    attempt_id: int,
    task_id: int,
    telegram_user_id: int,
    nonce: str,
    max_ttl_seconds: int = WEB_APP_ATTESTATION_TTL_SECONDS,
    future_skew_seconds: int = WEB_APP_ATTESTATION_MAX_FUTURE_SKEW_SECONDS,
) -> WebAppAttestation:
    """Authenticate an attestation and bind it to the exact attempt context."""
    claims = decode_web_app_attestation(token, secret=secret)
    moment = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    now_epoch = int(moment.timestamp())
    if claims.expires_at <= claims.issued_at:
        raise WebAppAttestationError("web_app_attestation_malformed")
    if claims.expires_at - claims.issued_at > max_ttl_seconds:
        raise WebAppAttestationError("web_app_attestation_ttl_invalid")
    if claims.issued_at > now_epoch + future_skew_seconds:
        raise WebAppAttestationError("web_app_attestation_from_future")
    if claims.expires_at <= now_epoch:
        raise WebAppAttestationError("web_app_attestation_expired")
    if claims.result != ATTESTATION_RESULT_COMPLETED:
        raise WebAppAttestationError("web_app_attestation_result_invalid")
    if claims.attempt_id != attempt_id:
        raise WebAppAttestationError("web_app_attestation_attempt_mismatch")
    if claims.task_id != task_id:
        raise WebAppAttestationError("web_app_attestation_task_mismatch")
    if claims.telegram_user_id != telegram_user_id:
        raise WebAppAttestationError("web_app_attestation_user_mismatch")
    if not hmac.compare_digest(claims.nonce.encode("utf-8"), nonce.encode("utf-8")):
        raise WebAppAttestationError("web_app_attestation_nonce_mismatch")
    return claims


class WebAppService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        bot_token: str | None,
        clock: Clock | None = None,
        auth_max_age_seconds: int = WEB_APP_AUTH_MAX_AGE_SECONDS,
        nonce_ttl_seconds: int = WEB_APP_NONCE_TTL_SECONDS,
        attestation_secret: str | None = None,
        attestation_ttl_seconds: int = WEB_APP_ATTESTATION_TTL_SECONDS,
    ) -> None:
        self.session = session
        self.bot_token = bot_token
        self.clock = clock or DatabaseClock()
        self.auth_max_age_seconds = auth_max_age_seconds
        self.nonce_ttl_seconds = nonce_ttl_seconds
        self.attestation_secret = attestation_secret
        self.attestation_ttl_seconds = attestation_ttl_seconds

    async def confirm(
        self,
        *,
        init_data: str,
        nonce: str,
        attestation: str | None = None,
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
        if not isinstance(stored_nonce, str) or not hmac.compare_digest(
            stored_nonce.encode("utf-8"), raw_nonce.encode("utf-8")
        ):
            raise WebAppNonceError("web_app_nonce_mismatch")

        # initData only proves identity and integrity. Every successful response
        # requires a trusted server-side integrator to attest that the exact
        # business action for this attempt completed. The attestation is checked
        # before any nonce consumption, status branch, or settlement.
        claims = verify_web_app_attestation(
            attestation,
            secret=self.attestation_secret,
            now=current,
            attempt_id=attempt.id,
            task_id=task.id,
            telegram_user_id=init_user.id,
            nonce=raw_nonce,
            max_ttl_seconds=self.attestation_ttl_seconds,
        )

        if attempt.status is AttemptStatus.SETTLED:
            settlement = await SettlementService(self.session, clock=self.clock).settle_attempt(
                attempt.id,
                user_id=user.id,
                verifier_result={
                    "result": "pass",
                    "method": "web_app_replay",
                    "auth_date": init_user.auth_date,
                    "replayed": True,
                    "business_action_attested": True,
                    "attestation_event_id": claims.event_id,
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
        updated_state["attestation_event_id"] = claims.event_id
        updated_state["attestation_issued_at"] = claims.issued_at
        updated_state["attestation_expires_at"] = claims.expires_at
        payload = dict(attempt.verifier_payload or {})
        payload["web_app"] = updated_state
        attempt.verifier_payload = payload
        await self.session.flush()

        settlement = await SettlementService(self.session, clock=self.clock).settle_attempt(
            attempt.id,
            user_id=user.id,
            verifier_result={
                "result": "pass",
                "method": "web_app_trusted_attestation",
                "task_id": task.id,
                "auth_date": init_user.auth_date,
                "identity_verified": True,
                "business_action_attested": True,
                "attestation_event_id": claims.event_id,
                "attestation_issued_at": claims.issued_at,
                "attestation_expires_at": claims.expires_at,
                "nonce_consumed": True,
            },
        )
        return WebAppConfirmationResult(attempt.id, task.id, settlement, user.id)

    async def _lock_attempt(self, attempt_id: int) -> TaskAttempt | None:
        """Lock the attempt in the documented global lock order.

        The helper locks the performer ``User`` before the source/auto/campaign/
        task/attempt tiers, so nonce validation and ``verifier_payload`` mutation
        never invert the order later used by settlement or release.
        """
        _user, attempt, _task, _campaign, _auto = await SettlementService(
            self.session, clock=self.clock
        ).lock_attempt_context(attempt_id)
        return attempt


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
    "ATTESTATION_RESULT_COMPLETED",
    "InitDataError",
    "TelegramWebAppUser",
    "WebAppAttestation",
    "WebAppAttestationError",
    "WebAppConfirmationResult",
    "WebAppNonceError",
    "WebAppService",
    "create_web_app_attestation",
    "decode_web_app_attestation",
    "encode_web_app_nonce",
    "new_web_app_nonce",
    "parse_init_data",
    "parse_web_app_nonce",
    "validate_init_data",
    "verify_web_app_attestation",
    "web_app_state",
]
