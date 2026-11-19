"""Real-PostgreSQL Phase 3 tests: registration, locale persistence, profile, concurrency."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import fund_from_clearing
from pr_point.application.users import (
    InvalidLocaleError,
    StartPayload,
    TelegramIdentity,
    UserService,
)
from pr_point.domain.enums import LocaleSource, WalletAccountType, WalletOwnerType
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.unit_of_work import UnitOfWork


def identity(
    telegram_id: int = 9001,
    *,
    username: str | None = "alice",
    language_code: str | None = "ru",
) -> TelegramIdentity:
    return TelegramIdentity(
        telegram_id=telegram_id,
        username=username,
        first_name="Alice",
        last_name="Example",
        language_code=language_code,
    )


async def _count_users(session_factory: async_sessionmaker) -> int:
    async with session_factory() as session:
        return (await session.execute(text("SELECT count(*) FROM users"))).scalar_one()


async def test_start_registers_telegram_identity(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity())

    assert user.telegram_id == 9001
    assert user.username == "alice"
    assert user.first_name == "Alice"
    assert user.locale == "ru"
    assert user.locale_source is LocaleSource.TELEGRAM
    assert user.referral_code
    assert await _count_users(session_factory) == 1


async def test_repeated_start_is_idempotent(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        first = await UserService(uow.session).register(identity(username="old"))
        first_id = first.id

    async with UnitOfWork(session_factory) as uow:
        second = await UserService(uow.session).register(identity(username="new"))

    assert second.id == first_id
    assert second.username == "new"
    assert await _count_users(session_factory) == 1


@pytest.mark.parametrize(
    ("language_code", "expected_locale", "expected_source"),
    [
        ("ru", "ru", LocaleSource.TELEGRAM),
        ("en", "en", LocaleSource.TELEGRAM),
        ("en-US", "en", LocaleSource.TELEGRAM),
        ("de", "ru", LocaleSource.FALLBACK),
        (None, "ru", LocaleSource.FALLBACK),
    ],
)
async def test_first_registration_locale(
    clean_db: None,
    session_factory: async_sessionmaker,
    language_code: str | None,
    expected_locale: str,
    expected_source: LocaleSource,
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(language_code=language_code))

    assert user.locale == expected_locale
    assert user.locale_source is expected_source


async def test_saved_locale_is_not_overwritten_by_telegram_change(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(language_code="en"))
        await UserService(uow.session).set_locale(user.id, "ru")

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(language_code="en"))

    assert user.locale == "ru"
    assert user.locale_source is LocaleSource.MANUAL


async def test_set_locale_persists_manual_choice(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(language_code="ru"))
        await UserService(uow.session).set_locale(user.id, "en")

    async with session_factory() as session:
        stored = await session.get(User, user.id)

    assert stored is not None
    assert stored.locale == "en"
    assert stored.locale_source is LocaleSource.MANUAL


async def test_unsupported_locale_is_rejected(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity())
        with pytest.raises(InvalidLocaleError):
            await UserService(uow.session).set_locale(user.id, "de")


async def test_referral_binds_only_on_first_registration(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        referrer = await UserService(uow.session).register(identity(1001))
        referrer_code = referrer.referral_code

    async with UnitOfWork(session_factory) as uow:
        referred = await UserService(uow.session).register(
            identity(1002),
            payload=StartPayload(kind="referral", value=referrer_code),
        )
        bound_id = referred.referred_by_user_id
        bound_at = referred.referral_bound_at

    assert bound_id == referrer.id
    assert bound_at is not None

    async with UnitOfWork(session_factory) as uow:
        again = await UserService(uow.session).register(
            identity(1002),
            payload=StartPayload(kind="referral", value="someone-else"),
        )

    assert again.referred_by_user_id == referrer.id


async def test_self_referral_is_never_bound(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(1101))
        own_code = user.referral_code

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(
            identity(1101),
            payload=StartPayload(kind="referral", value=own_code),
        )

    assert user.referred_by_user_id is None


async def test_cheque_payload_registers_without_claiming(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(
            identity(1201),
            payload=StartPayload(kind="cheque", value="abc123"),
        )

    async with session_factory() as session:
        accounts = (
            await session.execute(text("SELECT count(*) FROM wallet_accounts WHERE owner_id > 0"))
        ).scalar_one()

    assert user.referred_by_user_id is None
    assert accounts == 0


async def test_profile_reads_persisted_values_only(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(identity(username="before"))
        user_id = user.id

    async with UnitOfWork(session_factory) as uow:
        stored = await uow.session.get(User, user_id)
        stored.username = "after"
        stored.completed_tasks_count = 10
        ledger = WalletLedgerService(uow.session)
        account = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        await fund_from_clearing(uow.session, account.id, 55, key="test_profile_funding")

    async with session_factory() as session:
        profile = await UserService(session).get_profile(user_id)

    assert profile.username == "after"
    assert profile.balance == 55
    assert profile.completed_tasks_count == 10
    assert profile.level_code == "bronze"
    assert profile.next_level_code == "silver"
    assert profile.next_level_threshold == 50


async def test_concurrent_start_creates_one_user(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    barrier = asyncio.Barrier(2)

    async def start() -> int:
        async with UnitOfWork(session_factory) as uow:
            await barrier.wait()
            user = await UserService(uow.session).register(identity(1301))
            return user.id

    ids = await asyncio.gather(start(), start())

    assert ids[0] == ids[1]
    assert await _count_users(session_factory) == 1


async def test_concurrent_start_binds_referral_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        referrer = await UserService(uow.session).register(identity(1401))
        code = referrer.referral_code
        referrer_id = referrer.id

    barrier = asyncio.Barrier(2)

    async def start() -> int | None:
        async with UnitOfWork(session_factory) as uow:
            await barrier.wait()
            user = await UserService(uow.session).register(
                identity(1402),
                payload=StartPayload(kind="referral", value=code),
            )
            return user.referred_by_user_id

    bound = await asyncio.gather(start(), start())

    async with session_factory() as session:
        stored = (await session.execute(select(User).where(User.telegram_id == 1402))).scalar_one()
        rows = (await session.execute(text("SELECT count(*) FROM users"))).scalar_one()

    assert rows == 2
    assert bound == [referrer_id, referrer_id]
    assert stored.referred_by_user_id == referrer_id
