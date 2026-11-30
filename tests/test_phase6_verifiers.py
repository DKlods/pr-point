"""Phase 6 verification tests.

The service tests use the real PostgreSQL test database and the real ledger
implementation. Telegram is always replaced by a fake gateway; no live network
call is made. Web App signatures are generated locally with a throw-away token.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select

from db_helpers import FixedClock, make_campaign_task, make_user
from pr_point.application.earn import (
    EarnService,
    TaskNotAvailableError,
    UserNotEligibleError,
)
from pr_point.application.premium_boost import (
    BoostVerificationStatus,
    BoostVerifier,
)
from pr_point.application.reaction_service import ReactionEvent, ReactionService
from pr_point.application.reactions import requirement_from_config
from pr_point.application.settlement import SettlementError
from pr_point.application.submissions import (
    SubmissionError,
    SubmissionForbiddenError,
    SubmissionNotAllowedError,
    SubmissionPendingError,
    SubmissionService,
)
from pr_point.application.web_app import (
    InitDataError,
    WebAppNonceError,
    WebAppService,
    encode_web_app_nonce,
    validate_init_data,
)
from pr_point.bot.callbacks import (
    is_valid_submission_review,
    submission_review_callback,
    task_action_callback,
)
from pr_point.bot.handlers.earn import (
    handle_screenshot,
    handle_submission_review,
    handle_task_action,
)
from pr_point.core.config import Settings
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    SubmissionStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import Campaign
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    TaskSubmission,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import DisabledRateLimiter
from pr_point.infrastructure.telegram import (
    ChatBoostState,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
)

WEB_APP_TOKEN = "123456:test-web-app-token"
WORK_CHAT = -1001234567890


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _balance(
    session_factory,
    *,
    owner_type: WalletOwnerType,
    owner_id: int,
    account_type: WalletAccountType,
) -> int:
    from pr_point.infrastructure.db.models.wallet import WalletAccount

    async with session_factory() as session:
        return (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == owner_type,
                    WalletAccount.owner_id == owner_id,
                    WalletAccount.account_type == account_type,
                    WalletAccount.currency == "PTS",
                )
            )
        ).scalar_one()


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


def _init_data(
    *,
    token: str = WEB_APP_TOKEN,
    telegram_id: int,
    auth_date: int,
    first_name: str = "Test",
) -> str:
    data = {
        "auth_date": str(auth_date),
        "user": json.dumps({"id": telegram_id, "first_name": first_name}, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class FakeBoostGateway:
    def __init__(self, *, boosts: int | None = 1, error: TelegramFailure | None = None) -> None:
        self.boosts = boosts
        self.error = error
        self.boost_calls = 0

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        return ChatMemberState(status="member", is_member=True, user_id=user_id)

    async def get_chat(self, chat_id: int):
        raise AssertionError("get_chat is not used by these tests")

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        return ChatMemberState(status="administrator", is_member=True, user_id=chat_id)

    async def get_user_chat_boosts(self, chat_id: int, user_id: int) -> ChatBoostState:
        self.boost_calls += 1
        if self.error is not None:
            raise TelegramCallError(self.error, method="getUserChatBoosts", retry_after=17)
        assert self.boosts is not None
        return ChatBoostState(chat_id=chat_id, user_id=user_id, boost_count=self.boosts)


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


class FakeUploadMessage(FakeMessage):
    def __init__(self, telegram_id: int) -> None:
        super().__init__()
        self.from_user = SimpleNamespace(id=telegram_id)
        self.photo = [SimpleNamespace(file_id="photo-id", file_unique_id="photo-unique")]
        self.document = None
        self.caption = "evidence"


class FakeState:
    def __init__(self, data: dict[str, object] | None = None) -> None:
        self.data = dict(data or {})
        self.current: object | None = None

    async def get_data(self) -> dict[str, object]:
        return dict(self.data)

    async def update_data(self, **kwargs: object) -> None:
        self.data.update(kwargs)

    async def set_state(self, state: object) -> None:
        self.current = state

    async def clear(self) -> None:
        self.data.clear()
        self.current = None


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


# ---------------------------------------------------------------------------
# reaction
# ---------------------------------------------------------------------------


def test_reaction_requirement_parsing_is_strict() -> None:
    assert requirement_from_config({}).accepts_any
    assert requirement_from_config({"allowed_reactions": []}).accepts_any
    assert requirement_from_config({"allowed_reactions": ["👍", "🔥"]}).matches(["🔥"])
    assert not requirement_from_config({"allowed_reactions": ["👍"]}).matches(["🔥"])
    assert not requirement_from_config({}).matches([])
    with pytest.raises(ValueError):
        requirement_from_config({"allowed_reactions": "👍"})


async def test_reaction_listing_requires_enabled_updates(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30101)
        worker = await make_user(session, 30102)
        _, automatic = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            verifier_config={"allowed_reactions": ["👍"]},
        )
        automatic_id = automatic.id
        _, manual = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            verifier_mode=VerifierMode.MANUAL,
        )
        manual_id = manual.id
        _, broken = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            verifier_config={"allowed_reactions": "not-a-list"},
        )
        broken_id = broken.id
        worker_id = worker.id
        await session.commit()

    async with session_factory() as session:
        disabled = EarnService(session, reaction_updates_enabled=False)
        assert (await disabled.list_page(worker_id, "reaction")).total == 1
        with pytest.raises(TaskNotAvailableError):
            await disabled.preflight(worker_id, automatic_id)
        card = await disabled.get_card(worker_id, manual_id)
        assert card.can_start
        with pytest.raises(TaskNotAvailableError):
            await disabled.preflight(worker_id, broken_id)

    async with session_factory() as session:
        enabled = EarnService(session, reaction_updates_enabled=True)
        assert (await enabled.list_page(worker_id, "reaction")).total == 3
        broken_card = await enabled.get_card(worker_id, broken_id)
        assert not broken_card.can_start
        context = await enabled.preflight(worker_id, automatic_id)
        assert context.verifier_mode == VerifierMode.AUTOMATIC.value
        assert context.target_message_id == 123


async def test_reaction_ignores_removal_anonymous_and_settles_once(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30201)
        worker = await make_user(session, 30202)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            gross=100,
            fee_bps=1000,
            max_completions=1,
            verifier_config={"allowed_reactions": ["👍"]},
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        worker_telegram_id = worker.telegram_id
        await session.commit()

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(
            uow.session, reaction_updates_enabled=True, clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id)
    attempt_id = started.attempt_id

    event = ReactionEvent(
        chat_id=WORK_CHAT,
        message_id=123,
        user_id=worker_telegram_id,
        actor_chat_id=None,
        old_reactions=(),
        new_reactions=("👍",),
    )

    # A removed reaction is never accepted, even when an attempt is active.
    async with UnitOfWork(session_factory) as uow:
        removed = await ReactionService(uow.session, clock=FixedClock(t0)).handle(
            ReactionEvent(
                chat_id=WORK_CHAT,
                message_id=123,
                user_id=worker_telegram_id,
                actor_chat_id=None,
                old_reactions=("👍",),
                new_reactions=(),
            )
        )
    assert removed.status == "ignored_removed"

    # Anonymous and aggregate actors are ignored.
    async with UnitOfWork(session_factory) as uow:
        anonymous = await ReactionService(uow.session, clock=FixedClock(t0)).handle(
            ReactionEvent(
                chat_id=WORK_CHAT,
                message_id=123,
                user_id=None,
                actor_chat_id=-100999,
                new_reactions=("👍",),
            )
        )
    assert anonymous.status == "ignored_anonymous"
    assert await _count(session_factory, TaskCompletion) == 0

    # A non-matching reaction does not complete the task.
    async with UnitOfWork(session_factory) as uow:
        mismatch = await ReactionService(uow.session, clock=FixedClock(t0)).handle(
            ReactionEvent(
                chat_id=WORK_CHAT,
                message_id=123,
                user_id=worker_telegram_id,
                actor_chat_id=None,
                new_reactions=("🔥",),
            )
        )
    assert mismatch.status == "ignored_reaction_mismatch"

    async with UnitOfWork(session_factory) as uow:
        result = await ReactionService(uow.session, clock=FixedClock(t0)).handle(event)
    assert result.settled
    assert result.settled_attempt_ids == (attempt_id,)

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, attempt_id)
        completion = (await session.execute(select(TaskCompletion))).scalar_one()
        submission_count = await _count(session_factory, TaskSubmission)
    assert attempt is not None and attempt.status is AttemptStatus.SETTLED
    assert completion.attempt_id == attempt_id
    assert completion.submission_id is None
    assert submission_count == 0
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 0
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 0
    )

    # A duplicate/out-of-order update is idempotent.
    async with UnitOfWork(session_factory) as uow:
        duplicate = await ReactionService(uow.session, clock=FixedClock(t0)).handle(event)
    assert duplicate.status in {"matched_without_active_attempt", "ignored_no_task"}
    assert not duplicate.settled
    assert await _count(session_factory, TaskCompletion) == 1


async def test_reaction_matches_url_derived_message_id(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30301)
        worker = await make_user(session, 30302)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            verifier_config={"allowed_reactions": ["🔥"]},
        )
        campaign = await session.get(Campaign, task.campaign_id)
        assert campaign is not None
        # Advertisers may provide only a public post URL. The service must still
        # resolve the target message from that URL.
        task.target_message_id = None
        campaign.target_message_id = None
        task_id = task.id
        worker_id = worker.id
        worker_telegram_id = worker.telegram_id
        await session.commit()

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        page = await EarnService(
            uow.session, reaction_updates_enabled=True, clock=FixedClock(t0)
        ).list_page(worker_id, "reaction")
    assert page.total == 1
    assert page.items[0].can_start is True

    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(
            uow.session, reaction_updates_enabled=True, clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        result = await ReactionService(uow.session, clock=FixedClock(t0)).handle(
            ReactionEvent(
                chat_id=WORK_CHAT,
                message_id=123,
                user_id=worker_telegram_id,
                actor_chat_id=None,
                new_reactions=("🔥",),
            )
        )
    assert result.settled_attempt_ids == (started.attempt_id,)


# ---------------------------------------------------------------------------
# premium boost
# ---------------------------------------------------------------------------


async def test_boost_verifier_maps_api_states_without_settling() -> None:
    passing = await BoostVerifier(FakeBoostGateway(boosts=2)).verify(WORK_CHAT, 7)
    assert passing.status is BoostVerificationStatus.PASS
    assert passing.boost_count == 2

    absent = await BoostVerifier(FakeBoostGateway(boosts=0)).verify(WORK_CHAT, 7)
    assert absent.status is BoostVerificationStatus.NO_BOOST

    limited = await BoostVerifier(FakeBoostGateway(error=TelegramFailure.RATE_LIMITED)).verify(
        WORK_CHAT, 7
    )
    assert limited.status is BoostVerificationStatus.RATE_LIMITED
    assert limited.temporary and limited.retry_after == 17

    forbidden = await BoostVerifier(FakeBoostGateway(error=TelegramFailure.BOT_NOT_ADMIN)).verify(
        WORK_CHAT, 7
    )
    assert forbidden.status is BoostVerificationStatus.BOT_NOT_ADMIN
    assert forbidden.access_problem

    network = await BoostVerifier(FakeBoostGateway(error=TelegramFailure.NETWORK)).verify(
        WORK_CHAT, 7
    )
    assert network.status is BoostVerificationStatus.TEMPORARY_FAILURE


async def test_premium_boost_requires_premium_and_actual_boost(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30401)
        regular = await make_user(session, 30402)
        premium = await make_user(session, 30403, is_premium=True)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.PREMIUM_BOOST,
            gross=100,
            fee_bps=1000,
        )
        task_id = task.id
        regular_id = regular.id
        premium_id = premium.id
        premium_telegram_id = premium.telegram_id
        await session.commit()

    async with session_factory() as session:
        service = EarnService(session)
        assert (await service.list_page(regular_id, "premium_boost")).total == 0
        with pytest.raises(UserNotEligibleError):
            await service.preflight(regular_id, task_id)
        assert (await service.list_page(premium_id, "premium_boost")).total == 1

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session, clock=FixedClock(t0)).create_attempt(
            premium_id, task_id
        )

    settings = Settings(_env_file=None)
    # No active boost: the attempt stays active and nothing is credited.
    no_boost = FakeBoostGateway(boosts=0)
    callback = FakeCallback(premium_telegram_id)
    async with session_factory() as session:
        premium_user = await session.get(User, premium_id)
    await handle_task_action(
        callback,
        task_action_callback("check", task_id, "premium_boost", 1, premium_telegram_id),
        user=premium_user,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
        telegram_gateway=no_boost,
    )
    assert "No active boost" in (callback.answers[-1][0] or "")
    assert no_boost.boost_calls == 1
    assert await _count(session_factory, TaskCompletion) == 0

    # A temporary API error must not settle either.
    error_gateway = FakeBoostGateway(error=TelegramFailure.NETWORK)
    error_callback = FakeCallback(premium_telegram_id)
    await handle_task_action(
        error_callback,
        task_action_callback("check", task_id, "premium_boost", 1, premium_telegram_id),
        user=premium_user,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
        telegram_gateway=error_gateway,
    )
    assert "temporarily" in (error_callback.answers[-1][0] or "").lower()
    assert await _count(session_factory, TaskCompletion) == 0

    # A positive boost result settles exactly once through the shared service.
    boost_gateway = FakeBoostGateway(boosts=1)
    success_callback = FakeCallback(premium_telegram_id)
    await handle_task_action(
        success_callback,
        task_action_callback("check", task_id, "premium_boost", 1, premium_telegram_id),
        user=premium_user,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
        telegram_gateway=boost_gateway,
    )
    assert "90 Points credited" in (success_callback.answers[-1][0] or "")
    assert await _count(session_factory, TaskCompletion) == 1
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
    assert attempt is not None and attempt.status is AttemptStatus.SETTLED


async def test_premium_boost_manual_mode_never_checks_api(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30411)
        premium = await make_user(session, 30412, is_premium=True)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.PREMIUM_BOOST,
            verifier_mode=VerifierMode.MANUAL,
        )
        task_id = task.id
        premium_id = premium.id
        premium_telegram_id = premium.telegram_id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).create_attempt(premium_id, task_id)

    gateway = FakeBoostGateway(boosts=1)
    callback = FakeCallback(premium_telegram_id)
    async with session_factory() as session:
        premium_user = await session.get(User, premium_id)
    await handle_task_action(
        callback,
        task_action_callback("check", task_id, "premium_boost", 1, premium_telegram_id),
        user=premium_user,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=Settings(_env_file=None),
        telegram_gateway=gateway,
    )
    assert gateway.boost_calls == 0
    assert await _count(session_factory, TaskCompletion) == 0


# ---------------------------------------------------------------------------
# manual submissions (bot_action and declared manual fallbacks)
# ---------------------------------------------------------------------------


async def test_bot_action_submission_approval_settles_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30501)
        worker = await make_user(session, 30502)
        stranger = await make_user(session, 30503)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
            fee_bps=1000,
            max_completions=1,
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        owner_id = owner.id
        stranger_id = stranger.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session).create_attempt(worker_id, task_id)
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )

    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="file-1",
            file_unique_id="unique-1",
            caption="done",
        )
    assert submitted.status == "pending_review"
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        submission = await session.get(TaskSubmission, submitted.submission_id)
    assert attempt is not None and attempt.status is AttemptStatus.SUBMITTED
    assert submission is not None and submission.review_status is SubmissionStatus.PENDING_REVIEW

    # The reservation remains held while review is pending.
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 100
    )

    # Re-sending the same screenshot is idempotent; a different one is blocked.
    async with UnitOfWork(session_factory) as uow:
        duplicate = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="file-1",
            file_unique_id="unique-1",
        )
    assert duplicate.duplicate and duplicate.submission_id == submitted.submission_id
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SubmissionPendingError):
            await SubmissionService(uow.session).submit_manual_evidence(
                user_id=worker_id,
                task_id=task_id,
                media_type="photo",
                file_id="file-2",
                file_unique_id="unique-2",
            )

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SubmissionForbiddenError):
            await SubmissionService(uow.session).review(
                submission_id=submitted.submission_id,
                reviewer_user_id=stranger_id,
                approve=True,
            )

    async with UnitOfWork(session_factory) as uow:
        approved = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=True,
        )
    assert approved.status == "approved"
    assert approved.settlement is not None and not approved.settlement.duplicate
    assert approved.settlement.reward_points == 90

    async with session_factory() as session:
        completion = (await session.execute(select(TaskCompletion))).scalar_one()
        stored_submission = await session.get(TaskSubmission, submitted.submission_id)
        attempt = await session.get(TaskAttempt, started.attempt_id)
    assert completion.submission_id == submitted.submission_id
    assert completion.performer_reward == 90
    assert stored_submission is not None
    assert stored_submission.review_status is SubmissionStatus.APPROVED
    assert stored_submission.reviewer_user_id == owner_id
    assert attempt is not None and attempt.status is AttemptStatus.SETTLED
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
        == 0
    )

    async with UnitOfWork(session_factory) as uow:
        repeated = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=True,
        )
    assert repeated.duplicate
    assert await _count(session_factory, TaskCompletion) == 1

    settlements = await _ledger_operations(session_factory, "attempt_settle")
    assert settlements == 1


async def test_screenshot_and_owner_review_handler_flow(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30511)
        worker = await make_user(session, 30512)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
            fee_bps=1000,
            max_completions=1,
        )
        task_id = task.id
        worker_telegram_id = worker.telegram_id
        owner_telegram_id = owner.telegram_id
        await session.commit()

    settings = Settings(_env_file=None)
    start = FakeCallback(worker_telegram_id)
    await handle_task_action(
        start,
        task_action_callback("start", task_id, "bot_action", 1, worker_telegram_id),
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert "Send screenshot" in _labels(start.message.edited[-1][1])

    state = FakeState()
    submit = FakeCallback(worker_telegram_id)
    await handle_task_action(
        submit,
        task_action_callback("submit", task_id, "bot_action", 1, worker_telegram_id),
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
        state=state,
    )
    assert state.current is not None
    assert "Send one screenshot" in submit.message.edited[-1][0]

    upload = FakeUploadMessage(worker_telegram_id)
    await handle_screenshot(
        upload,
        state,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert state.current is None
    assert "Screenshot submitted" in upload.sent[-1][0]
    async with session_factory() as session:
        submission = (await session.execute(select(TaskSubmission))).scalar_one()
        submission_id = submission.id
    assert submission.review_status is SubmissionStatus.PENDING_REVIEW

    review = FakeCallback(owner_telegram_id)
    await handle_submission_review(
        review,
        submission_review_callback("approve", submission_id, owner_telegram_id),
        user=owner,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert "approved" in review.message.edited[-1][0]
    assert await _count(session_factory, TaskCompletion) == 1
    assert await _count(session_factory, TaskAttempt) == 1


async def test_manual_rejection_releases_once_and_automatic_task_is_not_downgraded(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30601)
        worker = await make_user(session, 30602)
        campaign, manual_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
            fee_bps=1000,
            max_completions=1,
        )
        _, automatic_task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            verifier_config={"allowed_reactions": ["👍"]},
        )
        campaign_id = campaign.id
        manual_task_id = manual_task.id
        automatic_task_id = automatic_task.id
        worker_id = worker.id
        owner_id = owner.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SubmissionNotAllowedError):
            await SubmissionService(uow.session).submit_manual_evidence(
                user_id=worker_id,
                task_id=automatic_task_id,
                media_type="photo",
                file_id="a",
                file_unique_id="a",
            )

    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session).create_attempt(worker_id, manual_task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=manual_task_id,
            media_type="document",
            file_id="doc",
            file_unique_id="doc-unique",
        )
    async with UnitOfWork(session_factory) as uow:
        rejected = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=False,
            reason_code="not_completed",
        )
    assert rejected.status == "rejected"
    assert rejected.release is not None and rejected.release.released

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        submission = await session.get(TaskSubmission, submitted.submission_id)
    assert attempt is not None and attempt.status is AttemptStatus.FAILED
    assert submission is not None and submission.review_status is SubmissionStatus.REJECTED
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 0
    )
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 100
    )
    assert await _count(session_factory, TaskCompletion) == 0

    async with UnitOfWork(session_factory) as uow:
        again = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=False,
            reason_code="not_completed",
        )
    assert again.duplicate
    assert await _ledger_operations(session_factory, "attempt_release") == 1


async def test_expired_manual_attempt_releases_when_screenshot_arrives(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30701)
        worker = await make_user(session, 30702)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
            max_completions=1,
        )
        campaign_id = campaign.id
        task_id = task.id
        worker_id = worker.id
        await session.commit()

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session, clock=FixedClock(t0)).create_attempt(
            worker_id, task_id, ttl_minutes=1
        )
    async with UnitOfWork(session_factory) as uow:
        outcome = await SubmissionService(
            uow.session, clock=FixedClock(t0 + timedelta(minutes=2))
        ).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="late",
            file_unique_id="late",
        )
    assert outcome.expired and outcome.released
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign_id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        == 100
    )
    assert await _count(session_factory, TaskSubmission) == 0
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
    assert attempt is not None and attempt.status is AttemptStatus.EXPIRED


async def test_manual_review_rejects_oversized_caption_and_bad_reason(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30711)
        worker = await make_user(session, 30712)
        _, task = await make_campaign_task(
            session, owner=owner, task_type=TaskType.BOT_ACTION, gross=100
        )
        task_id = task.id
        worker_id = worker.id
        owner_id = owner.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SubmissionError):
            await SubmissionService(uow.session).submit_manual_evidence(
                user_id=worker_id,
                task_id=task_id,
                media_type="photo",
                file_id="x",
                file_unique_id="x",
                caption="x" * 20,
                max_caption_length=5,
            )
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="x",
            file_unique_id="x",
        )
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(SubmissionError):
            await SubmissionService(uow.session).review(
                submission_id=submitted.submission_id,
                reviewer_user_id=owner_id,
                approve=False,
                reason_code="made-up",
            )


# ---------------------------------------------------------------------------
# Web App
# ---------------------------------------------------------------------------


def test_web_app_init_data_signature_and_freshness() -> None:
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    epoch = int(now.timestamp())
    init_data = _init_data(telegram_id=9001, auth_date=epoch)
    user = validate_init_data(init_data, bot_token=WEB_APP_TOKEN, now=now)
    assert user.id == 9001 and user.first_name == "Test"

    with pytest.raises(InitDataError) as bad_hash:
        validate_init_data(init_data[:-1] + "0", bot_token=WEB_APP_TOKEN, now=now)
    assert bad_hash.value.code == "init_data_hash_invalid"

    with pytest.raises(InitDataError) as non_ascii_hash:
        validate_init_data(
            init_data.rsplit("=", 1)[0] + "=%C3%A9",
            bot_token=WEB_APP_TOKEN,
            now=now,
        )
    assert non_ascii_hash.value.code == "init_data_hash_invalid"

    with pytest.raises(InitDataError) as stale:
        validate_init_data(
            _init_data(telegram_id=9001, auth_date=epoch - 301),
            bot_token=WEB_APP_TOKEN,
            now=now,
        )
    assert stale.value.code == "init_data_auth_date_stale"

    with pytest.raises(InitDataError) as future:
        validate_init_data(
            _init_data(telegram_id=9001, auth_date=epoch + 61),
            bot_token=WEB_APP_TOKEN,
            now=now,
        )
    assert future.value.code == "init_data_auth_date_future"

    with pytest.raises(InitDataError) as no_secret:
        validate_init_data(init_data, bot_token=None, now=now)
    assert no_secret.value.code == "init_data_secret_missing"


def test_submission_review_callback_window_covers_attempt_ttl() -> None:
    issued = 1_000_000
    callback = submission_review_callback("approve", 7, 424242, issued=issued)

    # A reviewer may act well after the notification, but only within the
    # maximum attempt TTL. A forged or foreign callback is still rejected.
    assert is_valid_submission_review(callback, 424242, now=issued + 20 * 60)
    assert is_valid_submission_review(callback, 424242, now=issued + 24 * 60 * 60)
    assert not is_valid_submission_review(callback, 424242, now=issued + 24 * 60 * 60 + 1)
    assert not is_valid_submission_review(callback, 999999, now=issued + 60)


async def test_web_app_listing_requires_enabled_integrator(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30801)
        worker = await make_user(session, 30802)
        _, automatic = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.WEB_APP,
            verifier_mode=VerifierMode.WEB_APP,
        )
        automatic_id = automatic.id
        _, manual = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.WEB_APP,
            verifier_mode=VerifierMode.MANUAL,
        )
        manual_id = manual.id
        worker_id = worker.id
        await session.commit()

    async with session_factory() as session:
        disabled = EarnService(session, web_app_enabled=False)
        assert (await disabled.list_page(worker_id, "web_app")).total == 1
        with pytest.raises(TaskNotAvailableError):
            await disabled.preflight(worker_id, automatic_id)
        assert (await disabled.get_card(worker_id, manual_id)).can_start

    async with session_factory() as session:
        enabled = EarnService(session, web_app_enabled=True, web_app_bot_token_configured=True)
        assert (await enabled.list_page(worker_id, "web_app")).total == 2


async def test_web_app_confirmation_is_bound_and_single_use(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 30901)
        worker = await make_user(session, 30902)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.WEB_APP,
            gross=100,
            fee_bps=1000,
            verifier_mode=VerifierMode.WEB_APP,
        )
        task_id = task.id
        worker_id = worker.id
        worker_telegram_id = worker.telegram_id
        await session.commit()

    t0 = datetime.now(UTC)
    t0_epoch = int(t0.timestamp())
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(
            uow.session,
            web_app_enabled=True,
            web_app_bot_token_configured=True,
            clock=FixedClock(t0),
        ).create_attempt(worker_id, task_id)
    assert started.web_app_nonce is not None
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
    assert attempt is not None
    encoded = encode_web_app_nonce(attempt.id, started.web_app_nonce)

    # A stale auth_date is rejected and leaves the attempt untouched.
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(InitDataError):
            await WebAppService(uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0)).confirm(
                init_data=_init_data(telegram_id=worker_telegram_id, auth_date=t0_epoch - 301),
                nonce=encoded,
            )
    assert await _count(session_factory, TaskCompletion) == 0

    # The signed identity must match the attempt owner.
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(InitDataError):
            await WebAppService(uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0)).confirm(
                init_data=_init_data(telegram_id=999999, auth_date=t0_epoch),
                nonce=encoded,
            )

    # A task override that does not match the attempt is rejected.
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(InitDataError):
            await WebAppService(uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0)).confirm(
                init_data=_init_data(telegram_id=worker_telegram_id, auth_date=t0_epoch),
                nonce=encoded,
                task_id=task_id + 1000,
            )

    # A tampered nonce is rejected.
    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(WebAppNonceError):
            await WebAppService(uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0)).confirm(
                init_data=_init_data(telegram_id=worker_telegram_id, auth_date=t0_epoch),
                nonce=encode_web_app_nonce(attempt.id, "wrong"),
            )

    async with UnitOfWork(session_factory) as uow:
        result = await WebAppService(
            uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0 + timedelta(seconds=60))
        ).confirm(
            init_data=_init_data(
                telegram_id=worker_telegram_id,
                auth_date=t0_epoch + 60,
            ),
            nonce=encoded,
            expected_user_id=worker_telegram_id,
            task_id=task_id,
        )
    assert not result.settlement.duplicate
    assert result.settlement.reward_points == 90

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        completion = (await session.execute(select(TaskCompletion))).scalar_one()
    assert attempt is not None and attempt.status is AttemptStatus.SETTLED
    assert completion.submission_id is None

    # Replaying the same initData/nonce cannot create a second completion.
    async with UnitOfWork(session_factory) as uow:
        replay = await WebAppService(
            uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0 + timedelta(seconds=90))
        ).confirm(
            init_data=_init_data(telegram_id=worker_telegram_id, auth_date=t0_epoch + 90),
            nonce=encoded,
        )
    assert replay.settlement.duplicate
    assert await _count(session_factory, TaskCompletion) == 1


async def test_web_app_nonce_expiry_and_manual_fallback(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 31001)
        worker = await make_user(session, 31002)
        _, automatic = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.WEB_APP,
            verifier_mode=VerifierMode.WEB_APP,
        )
        _, manual = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.WEB_APP,
            verifier_mode=VerifierMode.MANUAL,
        )
        automatic_id = automatic.id
        manual_id = manual.id
        worker_id = worker.id
        worker_telegram_id = worker.telegram_id
        await session.commit()

    t0 = datetime.now(UTC)
    t0_epoch = int(t0.timestamp())
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(
            uow.session,
            web_app_enabled=True,
            web_app_bot_token_configured=True,
            clock=FixedClock(t0),
        ).create_attempt(worker_id, automatic_id)
    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
    assert attempt is not None and started.web_app_nonce is not None
    encoded = encode_web_app_nonce(attempt.id, started.web_app_nonce)

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(WebAppNonceError):
            await WebAppService(
                uow.session, bot_token=WEB_APP_TOKEN, clock=FixedClock(t0 + timedelta(seconds=901))
            ).confirm(
                init_data=_init_data(
                    telegram_id=worker_telegram_id,
                    auth_date=t0_epoch + 901,
                ),
                nonce=encoded,
            )
    assert await _count(session_factory, TaskCompletion) == 0

    # The declared manual fallback stores evidence for owner review.
    async with UnitOfWork(session_factory) as uow:
        await EarnService(
            uow.session, web_app_enabled=True, web_app_bot_token_configured=True
        ).create_attempt(worker_id, manual_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=manual_id,
            media_type="photo",
            file_id="wa",
            file_unique_id="wa",
        )
    assert submitted.status == "pending_review"


# ---------------------------------------------------------------------------
# concurrency and financial integrity
# ---------------------------------------------------------------------------


async def test_concurrent_duplicate_reaction_updates_settle_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 31101)
        worker = await make_user(session, 31102)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.REACTION,
            gross=100,
            max_completions=1,
            verifier_config={"allowed_reactions": ["👍"]},
        )
        task_id = task.id
        worker_id = worker.id
        worker_telegram_id = worker.telegram_id
        await session.commit()

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(
            uow.session, reaction_updates_enabled=True, clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id)
    event = ReactionEvent(
        chat_id=WORK_CHAT,
        message_id=123,
        user_id=worker_telegram_id,
        actor_chat_id=None,
        new_reactions=("👍",),
    )

    async def handle() -> object:
        async with UnitOfWork(session_factory) as uow:
            return await ReactionService(uow.session, clock=FixedClock(t0)).handle(event)

    first, second = await asyncio.gather(handle(), handle())
    settled = [
        attempt_id
        for result in (first, second)
        for attempt_id in getattr(result, "settled_attempt_ids", ())
    ]
    assert settled == [started.attempt_id]
    assert await _count(session_factory, TaskCompletion) == 1
    assert await _ledger_operations(session_factory, "attempt_settle") == 1
    assert (
        await _balance(
            session_factory,
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=started.attempt_id,
            account_type=WalletAccountType.ATTEMPT_ESCROW,
        )
        == 0
    )


async def test_concurrent_manual_approvals_settle_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 31201)
        worker = await make_user(session, 31202)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
        )
        task_id = task.id
        worker_id = worker.id
        owner_id = owner.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="c",
            file_unique_id="c",
        )

    async def approve() -> object:
        async with UnitOfWork(session_factory) as uow:
            return await SubmissionService(uow.session).review(
                submission_id=submitted.submission_id,
                reviewer_user_id=owner_id,
                approve=True,
            )

    first, second = await asyncio.gather(approve(), approve())
    assert {first.status, second.status} == {"approved"}
    assert await _count(session_factory, TaskCompletion) == 1
    assert await _ledger_operations(session_factory, "attempt_settle") == 1


async def test_manual_approval_rolls_back_when_settlement_fails(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 31301)
        worker = await make_user(session, 31302)
        _, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.BOT_ACTION,
            gross=100,
            status=CampaignStatus.ACTIVE,
        )
        task_id = task.id
        worker_id = worker.id
        owner_id = owner.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="rollback",
            file_unique_id="rollback",
        )

    # A corrupted escrow makes settlement fail. The UnitOfWork must roll back
    # the review decision as well, leaving the submission reviewable.
    from pr_point.infrastructure.db.models.wallet import WalletAccount

    async with session_factory() as session:
        attempt = (await session.execute(select(TaskAttempt))).scalar_one()
        escrow = await session.get(WalletAccount, attempt.escrow_account_id)
        assert escrow is not None
        escrow.balance = 0
        await session.commit()

    with pytest.raises(SettlementError):
        async with UnitOfWork(session_factory) as uow:
            await SubmissionService(uow.session).review(
                submission_id=submitted.submission_id,
                reviewer_user_id=owner_id,
                approve=True,
            )

    async with session_factory() as session:
        stored = await session.get(TaskSubmission, submitted.submission_id)
        attempt = await session.get(TaskAttempt, attempt.id)
    assert stored is not None and stored.review_status is SubmissionStatus.PENDING_REVIEW
    assert attempt.status is AttemptStatus.SUBMITTED
    assert await _count(session_factory, TaskCompletion) == 0


# ---------------------------------------------------------------------------
# import kept at the bottom to avoid shadowing helper names
# ---------------------------------------------------------------------------


async def _ledger_operations(session_factory, operation_type: str) -> int:
    from sqlalchemy import text

    async with session_factory() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(text("ledger_transactions"))
                .where(text("operation_type::text = :kind").bindparams(kind=operation_type))
            )
        ).scalar_one()
