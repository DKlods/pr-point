"""User registration, locale persistence, and the account profile read model."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.core.locales import normalize_locale
from pr_point.domain.enums import LocaleSource, WalletAccountType, WalletOwnerType
from pr_point.infrastructure.db.models.identity import Level, User
from pr_point.infrastructure.db.models.wallet import WalletAccount

START_PAYLOAD_MAX_LENGTH = 64
REFERRAL_CODE_MAX_LENGTH = 32
_OPAQUE_CODE = re.compile(r"^[A-Za-z0-9_-]+$")


class RegistrationError(ValueError):
    """Registration input is structurally invalid."""


class InvalidLocaleError(ValueError):
    """A locale outside the supported set was requested."""


@dataclass(frozen=True, slots=True)
class StartPayload:
    kind: Literal["none", "referral", "cheque", "invalid"]
    value: str | None = None
    # Newer cheque links carry a non-secret key-version hint so a missing
    # historical key fails as an explicit operational error. Legacy
    # ``cheque_<code>`` links have no hint and still work.
    key_version: int | None = None


def parse_start_payload(raw: str | None) -> StartPayload:
    """Parse a bounded Telegram deep-link payload without executing any flow."""
    if raw is None or raw == "":
        return StartPayload(kind="none")
    if len(raw) > START_PAYLOAD_MAX_LENGTH:
        return StartPayload(kind="invalid")

    prefix, separator, value = raw.partition("_")
    if not separator or not value or not _OPAQUE_CODE.fullmatch(value):
        return StartPayload(kind="invalid")
    if prefix == "ref" and len(value) <= REFERRAL_CODE_MAX_LENGTH:
        return StartPayload(kind="referral", value=value)
    if prefix == "cheque":
        if len(value) > START_PAYLOAD_MAX_LENGTH - len("cheque_"):
            return StartPayload(kind="invalid")
        version_text, version_separator, code = value.partition("_")
        if version_separator:
            if not version_text.isdigit() or not code:
                return StartPayload(kind="invalid")
            version = int(version_text)
            if not 1 <= version <= 65535:
                return StartPayload(kind="invalid")
            return StartPayload(kind="cheque", value=code, key_version=version)
        return StartPayload(kind="cheque", value=value)
    return StartPayload(kind="invalid")


@dataclass(frozen=True, slots=True)
class TelegramIdentity:
    telegram_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    language_code: str | None = None
    is_premium: bool = False


@dataclass(frozen=True, slots=True)
class ProfileView:
    user_id: int
    telegram_id: int
    username: str | None
    first_name: str | None
    last_name: str | None
    locale: str
    is_premium: bool
    balance: int
    completed_tasks_count: int
    level_code: str | None
    level_threshold: int | None
    next_level_code: str | None
    next_level_threshold: int | None


def _generate_referral_code() -> str:
    return secrets.token_hex(8)


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        return (
            await self.session.execute(select(User).where(User.telegram_id == telegram_id))
        ).scalar_one_or_none()

    async def register(
        self,
        identity: TelegramIdentity,
        *,
        payload: StartPayload | None = None,
    ) -> User:
        """Create a user once and refresh profile fields on later starts.

        Locale is written only on first registration. A later Telegram language
        change never overwrites a saved locale (L10N-03).
        """
        if identity.telegram_id <= 0:
            raise RegistrationError("telegram_id must be positive")

        now = datetime.now(UTC)
        primary_language = (
            (identity.language_code or "").replace("_", "-").split("-")[0].strip().lower()
        )
        if primary_language in {"ru", "en"}:
            initial_locale = primary_language
            initial_source = LocaleSource.TELEGRAM
        else:
            initial_locale = normalize_locale(identity.language_code)
            initial_source = LocaleSource.FALLBACK

        inserted_id = (
            await self.session.execute(
                pg_insert(User)
                .values(
                    telegram_id=identity.telegram_id,
                    username=identity.username,
                    first_name=identity.first_name,
                    last_name=identity.last_name,
                    locale=initial_locale,
                    locale_source=initial_source,
                    is_premium=identity.is_premium,
                    referral_code=_generate_referral_code(),
                    last_seen_at=now,
                )
                .on_conflict_do_nothing(index_elements=["telegram_id"])
                .returning(User.id)
            )
        ).scalar_one_or_none()

        if inserted_id is None:
            user = (
                await self.session.execute(
                    select(User)
                    .where(User.telegram_id == identity.telegram_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            user.username = identity.username
            user.first_name = identity.first_name
            user.last_name = identity.last_name
            user.is_premium = identity.is_premium
            user.last_seen_at = now
            await self.session.flush()
            return user

        user = await self.session.get(User, inserted_id)
        assert user is not None

        if payload is not None and payload.kind == "referral" and payload.value:
            referrer_id = (
                await self.session.execute(
                    select(User.id).where(User.referral_code == payload.value)
                )
            ).scalar_one_or_none()
            if referrer_id is not None and referrer_id != user.id:
                user.referred_by_user_id = referrer_id
                user.referral_bound_at = now
        await self.session.flush()
        return user

    async def set_locale(self, user_id: int, locale: str) -> User:
        if locale not in {"ru", "en"}:
            raise InvalidLocaleError(f"unsupported locale: {locale}")
        user = await self.session.get(User, user_id)
        if user is None:
            raise RegistrationError(f"user {user_id} does not exist")
        user.locale = locale
        user.locale_source = LocaleSource.MANUAL
        await self.session.flush()
        return user

    async def get_profile(self, user_id: int) -> ProfileView:
        user = await self.session.get(User, user_id)
        if user is None:
            raise RegistrationError(f"user {user_id} does not exist")

        balance = (
            await self.session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == WalletOwnerType.USER,
                    WalletAccount.owner_id == user.id,
                    WalletAccount.account_type == WalletAccountType.USER_AVAILABLE,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one_or_none()
        level = (
            await self.session.execute(
                select(Level)
                .where(
                    Level.is_active.is_(True),
                    Level.threshold_completed_tasks <= user.completed_tasks_count,
                )
                .order_by(Level.threshold_completed_tasks.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        next_level = (
            await self.session.execute(
                select(Level)
                .where(
                    Level.is_active.is_(True),
                    Level.threshold_completed_tasks > user.completed_tasks_count,
                )
                .order_by(Level.threshold_completed_tasks.asc())
                .limit(1)
            )
        ).scalar_one_or_none()

        return ProfileView(
            user_id=user.id,
            telegram_id=user.telegram_id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
            locale=user.locale,
            is_premium=user.is_premium,
            balance=balance or 0,
            completed_tasks_count=user.completed_tasks_count,
            level_code=level.code if level else None,
            level_threshold=level.threshold_completed_tasks if level else None,
            next_level_code=next_level.code if next_level else None,
            next_level_threshold=next_level.threshold_completed_tasks if next_level else None,
        )
