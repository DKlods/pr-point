"""Handler-level Earn flow with a controlled mocked Telegram gateway.

Covers explicit Start, already-subscribed rejection, temporary failures that
leave the campaign untouched, and Check -> settlement. These are mocked
Telegram responses, not live Telegram verification.
"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import func, select

from db_helpers import make_campaign_task, make_user
from pr_point.bot.callbacks import (
    report_reason_callback,
    report_skip_callback,
    task_action_callback,
)
from pr_point.bot.handlers.earn import (
    handle_report_reason,
    handle_report_skip,
    handle_task_action,
)
from pr_point.core.config import Settings
from pr_point.domain.enums import CampaignStatus, WalletAccountType, WalletOwnerType
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.task_execution import TaskAttempt, TaskCompletion
from pr_point.infrastructure.db.models.trust import Report
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.rate_limit import DisabledRateLimiter
from pr_point.infrastructure.telegram import (
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
)


class FakeGateway:
    def __init__(self) -> None:
        self.member = ChatMemberState("left", False, 0)
        self.error: Exception | None = None
        self.chat = ChatInfo(-100, "channel", "Example", "example", False)

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        if self.error is not None:
            raise self.error
        return self.member

    async def get_chat(self, chat_id: int) -> ChatInfo:
        return self.chat

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        return ChatMemberState("administrator", True, 42)


class FakeMessage:
    def __init__(self) -> None:
        self.edited: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))


class FakeCallback:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = SimpleNamespace(id=telegram_id)
        self.message = FakeMessage()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answers.append((text, show_alert))


class FakeState:
    def __init__(self) -> None:
        self.state: object | None = None
        self.data: dict[str, object] = {}

    async def set_state(self, state: object) -> None:
        self.state = state

    async def update_data(self, **kwargs: object) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, object]:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data.clear()


async def _act(
    session_factory,
    gateway: FakeGateway,
    *,
    action: str,
    task_id: int,
    user,
    locale: str = "en",
) -> FakeCallback:
    callback = FakeCallback(user.telegram_id)
    data = task_action_callback(action, task_id, "channel", 1, user.telegram_id)
    await handle_task_action(
        callback,
        data,
        user=user,
        session_factory=session_factory,
        locale=locale,
        rate_limiter=DisabledRateLimiter(),
        settings=Settings(_env_file=None),
        telegram_gateway=gateway,
    )
    return callback


async def _count(session_factory, model) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_start_blocks_already_subscribed_and_creates_no_attempt(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 12001)
        worker = await make_user(session, 12002)
        _, task = await make_campaign_task(session, owner=owner, gross=100)
        task_id = task.id
        await session.commit()

    gateway = FakeGateway()
    gateway.member = ChatMemberState("member", True, worker.telegram_id)
    callback = await _act(session_factory, gateway, action="start", task_id=task_id, user=worker)

    assert await _count(session_factory, TaskAttempt) == 0
    assert callback.answers
    assert "already subscribed" in (callback.answers[-1][0] or "")


async def test_temporary_telegram_failure_is_retryable_and_not_pausing(
    clean_db, session_factory
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 12101)
        worker = await make_user(session, 12102)
        campaign, task = await make_campaign_task(session, owner=owner, gross=100)
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    gateway = FakeGateway()
    gateway.error = TelegramCallError(TelegramFailure.NETWORK, method="getChatMember")
    callback = await _act(session_factory, gateway, action="start", task_id=task_id, user=worker)

    assert await _count(session_factory, TaskAttempt) == 0
    assert "temporarily unavailable" in (callback.answers[-1][0] or "")
    async with session_factory() as session:
        stored = await session.get(Campaign, campaign_id)
        assert stored is not None and stored.status is CampaignStatus.ACTIVE


async def test_start_then_check_settles_and_pays_once(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 12201)
        worker = await make_user(session, 12202)
        campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, fee_bps=1000, max_completions=2
        )
        campaign_id = campaign.id
        task_id = task.id
        await session.commit()

    gateway = FakeGateway()
    gateway.member = ChatMemberState("left", False, worker.telegram_id)
    started = await _act(session_factory, gateway, action="start", task_id=task_id, user=worker)
    assert "Task started" in (started.answers[-1][0] or "")
    assert await _count(session_factory, TaskAttempt) == 1

    gateway.member = ChatMemberState("member", True, worker.telegram_id)
    checked = await _act(session_factory, gateway, action="check", task_id=task_id, user=worker)
    assert "90 Points credited" in (checked.answers[-1][0] or "")
    assert await _count(session_factory, TaskCompletion) == 1

    duplicate = await _act(session_factory, gateway, action="check", task_id=task_id, user=worker)
    assert "already closed" in (duplicate.answers[-1][0] or "")
    assert await _count(session_factory, TaskCompletion) == 1

    async with session_factory() as session:
        balance = (
            await session.execute(
                select(WalletAccount.balance).where(
                    WalletAccount.owner_type == WalletOwnerType.USER,
                    WalletAccount.owner_id == worker.id,
                    WalletAccount.account_type == WalletAccountType.USER_AVAILABLE,
                )
            )
        ).scalar_one()
        stored_campaign = await session.get(Campaign, campaign_id)
        stored_task = await session.get(Task, task_id)
        assert balance == 90
        assert stored_campaign is not None and stored_campaign.status is CampaignStatus.ACTIVE
        assert stored_task is not None and stored_task.completed_count == 1


async def test_report_flow_records_reason_and_confirms(clean_db, session_factory) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 12301)
        worker = await make_user(session, 12302)
        _, task = await make_campaign_task(session, owner=owner, gross=100)
        task_id = task.id
        await session.commit()

    settings = Settings(_env_file=None)
    state = FakeState()
    reason_callback = FakeCallback(worker.telegram_id)
    await handle_report_reason(
        reason_callback,
        report_reason_callback(task_id, "spam", "channel", 1, worker.telegram_id),
        state,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert state.data["task_id"] == task_id
    assert state.data["reason"] == "spam"

    skip_callback = FakeCallback(worker.telegram_id)
    await handle_report_skip(
        skip_callback,
        report_skip_callback(worker.telegram_id),
        state,
        user=worker,
        session_factory=session_factory,
        locale="en",
        rate_limiter=DisabledRateLimiter(),
        settings=settings,
    )
    assert state.data == {}
    assert await _count(session_factory, Report) == 1
    assert "Report submitted" in skip_callback.message.edited[-1][0]
