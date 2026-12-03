"""Phase 7 corrections: statistics, preflight, preview, URLs, and retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from db_helpers import FixedClock, fund_from_clearing, make_user, make_user_account
from pr_point.application.campaigns import (
    CampaignDraft,
    CampaignError,
    CampaignService,
    parse_target,
    verifier_mode_for,
)
from pr_point.application.earn import EarnService
from pr_point.application.settlement import SettlementService
from pr_point.application.target_preflight import (
    TargetPreflightError,
    TargetPreflightRequest,
    TargetPreflightService,
)
from pr_point.bot.handlers.advertise import _gateway
from pr_point.bot.screens import render_campaign_preview
from pr_point.core.config import Settings
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    SubmissionStatus,
    TaskStatus,
    TaskType,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import Campaign, CampaignFundingOperation, Task
from pr_point.infrastructure.db.models.task_execution import TaskAttempt, TaskSubmission
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.telegram import (
    ChatInfo,
    ChatMemberState,
    TelegramCallError,
    TelegramFailure,
)

VIEW_POST_URL = "https://t.me/testchannel/123"
CHAT_ID = -1001234567890


def draft(
    *,
    task_type: TaskType = TaskType.VIEW_POST,
    target: str = VIEW_POST_URL,
    gross: int = 100,
    budget: int = 600,
    countries: tuple[str, ...] = (),
    retention: int | None = None,
    verification: VerifierMode | None = None,
    instructions: str = "Open the post and confirm after the timer.",
) -> CampaignDraft:
    return CampaignDraft(
        task_type=task_type,
        target_raw=target,
        instructions=instructions,
        content_locale="ru",
        gross_cost_per_completion=gross,
        budget_total=budget,
        countries=countries,
        retention_days=retention,
        verification_mode=verification,
    )


async def funded_owner(session, telegram_id: int, amount: int = 1000):
    owner = await make_user(session, telegram_id)
    account_id = await make_user_account(session, owner.id)
    await fund_from_clearing(session, account_id, amount, key=f"phase7_fix_topup:{telegram_id}")
    return owner, account_id


async def account_balance(session, account_id: int) -> int:
    return (
        await session.execute(select(WalletAccount.balance).where(WalletAccount.id == account_id))
    ).scalar_one()


async def campaign_escrow(session, campaign_id: int) -> int:
    return (
        await session.execute(
            select(func.coalesce(WalletAccount.balance, 0)).where(
                WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                WalletAccount.owner_id == campaign_id,
                WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
            )
        )
    ).scalar_one_or_none() or 0


# ---------------------------------------------------------------- statistics


async def _start(session_factory, user_id: int, task_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
            user_id, task_id, ttl_minutes=30
        )


async def _release(session_factory, attempt_id: int, user_id: int, status, code: str) -> None:
    async with UnitOfWork(session_factory) as uow:
        await SettlementService(uow.session).release_attempt(
            attempt_id, status=status, failure_code=code, user_id=user_id
        )


async def test_statistics_distinguish_every_attempt_state(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 23001)
        owner_id = owner.id
        campaign = await CampaignService(uow.session).create_and_fund(
            owner_id, draft(budget=600), creation_key="stats-states"
        )
        campaign_id = campaign.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
        workers = [await make_user(uow.session, 23010 + index) for index in range(7)]
        worker_ids = [worker.id for worker in workers]

    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_ids[0], task_id, ttl_minutes=30)
        settled_attempt_id = start.attempt_id
    async with UnitOfWork(session_factory) as uow:
        await SettlementService(
            uow.session, clock=FixedClock(t0 + timedelta(seconds=11))
        ).settle_attempt(
            settled_attempt_id,
            user_id=worker_ids[0],
            verifier_result={"method": "timed_confirmation"},
        )

    attempt_ids: dict[str, int] = {}
    for name, worker_id, status, code in (
        ("failed", worker_ids[1], AttemptStatus.FAILED, "verifier_failed"),
        ("rejected", worker_ids[2], AttemptStatus.FAILED, "manual_reject:bad_screenshot"),
        ("expired", worker_ids[3], AttemptStatus.EXPIRED, "attempt_timeout"),
        ("cancelled", worker_ids[4], AttemptStatus.CANCELLED, "user_cancelled"),
    ):
        result = await _start(session_factory, worker_id, task_id)
        attempt_ids[name] = result.attempt_id
        await _release(session_factory, result.attempt_id, worker_id, status, code)

    for name, worker_id in (
        ("active", worker_ids[5]),
        ("review", worker_ids[6]),
    ):
        result = await _start(session_factory, worker_id, task_id)
        attempt_ids[name] = result.attempt_id

    async with UnitOfWork(session_factory) as uow:
        review_attempt = await uow.session.get(TaskAttempt, attempt_ids["review"])
        assert review_attempt is not None
        review_attempt.status = AttemptStatus.SUBMITTED
        for sequence in (1, 2):
            uow.session.add(
                TaskSubmission(
                    attempt_id=review_attempt.id,
                    task_id=task_id,
                    user_id=worker_ids[6],
                    sequence_no=sequence,
                    media_type="photo",
                    telegram_file_id=f"file-{sequence}",
                    telegram_file_unique_id=f"unique-{sequence}",
                    review_status=SubmissionStatus.PENDING_REVIEW,
                )
            )

    async with session_factory() as session:
        detail = await CampaignService(session).get_campaign(owner_id, campaign_id)
        summary = detail.summary

    assert summary.total_attempts == 7
    assert summary.completed_count == 1
    assert summary.active_attempts == 2
    assert summary.pending_reviews == 1
    assert summary.failed_attempts == 2
    assert summary.rejected_attempts == 1
    assert summary.expired_attempts == 1
    assert summary.cancelled_attempts == 1
    assert summary.remaining_capacity == 3
    assert summary.funded_total == 600
    assert summary.reserved == 200
    assert summary.spent == 100
    assert summary.refunded == 0
    assert summary.escrow_available == 300


async def test_statistics_for_empty_campaign_report_full_capacity(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 23002)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=500), creation_key="stats-empty"
        )
        owner_id = owner.id
        campaign_id = campaign.id
    async with session_factory() as session:
        summary = (await CampaignService(session).get_campaign(owner_id, campaign_id)).summary
    assert summary.total_attempts == 0
    assert summary.active_attempts == 0
    assert summary.remaining_capacity == 5
    assert summary.funded_total == 500
    assert summary.escrow_available == 500


async def test_cancellation_reports_refund_in_statistics(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 23003)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=400), creation_key="stats-refund"
        )
        owner_id = owner.id
        campaign_id = campaign.id
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).cancel(owner_id, campaign_id)
    async with session_factory() as session:
        summary = (await CampaignService(session).get_campaign(owner_id, campaign_id)).summary
    assert summary.refunded == 400
    assert summary.escrow_available == 0
    assert summary.spent == 0


# ------------------------------------------------------------------ preflight


class FakeGateway:
    def __init__(
        self,
        *,
        chat_type: str = "channel",
        username: str | None = "test_channel",
        member_status: str = "administrator",
        chat_error: TelegramFailure | None = None,
        member_error: TelegramFailure | None = None,
    ) -> None:
        self.chat_type = chat_type
        self.username = username
        self.member_status = member_status
        self.chat_error = chat_error
        self.member_error = member_error

    async def get_chat(self, chat_id: int) -> ChatInfo:
        if self.chat_error is not None:
            raise TelegramCallError(self.chat_error, method="getChat")
        return ChatInfo(
            chat_id=chat_id,
            chat_type=self.chat_type,
            title="Test channel",
            username=self.username,
            join_by_request=False,
        )

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
        if self.member_error is not None:
            raise TelegramCallError(self.member_error, method="getChatMember")
        return ChatMemberState(
            status=self.member_status,
            is_member=self.member_status in {"member", "administrator", "creator"},
            user_id=999,
            can_manage_chat=True,
        )

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberState:
        raise NotImplementedError

    async def get_user_chat_boosts(self, chat_id: int, user_id: int):
        raise NotImplementedError


def request(
    *,
    task_type: TaskType = TaskType.SUBSCRIBE_CHANNEL,
    chat_id: int = CHAT_ID,
    target_url: str | None = "https://t.me/test_channel",
    mode: VerifierMode = VerifierMode.AUTOMATIC,
) -> TargetPreflightRequest:
    return TargetPreflightRequest(
        task_type=task_type,
        chat_id=chat_id,
        target_url=target_url,
        verification_mode=mode,
    )


async def test_preflight_success_records_target_and_rights() -> None:
    gateway = FakeGateway()
    approval = await TargetPreflightService(
        gateway, reaction_updates_enabled=True, now=datetime(2026, 12, 3, tzinfo=UTC)
    ).verify(request())
    assert approval.chat_id == CHAT_ID
    assert approval.chat_type == "channel"
    assert approval.chat_username == "test_channel"
    assert approval.bot_status == "administrator"
    assert approval.bot_rights == ("can_manage_chat",)
    assert approval.checked_at == datetime(2026, 12, 3, tzinfo=UTC)


async def test_preflight_rejects_non_admin_bot() -> None:
    gateway = FakeGateway(member_status="member")
    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(gateway, reaction_updates_enabled=True).verify(request())
    assert exc.value.code == "bot_not_admin"


async def test_preflight_target_not_found_and_unavailable() -> None:
    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(chat_error=TelegramFailure.CHAT_NOT_FOUND),
            reaction_updates_enabled=True,
        ).verify(request())
    assert exc.value.code == "target_not_found"

    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(member_error=TelegramFailure.BOT_REMOVED),
            reaction_updates_enabled=True,
        ).verify(request())
    assert exc.value.code == "bot_not_member"


async def test_preflight_rejects_chat_type_and_url_mismatch() -> None:
    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(chat_type="group"), reaction_updates_enabled=True
        ).verify(request())
    assert exc.value.code == "target_type_mismatch"

    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(username="other_channel"), reaction_updates_enabled=True
        ).verify(request())
    assert exc.value.code == "target_url_mismatch"

    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(username=None), reaction_updates_enabled=True
        ).verify(request())
    assert exc.value.code == "target_url_mismatch"

    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(FakeGateway(), reaction_updates_enabled=True).verify(
            request(target_url="https://t.me/+privateInvite")
        )
    assert exc.value.code == "target_url_invalid"


async def test_preflight_reaction_gates_and_manual_mode() -> None:
    automatic = request(
        task_type=TaskType.REACTION,
        target_url="https://t.me/test_channel/123",
        mode=VerifierMode.AUTOMATIC,
    )
    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(FakeGateway(), reaction_updates_enabled=False).verify(
            automatic
        )
    assert exc.value.code == "reaction_updates_unavailable"

    approval = await TargetPreflightService(FakeGateway(), reaction_updates_enabled=True).verify(
        automatic
    )
    assert approval.task_type is TaskType.REACTION

    manual = request(
        task_type=TaskType.REACTION,
        target_url="https://t.me/test_channel/123",
        mode=VerifierMode.MANUAL,
    )
    approval = await TargetPreflightService(
        FakeGateway(member_status="member"), reaction_updates_enabled=False
    ).verify(manual)
    assert approval.verification_mode is VerifierMode.MANUAL


async def test_preflight_premium_boost_requires_admin() -> None:
    boost = request(
        task_type=TaskType.PREMIUM_BOOST,
        target_url="https://t.me/test_channel",
    )
    with pytest.raises(TargetPreflightError) as exc:
        await TargetPreflightService(
            FakeGateway(member_status="member"), reaction_updates_enabled=True
        ).verify(boost)
    assert exc.value.code == "bot_not_admin"

    approval = await TargetPreflightService(FakeGateway(), reaction_updates_enabled=True).verify(
        boost
    )
    assert approval.task_type is TaskType.PREMIUM_BOOST


def test_missing_bot_token_fails_closed_before_preflight() -> None:
    assert _gateway(None, object(), Settings(_env_file=None)) is None
    settings = Settings(_env_file=None, bot_token="123456789:" + "A" * 35)
    assert _gateway(None, object(), settings) is not None


async def _approval(now: datetime | None = None):
    return await TargetPreflightService(
        FakeGateway(), reaction_updates_enabled=True, now=now or datetime.now(UTC)
    ).verify(request())


async def test_missing_mismatched_and_expired_preflight_never_funds(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 23100)
        owner_id = owner.id
        campaign = await CampaignService(uow.session).create_draft(
            owner_id,
            draft(
                task_type=TaskType.SUBSCRIBE_CHANNEL,
                target=f"{CHAT_ID} https://t.me/test_channel",
                budget=100,
            ),
            creation_key="preflight-draft",
        )
        campaign_id = campaign.id

    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).confirm_draft(owner_id, campaign_id)
    assert exc.value.code == "preflight_required"

    wrong_chat = await TargetPreflightService(FakeGateway(), reaction_updates_enabled=True).verify(
        request(chat_id=CHAT_ID + 1)
    )
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).confirm_draft(
                owner_id, campaign_id, preflight=wrong_chat
            )
    assert exc.value.code == "preflight_mismatch"

    expired = await _approval(datetime.now(UTC) - timedelta(seconds=601))
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).confirm_draft(
                owner_id, campaign_id, preflight=expired
            )
    assert exc.value.code == "preflight_expired"

    async with session_factory() as session:
        stored = await session.get(Campaign, campaign_id)
        assert stored is not None and stored.status is CampaignStatus.DRAFT
        assert await account_balance(session, account_id) == 1000
        assert await campaign_escrow(session, campaign_id) == 0
        assert (
            await session.execute(select(func.count()).select_from(CampaignFundingOperation))
        ).scalar_one() == 0
        task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        assert task.status is TaskStatus.DRAFT


async def test_matching_preflight_funds_once_and_duplicates_are_idempotent(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 23101)
        owner_id = owner.id
        campaign = await CampaignService(uow.session).create_draft(
            owner_id,
            draft(
                task_type=TaskType.SUBSCRIBE_CHANNEL,
                target=f"{CHAT_ID} https://t.me/test_channel",
                budget=100,
            ),
            creation_key="preflight-ok",
        )
        campaign_id = campaign.id

    approval = await _approval()
    async with UnitOfWork(session_factory) as uow:
        funded = await CampaignService(uow.session).confirm_draft(
            owner_id, campaign_id, preflight=approval
        )
        assert funded.status is CampaignStatus.ACTIVE
    async with UnitOfWork(session_factory) as uow:
        again = await CampaignService(uow.session).confirm_draft(owner_id, campaign_id)
        assert again.status is CampaignStatus.ACTIVE
    async with session_factory() as session:
        assert await campaign_escrow(session, campaign_id) == 100
        assert await account_balance(session, account_id) == 900
        assert (
            await session.execute(select(func.count()).select_from(CampaignFundingOperation))
        ).scalar_one() == 1


# ------------------------------------------------------- verification preview


def test_automatic_verification_never_silently_downgrades() -> None:
    with pytest.raises(CampaignError) as exc:
        verifier_mode_for(
            TaskType.REACTION,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
        )
    assert exc.value.code == "verification_unavailable"
    assert (
        verifier_mode_for(
            TaskType.REACTION,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
            requested=VerifierMode.MANUAL,
        )
        is VerifierMode.MANUAL
    )

    with pytest.raises(CampaignError) as exc:
        verifier_mode_for(
            TaskType.WEB_APP,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
        )
    assert exc.value.code == "verification_unavailable"
    assert (
        verifier_mode_for(
            TaskType.WEB_APP,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
            requested=VerifierMode.MANUAL,
        )
        is VerifierMode.MANUAL
    )


def test_preview_uses_actual_target_not_the_title() -> None:
    target = f"{CHAT_ID} https://t.me/test_channel"
    preview = CampaignService(None).preview(
        draft(
            task_type=TaskType.SUBSCRIBE_CHANNEL,
            target=target,
            budget=500,
            retention=7,
            instructions="Join the channel and stay for a week.",
        )
    )
    assert preview.target_url == "https://t.me/test_channel"
    assert preview.title == "Join the channel and stay for a week."
    assert preview.verification_mode is VerifierMode.AUTOMATIC
    assert preview.platform_fee_total == 50
    assert "retention_informational" in preview.limitations

    rendered = render_campaign_preview(preview, "en")
    assert "https://t.me/test_channel" in rendered
    assert "Join the channel and stay for a week." in rendered
    assert "not verified yet" in rendered
    assert "Platform fee for the whole budget" in rendered
    assert "not enforced" in rendered


def test_retention_is_described_as_informational() -> None:
    preview = CampaignService(None).preview(draft(retention=7))
    assert preview.retention_days == 7
    assert "retention_informational" in preview.limitations
    for locale, phrase in (
        ("en", "informational"),
        ("ru", "для сведения"),
    ):
        rendered = render_campaign_preview(preview, locale)
        assert phrase in rendered.lower()


# ------------------------------------------------------------- target parsing


@pytest.mark.parametrize(
    ("task_type", "raw", "expected"),
    [
        (
            TaskType.SUBSCRIBE_CHANNEL,
            f"{CHAT_ID} https://t.me/PublicChannel",
            "https://t.me/PublicChannel",
        ),
        (
            TaskType.SUBSCRIBE_CHANNEL,
            f"{CHAT_ID}",
            None,
        ),
        (
            TaskType.SUBSCRIBE_GROUP,
            f"{CHAT_ID} https://t.me/PublicGroup",
            "https://t.me/PublicGroup",
        ),
        (
            TaskType.REACTION,
            f"{CHAT_ID} https://t.me/PublicChannel/123",
            "https://t.me/PublicChannel/123",
        ),
        (
            TaskType.PREMIUM_BOOST,
            f"{CHAT_ID} https://t.me/PublicChannel",
            "https://t.me/PublicChannel",
        ),
    ],
)
def test_public_chat_urls_are_accepted(task_type: TaskType, raw: str, expected: str | None) -> None:
    spec = parse_target(task_type, raw)
    assert spec.target_chat_id == CHAT_ID
    assert spec.target_url == expected


@pytest.mark.parametrize(
    "raw",
    [
        f"{CHAT_ID} https://t.me/+PrivateInvite",
        f"{CHAT_ID} https://t.me/joinchat/PrivateHash",
        f"{CHAT_ID} https://example.com/PublicChannel",
        f"{CHAT_ID} https://user:pass@t.me/PublicChannel",
        f"{CHAT_ID} https://t.me/PublicChannel/extra",
        f"{CHAT_ID} https://t.me/c/123456",
        f"{CHAT_ID} ftp://t.me/PublicChannel",
        f"{CHAT_ID} not-a-url",
        f"{CHAT_ID} https://t.me/Pub",
    ],
)
def test_invalid_chat_targets_are_rejected(raw: str) -> None:
    with pytest.raises(CampaignError):
        parse_target(TaskType.SUBSCRIBE_CHANNEL, raw)


def test_bot_action_requires_a_public_bot_username() -> None:
    spec = parse_target(TaskType.BOT_ACTION, "@ExampleBot")
    assert spec.target_bot_username == "ExampleBot"
    assert spec.target_url == "https://t.me/ExampleBot"
    assert parse_target(TaskType.BOT_ACTION, "https://t.me/AnotherBot").target_bot_username == (
        "AnotherBot"
    )
    for raw in (
        "@example_channel",
        "https://example.com/ExampleBot",
        "https://user:pass@t.me/ExampleBot",
        "https://t.me/+InviteOnly",
    ):
        with pytest.raises(CampaignError):
            parse_target(TaskType.BOT_ACTION, raw)


def test_view_post_stays_a_strict_public_post() -> None:
    spec = parse_target(TaskType.VIEW_POST, VIEW_POST_URL)
    assert spec.target_message_id == 123
    for raw in (
        "https://t.me/+PrivateInvite",
        "https://example.com/testchannel/123",
        "https://t.me/testchannel",
        "https://user:pass@t.me/testchannel/123",
    ):
        with pytest.raises(CampaignError):
            parse_target(TaskType.VIEW_POST, raw)


def test_web_app_origin_is_preserved() -> None:
    spec = parse_target(TaskType.WEB_APP, "https://example.com/mini-app?mode=earn")
    assert spec.web_app_url == "https://example.com/mini-app?mode=earn"
    assert spec.target_url == spec.web_app_url
    for raw in ("http://example.com/mini-app", "javascript:alert(1)", "not-a-url"):
        with pytest.raises(CampaignError):
            parse_target(TaskType.WEB_APP, raw)
