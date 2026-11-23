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

from db_helpers import make_campaign_task, make_user
from pr_point.application.earn import (
    EarnService,
    HideBlockedError,
    TaskNotAvailableError,
    post_message_id,
    safe_post_url,
    view_attempt_token,
)
from pr_point.application.settlement import SettlementError, SettlementService
from pr_point.application.view_post import (
    ViewNotReadyError,
    ViewPostService,
    ViewTokenError,
    confirmation_state,
)
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    ViewConfirmCallback,
    is_valid_view_confirm,
    task_action_callback,
    view_confirm_callback,
)
from pr_point.bot.handlers.earn import handle_task_action, handle_view_confirm
from pr_point.core.config import Settings
from pr_point.domain.enums import (
    AttemptStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import Campaign
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    UserHiddenTask,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import DisabledRateLimiter, RateLimitResult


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


def test_attempt_token_is_short_and_non_revealing() -> None:
    token = view_attempt_token("8f14e45fceea167a5a36dedd4bea2543")
    assert token == "8f14e45fceea"
    assert len(token) == 12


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


def test_view_callback_is_owned_fresh_and_short() -> None:
    now = int(time.time())
    callback = view_confirm_callback(42, "abcdef123456", 7001, page=2, issued=now)
    packed = callback.pack()
    assert len(packed) <= 64
    assert is_valid_view_confirm(callback, 7001, now)
    assert not is_valid_view_confirm(callback, 7002, now)
    assert not is_valid_view_confirm(
        view_confirm_callback(
            42,
            "abcdef123456",
            7001,
            issued=now - STALE_CALLBACK_SECONDS - 1,
        ),
        7001,
        now,
    )
    assert ViewConfirmCallback.unpack(packed).page == 2


async def _start_view(session_factory, user_id: int, task_id: int, **kwargs):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(uow.session).create_attempt(user_id, task_id, **kwargs)


async def _confirm(session_factory, *, user_id: int, attempt_id: int, token: str, now=None):
    async with UnitOfWork(session_factory) as uow:
        return await ViewPostService(uow.session).confirm(
            user_id=user_id,
            attempt_id=attempt_id,
            token=token,
            now=now,
        )


async def _attempt_token(session_factory, attempt_id: int) -> str:
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, attempt_id)
        assert attempt is not None
        return view_attempt_token(attempt.nonce)


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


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
        service = EarnService(session, view_confirm_delay_seconds=10)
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
        view_delay_seconds=7,
        now=now,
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
        session_factory, worker_id, valid_task_id, view_delay_seconds=7, now=now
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
    started = await _start_view(session_factory, worker_id, task_id, view_delay_seconds=10, now=t0)
    token = await _attempt_token(session_factory, started.attempt_id)

    with pytest.raises(ViewNotReadyError) as early:
        await _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            now=t0 + timedelta(seconds=4),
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
            token="0" * 12,
            now=t0 + timedelta(seconds=11),
        )

    result = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        now=t0 + timedelta(seconds=11),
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
        now=t0 + timedelta(seconds=12),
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
    started = await _start_view(session_factory, worker_id, task_id, view_delay_seconds=10, now=t0)
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SettlementError) as exc:
            await SettlementService(uow.session).settle_attempt(
                started.attempt_id,
                user_id=worker_id,
                verifier_result={"result": "pass"},
                now=t0 + timedelta(seconds=3),
            )
    assert exc.value.code == "view_not_ready"
    assert await _count(session_factory, TaskCompletion) == 0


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
        session_factory, worker_id, task_id, view_delay_seconds=10, ttl_minutes=1, now=t0
    )
    token = await _attempt_token(session_factory, started.attempt_id)
    result = await _confirm(
        session_factory,
        user_id=worker_id,
        attempt_id=started.attempt_id,
        token=token,
        now=t0 + timedelta(minutes=2),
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
        now=t0 + timedelta(minutes=3),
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
        session_factory, worker_id, task_id, view_delay_seconds=10, ttl_minutes=1, now=t0
    )
    from pr_point.application.settlement import expire_due_attempts

    assert await expire_due_attempts(session_factory, now=t0 + timedelta(minutes=2)) == 1
    assert await expire_due_attempts(session_factory, now=t0 + timedelta(minutes=2)) == 0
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
    started = await _start_view(session_factory, worker_id, task_id, view_delay_seconds=10, now=t0)
    token = await _attempt_token(session_factory, started.attempt_id)
    ready = t0 + timedelta(seconds=11)

    results = await asyncio.gather(
        _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            now=ready,
        ),
        _confirm(
            session_factory,
            user_id=worker_id,
            attempt_id=started.attempt_id,
            token=token,
            now=ready,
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

    settings = Settings(_env_file=None, view_post_confirm_delay_seconds=10)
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
        token = view_attempt_token(attempt.nonce)
    confirm_data = view_confirm_callback(attempt_id, token, worker.telegram_id, page=1)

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

    # Zero-delay task lets the same flow settle without sleeping.
    zero_settings = Settings(_env_file=None, view_post_confirm_delay_seconds=0)
    async with session_factory() as session:
        zero_campaign, zero_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.VIEW_POST,
            gross=100,
            title="Instant post",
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
    async with session_factory() as session:
        zero_attempt = (
            await session.execute(select(TaskAttempt).where(TaskAttempt.task_id == zero_task_id))
        ).scalar_one()
        zero_attempt_id = zero_attempt.id
        zero_token = view_attempt_token(zero_attempt.nonce)
    success_callback = FakeCallback(worker.telegram_id)
    await handle_view_confirm(
        success_callback,
        view_confirm_callback(zero_attempt_id, zero_token, worker.telegram_id, page=1),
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
        view_confirm_callback(zero_attempt_id, zero_token, worker.telegram_id, page=1),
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
        view_confirm_callback(zero_attempt_id, zero_token, worker.telegram_id, page=1),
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
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.VIEW_POST, gross=100
        )
        task_id = task.id
        await session.commit()

    started = await _start_view(session_factory, worker.id, task_id, view_delay_seconds=0)
    token = await _attempt_token(session_factory, started.attempt_id)
    callback = FakeCallback(7999)
    await handle_view_confirm(
        callback,
        view_confirm_callback(started.attempt_id, token, worker.telegram_id),
        user=SimpleNamespace(id=worker.id, telegram_id=7999),
        session_factory=session_factory,
        locale="en",
        settings=Settings(_env_file=None),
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
    started = await _start_view(session_factory, worker.id, task_id, view_delay_seconds=0, now=t0)
    token = await _attempt_token(session_factory, started.attempt_id)
    await _confirm(
        session_factory,
        user_id=worker.id,
        attempt_id=started.attempt_id,
        token=token,
        now=t0,
    )
    async with session_factory() as session:
        stored = await session.get(Campaign, campaign_id)
        assert stored is not None and stored.status.value == "active"
