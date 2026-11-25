"""Phase 5 timed view-post tests.

Unit tests do not touch the network. PostgreSQL tests use the real test
database and real ledger rows. Telegram is mocked in the handler tests; no
live Telegram API calls are made.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text

from db_helpers import FixedClock, make_campaign_task, make_user
from pr_point.application.earn import (
    AttemptNotFoundError,
    AttemptNotOwnedError,
    EarnService,
    HideBlockedError,
    TaskNotAvailableError,
    post_message_id,
    safe_post_url,
)
from pr_point.application.settlement import SettlementError, SettlementService
from pr_point.application.view_post import (
    ViewCallbackStaleError,
    ViewGateError,
    ViewNotReadyError,
    ViewPostService,
    ViewTokenError,
    callback_is_fresh,
    confirmation_state,
)
from pr_point.bot.callbacks import (
    MAX_CALLBACK_FUTURE_SKEW_SECONDS,
    STALE_CALLBACK_SECONDS,
    ViewConfirmCallback,
    is_valid_view_confirm,
    task_action_callback,
    view_confirm_callback,
)
from pr_point.bot.handlers.earn import handle_task_action, handle_view_confirm
from pr_point.core.config import Settings
from pr_point.core.security import view_confirm_token
from pr_point.domain.enums import (
    AttemptStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    UserHiddenTask,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import DisabledRateLimiter, RateLimitResult

TEST_SECRET = "test-view-confirm-secret-0123456789abcdef"
# Freshness is now enforced inside the service, so the shared token issue time
# must be close to the test run rather than an arbitrary fixed epoch.
TEST_ISSUED = int(datetime.now(UTC).timestamp())


def test_public_post_urls_only() -> None:
    valid = [
        "https://t.me/example/123",
        "https://t.me/example/123/",
        "https://telegram.me/example/123",
        "https://www.t.me/example/123?single",
    ]
    for value in valid:
        assert safe_post_url(value) == value
    invalid = [
        "https://t.me/+AbCdEf",
        "https://t.me/joinchat/AbCdEf",
        "https://t.me/c/123456/78",
        "https://t.me/example/123#fragment",
        "https://t.me/example/123?invite=1",
        "https://example.com/example/123",
        "http://t.me/example/0",
        "https://t.me/example",
        "https://t.me/example/123 extra",
        "https://t.me/ab/123",
        "https://user:pass@t.me/example/123",
        "https://t.me:8080/example/123",
        "https://t.me/example/123:8080",
        "javascript:alert(1)",
        None,
    ]
    for value in invalid:
        assert safe_post_url(value) is None, value
    assert post_message_id("https://t.me/example/123") == 123
    assert post_message_id("https://t.me/+secret") is None


def test_view_confirm_token_is_hmac_bound_and_short() -> None:
    nonce = "8f14e45fceea167a5a36dedd4bea2543"
    token = view_confirm_token(
        TEST_SECRET, attempt_id=42, user_id=7, nonce=nonce, issued=TEST_ISSUED
    )
    assert len(token) == 16
    assert token == view_confirm_token(
        TEST_SECRET, attempt_id=42, user_id=7, nonce=nonce, issued=TEST_ISSUED
    )
    assert token != view_confirm_token(
        TEST_SECRET, attempt_id=43, user_id=7, nonce=nonce, issued=TEST_ISSUED
    )
    assert token != view_confirm_token(
        TEST_SECRET, attempt_id=42, user_id=8, nonce=nonce, issued=TEST_ISSUED
    )
    assert token != view_confirm_token(
        TEST_SECRET, attempt_id=42, user_id=7, nonce=nonce, issued=TEST_ISSUED + 1
    )
    with pytest.raises(ValueError):
        view_confirm_token("", attempt_id=42, user_id=7, nonce=nonce, issued=TEST_ISSUED)


def test_confirmation_state_uses_server_time_only() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    attempt = SimpleNamespace(
        started_at=now,
        confirm_after=now + timedelta(seconds=10),
        expires_at=now + timedelta(minutes=5),
    )
    early = confirmation_state(attempt, now=now + timedelta(seconds=3))
    assert not early.ready and not early.expired
    assert early.remaining_seconds == 7

    ready = confirmation_state(attempt, now=now + timedelta(seconds=10))
    assert ready.ready and not ready.expired

    expired = confirmation_state(attempt, now=now + timedelta(minutes=6))
    assert expired.expired and not expired.ready


def test_view_callback_is_fresh_and_short() -> None:
    now = int(time.time())
    token = view_confirm_token(TEST_SECRET, attempt_id=42, user_id=7, nonce="a" * 32, issued=now)
    callback = view_confirm_callback(42, token, page=2, issued=now)
    packed = callback.pack()
    assert len(packed) <= 64
    assert is_valid_view_confirm(callback, now)
    assert not is_valid_view_confirm(
        view_confirm_callback(
            42,
            token,
            page=2,
            issued=now - STALE_CALLBACK_SECONDS - 1,
        ),
        now,
    )
    assert ViewConfirmCallback.unpack(packed).page == 2
    with pytest.raises(ValueError):
        view_confirm_callback(42, "zz" * 8, page=1)


def test_callback_freshness_boundaries() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    epoch = int(now.timestamp())
    assert callback_is_fresh(issued=epoch, now=now)
    assert callback_is_fresh(issued=epoch - STALE_CALLBACK_SECONDS, now=now)
    assert callback_is_fresh(issued=epoch + MAX_CALLBACK_FUTURE_SKEW_SECONDS, now=now)
    assert not callback_is_fresh(issued=epoch - STALE_CALLBACK_SECONDS - 1, now=now)
    assert not callback_is_fresh(issued=epoch + MAX_CALLBACK_FUTURE_SKEW_SECONDS + 1, now=now)


def test_view_callback_respects_telegram_payload_limit_for_large_ids() -> None:
    token = "a" * 16
    callback = view_confirm_callback(
        2**63 - 1,
        token,
        page=999,
        issued=9_999_999_999,
    )
    assert len(callback.pack()) <= 64


async def _start_view(
    session_factory,
    user_id: int,
    task_id: int,
    *,
    delay: int = 10,
    ttl_minutes: int = 60,
    clock=None,
):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(
            uow.session,
            view_confirm_delay_seconds=delay,
            view_confirm_secret=TEST_SECRET,
            clock=clock,
        ).create_attempt(user_id, task_id, ttl_minutes=ttl_minutes)


async def _confirm(
    session_factory,
    *,
    user_id: int,
    attempt_id: int,
    token: str,
    clock=None,
    issued: int = TEST_ISSUED,
):
    async with UnitOfWork(session_factory) as uow:
        return await ViewPostService(
            uow.session,
            confirm_secret=TEST_SECRET,
            clock=clock,
        ).confirm(
            user_id=user_id,
            attempt_id=attempt_id,
            token=token,
            issued=issued,
        )


async def _attempt_token(session_factory, attempt_id: int, *, issued: int = TEST_ISSUED) -> str:
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, attempt_id)
        assert attempt is not None
        return view_confirm_token(
            TEST_SECRET,
            attempt_id=attempt.id,
            user_id=attempt.user_id,
            nonce=attempt.nonce,
            issued=issued,
        )


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def _ledger_count(session_factory, operation_type: str) -> int:
    async with session_factory() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(text("ledger_transactions"))
                .where(text("operation_type = :operation_type")),
                {"operation_type": operation_type},
            )
        ).scalar_one()


async def _balance(session_factory, *, owner_type, owner_id, account_type) -> int:
    async with session_factory() as session:
        return (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == owner_type,
                    WalletAccount.owner_id == owner_id,
                    WalletAccount.account_type == account_type,
                )
            )
        ).scalar_one()


async def test_view_listing_start_and_hide_guard(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20001)
        worker = await make_user(session, 20002)
        valid_campaign, valid_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            max_completions=2,
            retention_days=3,
            verifier_config={"confirm_delay_seconds": 7},
            title="Read this post",
        )
        private_campaign, private_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            target_url="https://t.me/+privateInvite",
            message_id=1,
        )
        external_campaign, external_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            target_url="https://example.com/post/1",
            message_id=1,
        )
        untimed_campaign, untimed_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            message_id=2,
        )
        untimed_campaign.verification_mode = VerifierMode.AUTOMATIC
        untimed_task.verifier_mode = VerifierMode.AUTOMATIC
        valid_campaign_id = valid_campaign.id
        valid_task_id = valid_task.id
        private_task_id = private_task.id
        external_task_id = external_task.id
        untimed_task_id = untimed_task.id
        worker_id = worker.id
        await session.commit()

    assert private_campaign.id and external_campaign.id
    async with session_factory() as session:
        service = EarnService(
            session,
            view_confirm_delay_seconds=10,
            view_confirm_secret=TEST_SECRET,
        )
        page = await service.list_page(worker_id, "view_post")
        counts = await service.counts(worker_id)
    assert counts.view_post == 1
    assert page.total == 1
    assert {card.task_id for card in page.items} == {valid_task_id}
    card = page.items[0]
    assert card.view_delay_seconds == 7
    assert card.target_url == "https://t.me/test_channel/123"
    assert card.retention_days == 3

    async with session_factory() as session:
        for task_id in (private_task_id, external_task_id, untimed_task_id):
            with pytest.raises(TaskNotAvailableError):
                await EarnService(session).preflight(worker_id, task_id)

    now = datetime.now(UTC)
    started = await _start_view(
        session_factory,
        worker_id,
        valid_task_id,
        delay=7,
        clock=FixedClock(now),
    )
    assert not started.already_active
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None
        assert attempt.confirm_after == now + timedelta(seconds=7)
        assert attempt.verifier_payload["method"] == "timed_confirmation"
        assert attempt.verifier_payload["required_delay_seconds"] == 7
        assert attempt.retention_until is None
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=valid_campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 100
    )

    repeated = await _start_view(
        session_factory,
        worker_id,
        valid_task_id,
        delay=7,
        clock=FixedClock(now),
    )
    assert repeated.already_active
    assert repeated.attempt_id == started.attempt_id
    assert await _count(session_factory, TaskAttempt) == 1

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(HideBlockedError):
            await EarnService(uow.session).hide_task(worker_id, valid_task_id)
    assert await _count(session_factory, UserHiddenTask) == 0


async def test_view_early_confirmation_preserves_attempt_then_settles_once(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20101)
        worker = await make_user(session, 20102)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            fee_bps=1000,
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=10, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, started.attempt_id)

    with pytest.raises(ViewNotReadyError) as early:
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=FixedClock(t0 + timedelta(seconds=4)),
        )
    assert early.value.remaining_seconds == 6
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None and attempt.status in {
            AttemptStatus.STARTED,
            AttemptStatus.WAITING,
        }
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )

    with pytest.raises(ViewTokenError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token="0" * 16,
            clock=FixedClock(t0 + timedelta(seconds=11)),
        )

    result = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        clock=FixedClock(t0 + timedelta(seconds=11)),
    )
    assert not result.settlement.duplicate
    assert result.settlement.reward_points == 90
    assert await _count(session_factory, TaskCompletion) == 1
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.USER,
            owner_id=worker_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        == 90
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.SYSTEM,
            owner_id=0,
            account_type=WalletAccountType.PLATFORM_FEE_REVENUE,
        )
        == 10
    )
    async with session_factory() as session:
        completion = (
            await session.execute(
                select(TaskCompletion).where(TaskCompletion.attempt_id == started.attempt_id)
            )
        ).scalar_one()
        assert completion.verifier_result["method"] == "timed_confirmation"
        assert completion.verifier_result["required_delay_seconds"] == 10

    duplicate = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        clock=FixedClock(t0 + timedelta(seconds=12)),
    )
    assert duplicate.settlement.duplicate
    assert await _count(session_factory, TaskCompletion) == 1
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.USER,
            owner_id=worker_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        == 90
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )


async def test_view_settlement_guard_blocks_early_direct_settlement(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20201)
        worker = await make_user(session, 20202)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=10, clock=FixedClock(t0))
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SettlementError) as exc:
            await SettlementService(
                uow.session, clock=FixedClock(t0 + timedelta(seconds=3))
            ).settle_attempt(
                started.attempt_id,
                user_id=worker_id,
                verifier_result={"result": "pass"},
            )
    assert exc.value.code == "view_not_ready"
    assert await _count(session_factory, TaskCompletion) == 0


async def test_view_settlement_fails_closed_when_gate_is_missing(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20211)
        worker = await make_user(session, 20212)
        campaign, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=1, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, started.attempt_id)
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None
        attempt.confirm_after = None
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SettlementError) as exc:
            await SettlementService(
                uow.session, clock=FixedClock(t0 + timedelta(seconds=2))
            ).settle_attempt(
                started.attempt_id,
                user_id=worker_id,
                verifier_result={"result": "pass"},
            )
    assert exc.value.code == "view_gate_missing"

    with pytest.raises(ViewGateError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=FixedClock(t0 + timedelta(seconds=2)),
        )

    assert await _count(session_factory, TaskCompletion) == 0
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None and attempt.status is AttemptStatus.STARTED
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )


async def test_view_confirmation_rejects_modified_signature_and_wrong_attempt(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20221)
        worker = await make_user(session, 20222)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    first = await _start_view(session_factory, worker_id, task_id, delay=1, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, first.attempt_id)
    modified = token[:-1] + ("0" if token[-1] != "0" else "1")

    with pytest.raises(ViewTokenError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=first.attempt_id,
            token=modified,
            clock=FixedClock(t0 + timedelta(seconds=2)),
        )
    assert await _count(session_factory, TaskCompletion) == 0

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(ViewTokenError):
            await ViewPostService(uow.session, confirm_secret=None).confirm(
                user_id=worker_id,
                attempt_id=first.attempt_id,
                token=token,
                issued=TEST_ISSUED,
            )
    assert await _count(session_factory, TaskCompletion) == 0

    # Change the id the callback points at: no attempt exists under that id,
    # so the service fails closed rather than authenticating a foreign row.
    with pytest.raises(AttemptNotFoundError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=first.attempt_id + 1,
            token=token,
            clock=FixedClock(t0 + timedelta(seconds=2)),
        )


async def test_view_confirmation_rejects_wrong_user_and_malformed_token(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20241)
        worker = await make_user(session, 20242)
        other = await make_user(session, 20243)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        worker_id = worker.id
        other_id = other.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=1, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, started.attempt_id)
    ready = FixedClock(t0 + timedelta(seconds=2))

    with pytest.raises(AttemptNotOwnedError):
        await _confirm(
            session_factory,
            user_id=other_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=ready,
        )
    with pytest.raises(ViewTokenError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token="not-a-token",
            clock=ready,
        )
    with pytest.raises(ViewTokenError):
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=ready,
            issued=TEST_ISSUED + 1,
        )

    assert await _count(session_factory, TaskCompletion) == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )


async def test_view_confirmation_enforces_application_freshness_window(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20245)
        worker = await make_user(session, 20246)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            max_completions=3,
        )
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=1, clock=FixedClock(t0))
    ready = t0 + timedelta(seconds=2)
    ready_epoch = int(ready.timestamp())

    async def confirm_at(issued: int):
        token = await _attempt_token(session_factory, started.attempt_id, issued=issued)
        return await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=FixedClock(ready),
            issued=issued,
        )

    # Too old: rejected by the service even though the HMAC is valid.
    with pytest.raises(ViewCallbackStaleError):
        await confirm_at(ready_epoch - STALE_CALLBACK_SECONDS - 1)
    assert await _count(session_factory, TaskCompletion) == 0
    assert await _ledger_count(session_factory, "attempt_settle") == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )

    # Too far in the future: rejected before any status or money change.
    with pytest.raises(ViewCallbackStaleError):
        await confirm_at(ready_epoch + MAX_CALLBACK_FUTURE_SKEW_SECONDS + 1)
    assert await _count(session_factory, TaskCompletion) == 0
    assert await _ledger_count(session_factory, "attempt_settle") == 0

    async with session_factory() as session:
        stored = await session.get(TaskAttempt, started.attempt_id)
        assert stored is not None and stored.status is AttemptStatus.STARTED

    # Exactly 900 seconds old is still accepted and settles exactly once.
    oldest = await confirm_at(ready_epoch - STALE_CALLBACK_SECONDS)
    assert not oldest.settlement.duplicate
    assert oldest.settlement.reward_points == 90
    assert await _count(session_factory, TaskCompletion) == 1
    assert await _ledger_count(session_factory, "attempt_settle") == 1

    # Exactly 60 seconds ahead is accepted; the settled attempt returns a
    # duplicate result without posting a second transaction.
    newest = await confirm_at(ready_epoch + MAX_CALLBACK_FUTURE_SKEW_SECONDS)
    assert newest.settlement.duplicate
    assert await _count(session_factory, TaskCompletion) == 1
    assert await _ledger_count(session_factory, "attempt_settle") == 1


async def test_view_start_fails_closed_without_configured_secret(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20251)
        worker = await make_user(session, 20252)
        campaign, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        service = EarnService(
            uow.session,
            view_confirm_delay_seconds=10,
            view_confirm_secret=None,
        )
        with pytest.raises(TaskNotAvailableError):
            await service.preflight(worker_id, task_id)
        with pytest.raises(TaskNotAvailableError):
            await service.create_attempt(worker_id, task_id)

    assert await _count(session_factory, TaskAttempt) == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 300
    )
    async with session_factory() as session:
        card = await EarnService(
            session,
            view_confirm_delay_seconds=10,
            view_confirm_secret=None,
        ).get_card(worker_id, task_id)
    assert card.can_start is False


async def test_view_delay_policy_and_snapshot(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20231)
        worker = await make_user(session, 20232)
        invalid_tasks = []
        for index, config in enumerate((0, 301, "10", True)):
            _, task = await make_campaign_task(
                session,
                owner=owner,
                task_type=TaskType.VIEW_POST,
                gross=100,
                verifier_config={"confirm_delay_seconds": config},
                chat_id=-100700 - index,
            )
            invalid_tasks.append(task.id)
        long_campaign, long_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            verifier_config={"confirm_delay_seconds": 300},
            chat_id=-100800,
        )
        long_task_id = long_task.id
        long_campaign_id = long_campaign.id
        valid_campaign, valid_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            verifier_config={"confirm_delay_seconds": 7},
            chat_id=-100801,
        )
        valid_campaign_id = valid_campaign.id
        valid_task_id = valid_task.id
        worker_id = worker.id
        await session.commit()

    async with session_factory() as session:
        service = EarnService(
            session,
            view_confirm_delay_seconds=10,
            view_confirm_secret=TEST_SECRET,
        )
        for task_id in invalid_tasks:
            with pytest.raises(TaskNotAvailableError):
                await service.preflight(worker_id, task_id)

    with pytest.raises(TaskNotAvailableError):
        await _start_view(session_factory, worker_id, long_task_id, ttl_minutes=1)
    assert await _count(session_factory, TaskAttempt) == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=long_campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 300
    )

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, valid_task_id, clock=FixedClock(t0))
    async with session_factory() as session:
        task = await session.get(Task, valid_task_id)
        assert task is not None
        task.verifier_config = {"confirm_delay_seconds": 2}
        await session.commit()

    async with session_factory() as session:
        card = await EarnService(
            session,
            view_confirm_delay_seconds=10,
            view_confirm_secret=TEST_SECRET,
            clock=FixedClock(t0 + timedelta(seconds=3)),
        ).get_card(worker_id, valid_task_id)
    assert card.view_delay_seconds == 7
    assert card.view_remaining_seconds == 4
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None
        assert attempt.verifier_payload["required_delay_seconds"] == 7
    assert valid_campaign_id


async def test_view_expiry_releases_once_and_confirm_is_localized_state(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20301)
        worker = await make_user(session, 20302)
        campaign, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100, max_completions=2
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(
        session_factory,
        worker_id,
        task_id,
        delay=10,
        ttl_minutes=1,
        clock=FixedClock(t0),
    )
    token = await _attempt_token(session_factory, started.attempt_id)
    result = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        clock=FixedClock(t0 + timedelta(minutes=2)),
    )
    assert result.settlement.expired and result.settlement.released
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )

    repeated = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        clock=FixedClock(t0 + timedelta(minutes=3)),
    )
    assert repeated.settlement.expired
    assert await _count(session_factory, TaskCompletion) == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 200
    )

    # The existing worker covers timed attempts without a second expiry system.
    worker_started = await _start_view(
        session_factory,
        worker_id,
        task_id,
        delay=10,
        ttl_minutes=1,
        clock=FixedClock(t0),
    )
    from pr_point.application.settlement import expire_due_attempts

    expiry_clock = FixedClock(t0 + timedelta(minutes=2))
    assert await expire_due_attempts(session_factory, clock=expiry_clock) == 1
    assert await expire_due_attempts(session_factory, clock=expiry_clock) == 0
    async with session_factory() as session:
        stored = await session.get(TaskAttempt, worker_started.attempt_id)
        assert stored is not None and stored.status is AttemptStatus.EXPIRED


async def test_concurrent_view_confirmations_settle_exactly_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20401)
        worker = await make_user(session, 20402)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker_id, task_id, delay=10, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, started.attempt_id)
    ready = t0 + timedelta(seconds=11)

    results = await asyncio.gather(
        _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=FixedClock(ready),
        ),
        _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            clock=FixedClock(ready),
        ),
        return_exceptions=True,
    )
    outcomes = [item.settlement for item in results if not isinstance(item, Exception)]
    assert len(outcomes) == 2
    assert sum(1 for outcome in outcomes if not outcome.duplicate) == 1
    assert sum(1 for outcome in outcomes if outcome.duplicate) == 1
    assert await _count(session_factory, TaskCompletion) == 1
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.USER,
            owner_id=worker_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        == 90
    )
    async with session_factory() as session:
        settlements = (
            await session.execute(
                select(func.count())
                .select_from(text("ledger_transactions"))
                .where(text("operation_type = 'attempt_settle'"))
            )
        ).scalar_one()
    assert settlements == 1


class FakeMessage:
    def __init__(self) -> None:
        self.edited: list[tuple[str, object]] = []
        self.sent: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = SimpleNamespace(id=telegram_id)
        self.message = FakeMessage()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answers.append((text, show_alert))


class BlockingLimiter:
    async def check(self, **kwargs) -> RateLimitResult:
        return RateLimitResult(allowed=False, retry_after=33)


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def _confirm_data_from(markup) -> ViewConfirmCallback:
    for row in markup.inline_keyboard:
        for button in row:
            data = button.callback_data
            if data is not None and data.startswith("vc:"):
                return ViewConfirmCallback.unpack(data)
    raise AssertionError("confirmation callback not found")


async def test_mocked_handler_start_early_confirm_then_settle_and_hide_guard(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20501)
        worker = await make_user(session, 20502)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            verifier_config={"confirm_delay_seconds": 10},
        )
        task_id = task.id
        await session.commit()

    settings = Settings(
        _env_file=None,
        view_post_confirm_delay_seconds=10,
        view_confirm_secret=TEST_SECRET,
    )
    start_callback = FakeCallback(worker.telegram_id)
    await handle_task_action(
        start_callback,
        task_action_callback("start", task_id, "view_post", 1, worker.telegram_id),
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
        telegram_gateway=None,
    )
    assert "Task started" in (start_callback.answers[-1][0] or "")
    assert await _count(session_factory, TaskAttempt) == 1
    card_markup = start_callback.message.edited[-1][1]
    assert "I Viewed It" in _labels(card_markup)

    async with session_factory() as session:
        attempt = (await session.execute(select(TaskAttempt))).scalar_one()
        attempt_id = attempt.id
    confirm_data = _confirm_data_from(card_markup)

    early_callback = FakeCallback(worker.telegram_id)
    await handle_view_confirm(
        early_callback,
        confirm_data,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert "wait" in (early_callback.answers[-1][0] or "").lower()
    async with session_factory() as session:
        stored = await session.get(TaskAttempt, attempt_id)
        assert stored is not None and stored.status is AttemptStatus.STARTED

    blocked_hide = FakeCallback(worker.telegram_id)
    await handle_task_action(
        blocked_hide,
        task_action_callback("hide", task_id, "view_post", 1, worker.telegram_id),
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert "active attempt" in (blocked_hide.answers[-1][0] or "")
    assert await _count(session_factory, UserHiddenTask) == 0

    # A one-second task lets the same flow settle without sleeping: the test
    # advances the persisted gate directly after the real Start handler.
    zero_settings = Settings(
        _env_file=None,
        view_post_confirm_delay_seconds=1,
        view_confirm_secret=TEST_SECRET,
    )
    async with session_factory() as session:
        zero_campaign, zero_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            title="Instant post",
            verifier_config={"confirm_delay_seconds": 1},
        )
        zero_task_id = zero_task.id
        await session.commit()
    zero_start = FakeCallback(worker.telegram_id)
    await handle_task_action(
        zero_start,
        task_action_callback("start", zero_task_id, "view_post", 1, worker.telegram_id),
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=zero_settings,
    )
    zero_confirm_data = _confirm_data_from(zero_start.message.edited[-1][1])
    async with session_factory() as session:
        zero_attempt = (
            await session.execute(select(TaskAttempt).where(TaskAttempt.task_id == zero_task_id))
        ).scalar_one()
        zero_attempt.confirm_after = zero_attempt.started_at
        await session.commit()
    success_callback = FakeCallback(worker.telegram_id)
    await handle_view_confirm(
        success_callback,
        zero_confirm_data,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=zero_settings,
    )
    assert "90 Points credited" in (success_callback.answers[-1][0] or "")
    assert await _count(session_factory, TaskCompletion) == 1
    assert zero_campaign.id

    duplicate_callback = FakeCallback(worker.telegram_id)
    await handle_view_confirm(
        duplicate_callback,
        zero_confirm_data,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=zero_settings,
    )
    assert "already been credited" in (duplicate_callback.answers[-1][0] or "")

    limited_callback = FakeCallback(worker.telegram_id)
    await handle_view_confirm(
        limited_callback,
        zero_confirm_data,
        user=worker,
        session_factory=object(),
        locale="en",
        rate_limiter=BlockingLimiter(),
        settings=zero_settings,
    )
    assert "33" in (limited_callback.answers[-1][0] or "")
    assert limited_callback.message.edited == []
    assert zero_task.id


async def test_confirm_callback_rejects_foreign_owner(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20601)
        worker = await make_user(session, 20602)
        other = await make_user(session, 20603)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        await session.commit()

    issued = int(time.time())
    started = await _start_view(session_factory, worker.id, task_id, delay=1)
    token = await _attempt_token(session_factory, started.attempt_id, issued=issued)
    callback = FakeCallback(7999)
    await handle_view_confirm(
        callback,
        view_confirm_callback(started.attempt_id, token, page=1, issued=issued),
        user=SimpleNamespace(id=other.id, telegram_id=7999),
        session_factory=session_factory,
        locale="en",
        settings=Settings(_env_file=None, view_confirm_secret=TEST_SECRET),
    )
    assert callback.answers and callback.answers[0][1] is True
    assert callback.message.edited == []


async def test_settlement_campaign_status_unchanged_on_view_settlement(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 20701)
        worker = await make_user(session, 20702)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            max_completions=3,
        )
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    t0 = datetime.now(UTC)
    started = await _start_view(session_factory, worker.id, task_id, delay=1, clock=FixedClock(t0))
    token = await _attempt_token(session_factory, started.attempt_id)
    await _confirm(
        session_factory,
        user_id=worker.id,
        attempt_id=started.attempt_id,
        token=token,
        clock=FixedClock(t0 + timedelta(seconds=1)),
    )
    async with session_factory() as session:
        stored = await session.get(Campaign, campaign_id)
        assert stored is not None and stored.status.value == "active"
