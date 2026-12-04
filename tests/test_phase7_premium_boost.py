"""Phase 7 compatibility: explicit manual verification for Premium Boost."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from db_helpers import fund_from_clearing, make_campaign_task, make_user, make_user_account
from pr_point.application.campaigns import (
    CampaignDraft,
    CampaignError,
    CampaignService,
    verifier_mode_for,
)
from pr_point.application.earn import EarnService
from pr_point.application.submissions import SubmissionForbiddenError, SubmissionService
from pr_point.application.target_preflight import (
    TargetPreflightApproval,
    TargetPreflightError,
    TargetPreflightRequest,
    TargetPreflightService,
)
from pr_point.bot.handlers.advertise import _step_sequence
from pr_point.bot.screens import render_campaign_preview, wizard_verification_keyboard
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
from pr_point.infrastructure.db.models.campaign import (
    Campaign,
    CampaignFundingOperation,
    Task,
)
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    TaskSubmission,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.telegram import ChatInfo, ChatMemberState

CHAT_ID = -1001234567890
CHAT_URL = "https://t.me/test_channel"
TARGET = f"{CHAT_ID} {CHAT_URL}"


class FakeGateway:
    def __init__(self, *, member_status: str = "administrator") -> None:
        self.member_status = member_status

    async def get_chat(self, chat_id: int) -> ChatInfo:
        return ChatInfo(
            chat_id=chat_id,
            chat_type="channel",
            title="Test channel",
            username="test_channel",
            join_by_request=False,
        )

    async def get_bot_chat_member(self, chat_id: int) -> ChatMemberState:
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


def draft(*, mode: VerifierMode | None, budget: int = 200) -> CampaignDraft:
    return CampaignDraft(
        task_type=TaskType.PREMIUM_BOOST,
        target_raw=TARGET,
        instructions="Boost the channel, then send a screenshot.",
        content_locale="ru",
        gross_cost_per_completion=100,
        budget_total=budget,
        verification_mode=mode,
    )


async def preflight(
    *, mode: VerifierMode, member_status: str = "administrator"
) -> TargetPreflightApproval:
    return await TargetPreflightService(
        FakeGateway(member_status=member_status),
        reaction_updates_enabled=True,
        now=datetime.now(UTC),
    ).verify(
        TargetPreflightRequest(
            task_type=TaskType.PREMIUM_BOOST,
            chat_id=CHAT_ID,
            target_url=CHAT_URL,
            verification_mode=mode,
        )
    )


async def funded_owner(session, telegram_id: int, amount: int = 1000):
    owner = await make_user(session, telegram_id)
    account_id = await make_user_account(session, owner.id)
    await fund_from_clearing(session, account_id, amount, key=f"pb_topup:{telegram_id}")
    return owner, account_id


async def balance(
    session,
    *,
    owner_type: WalletOwnerType,
    owner_id: int,
    account_type: WalletAccountType,
) -> int:
    value = (
        await session.execute(
            select(WalletAccount.balance).where(
                WalletAccount.owner_type == owner_type,
                WalletAccount.owner_id == owner_id,
                WalletAccount.account_type == account_type,
            )
        )
    ).scalar_one_or_none()
    return int(value or 0)


async def count(session, model) -> int:
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


# --------------------------------------------------------------- mode choice


def test_verifier_mode_for_premium_boost_respects_explicit_choice() -> None:
    automatic = verifier_mode_for(
        TaskType.PREMIUM_BOOST,
        reaction_updates_enabled=False,
        web_app_auto_enabled=False,
    )
    assert automatic is VerifierMode.AUTOMATIC
    assert (
        verifier_mode_for(
            TaskType.PREMIUM_BOOST,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
            requested=VerifierMode.AUTOMATIC,
        )
        is VerifierMode.AUTOMATIC
    )
    assert (
        verifier_mode_for(
            TaskType.PREMIUM_BOOST,
            reaction_updates_enabled=False,
            web_app_auto_enabled=False,
            requested=VerifierMode.MANUAL,
        )
        is VerifierMode.MANUAL
    )
    for unsupported in (VerifierMode.WEB_APP, VerifierMode.TIMED_CONFIRMATION):
        with pytest.raises(CampaignError) as exc:
            verifier_mode_for(
                TaskType.PREMIUM_BOOST,
                reaction_updates_enabled=False,
                web_app_auto_enabled=False,
                requested=unsupported,
            )
        assert exc.value.code == "invalid_verification_mode"


# ------------------------------------------------------- preflight behaviour


async def test_automatic_premium_boost_with_admin_preflight_funds(
    clean_db, session_factory
) -> None:
    approval = await preflight(mode=VerifierMode.AUTOMATIC, member_status="administrator")
    assert approval.bot_status == "administrator"
    assert approval.verification_mode is VerifierMode.AUTOMATIC

    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 24000)
        campaign = await CampaignService(uow.session).create_draft(
            owner.id, draft(mode=VerifierMode.AUTOMATIC), creation_key="pb-auto-admin"
        )
        owner_id = owner.id
        campaign_id = campaign.id

    async with UnitOfWork(session_factory) as uow:
        funded = await CampaignService(uow.session).confirm_draft(
            owner_id, campaign_id, preflight=approval
        )
        assert funded.status is CampaignStatus.ACTIVE
        assert funded.verification_mode is VerifierMode.AUTOMATIC

    async with session_factory() as session:
        task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        assert task.verifier_mode is VerifierMode.AUTOMATIC
        assert task.status is TaskStatus.ACTIVE
        assert await count(session, CampaignFundingOperation) == 1
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 200
        )


async def test_automatic_premium_boost_without_admin_cannot_fund(clean_db, session_factory) -> None:
    with pytest.raises(TargetPreflightError) as exc:
        await preflight(mode=VerifierMode.AUTOMATIC, member_status="member")
    assert exc.value.code == "bot_not_admin"

    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 24001)
        campaign = await CampaignService(uow.session).create_draft(
            owner.id, draft(mode=VerifierMode.AUTOMATIC), creation_key="pb-auto-no-admin"
        )
        owner_id = owner.id
        campaign_id = campaign.id

    fabricated = TargetPreflightApproval(
        task_type=TaskType.PREMIUM_BOOST,
        chat_id=CHAT_ID,
        target_url=CHAT_URL,
        verification_mode=VerifierMode.AUTOMATIC,
        chat_type="channel",
        chat_username="test_channel",
        bot_status="member",
        checked_at=datetime.now(UTC),
    )
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).confirm_draft(
                owner_id, campaign_id, preflight=fabricated
            )
    assert exc.value.code == "preflight_mismatch"

    async with session_factory() as session:
        stored = await session.get(Campaign, campaign_id)
        task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        assert stored is not None and stored.status is CampaignStatus.DRAFT
        assert task.status is TaskStatus.DRAFT
        assert await count(session, CampaignFundingOperation) == 0
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 0
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.USER,
                owner_id=owner_id,
                account_type=WalletAccountType.USER_AVAILABLE,
            )
            == 1000
        )


async def test_manual_premium_boost_without_admin_preflight_succeeds() -> None:
    approval = await preflight(mode=VerifierMode.MANUAL, member_status="member")
    assert approval.verification_mode is VerifierMode.MANUAL
    assert approval.bot_status == "member"
    assert approval.chat_id == CHAT_ID


async def test_manual_premium_boost_campaign_funding_and_earn_listing(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _account_id = await funded_owner(uow.session, 24002)
        campaign = await CampaignService(uow.session).create_draft(
            owner.id, draft(mode=VerifierMode.MANUAL), creation_key="pb-manual"
        )
        owner_id = owner.id
        campaign_id = campaign.id

    approval = await preflight(mode=VerifierMode.MANUAL, member_status="member")
    async with UnitOfWork(session_factory) as uow:
        funded = await CampaignService(uow.session).confirm_draft(
            owner_id, campaign_id, preflight=approval
        )
        assert funded.status is CampaignStatus.ACTIVE
        assert funded.verification_mode is VerifierMode.MANUAL

    async with UnitOfWork(session_factory) as uow:
        premium = await make_user(uow.session, 24003, is_premium=True)
        premium_id = premium.id

    async with session_factory() as session:
        task = (
            await session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        assert task.verifier_mode is VerifierMode.MANUAL
        assert task.status is TaskStatus.ACTIVE
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 200
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.USER,
                owner_id=owner_id,
                account_type=WalletAccountType.USER_AVAILABLE,
            )
            == 800
        )
        page = await EarnService(session).list_page(premium_id, "premium_boost")
        assert page.total == 1
        assert page.items[0].verifier_mode == VerifierMode.MANUAL.value


def test_wizard_exposes_both_premium_boost_choices() -> None:
    assert "verification" in _step_sequence("premium_boost", None)
    keyboard = wizard_verification_keyboard(
        "en", 7001, automatic_available=True, task_type="premium_boost"
    )
    labels = [button.text for row in keyboard.inline_keyboard for button in row]
    packed = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert any("getUserChatBoosts" in label for label in labels)
    assert any("Manual screenshot review" in label for label in labels)
    assert any(":automatic:" in data for data in packed)
    assert any(":manual:" in data for data in packed)


def test_preview_reflects_selected_premium_boost_mode() -> None:
    automatic = CampaignService(None).preview(draft(mode=VerifierMode.AUTOMATIC))
    assert automatic.verification_mode is VerifierMode.AUTOMATIC
    assert "premium_boost_api" in automatic.limitations
    assert "premium_boost_manual" not in automatic.limitations
    automatic_text = render_campaign_preview(automatic, "en")
    assert "getUserChatBoosts" in automatic_text
    assert "Telegram API" in automatic_text

    manual = CampaignService(None).preview(draft(mode=VerifierMode.MANUAL))
    assert manual.verification_mode is VerifierMode.MANUAL
    assert "manual_review" in manual.limitations
    assert "premium_boost_manual" in manual.limitations
    assert "premium_boost_api" not in manual.limitations
    assert "bot_admin_required" not in manual.limitations
    manual_en = render_campaign_preview(manual, "en")
    manual_ru = render_campaign_preview(manual, "ru")
    assert "manual screenshot review" in manual_en
    assert "does not check the boost through the Telegram API" in manual_en
    assert "ручная проверка скриншота" in manual_ru


# ------------------------------------------------ manual evidence and review


async def _manual_campaign(session_factory, *, owner_tid: int):
    async with session_factory() as session:
        owner = await make_user(session, owner_tid)
        worker = await make_user(session, owner_tid + 1, is_premium=True)
        stranger = await make_user(session, owner_tid + 2)
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            task_type=TaskType.PREMIUM_BOOST,
            verifier_mode=VerifierMode.MANUAL,
            gross=100,
            max_completions=2,
        )
        await session.commit()
        return (
            owner.id,
            worker.id,
            stranger.id,
            campaign.id,
            task.id,
        )


async def test_manual_premium_boost_submission_creates_pending_review(
    clean_db, session_factory
) -> None:
    _, worker_id, _, campaign_id, task_id = await _manual_campaign(session_factory, owner_tid=24010)
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session).create_attempt(worker_id, task_id)

    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="pb-file-1",
            file_unique_id="pb-unique-1",
            caption="boosted",
        )
    assert submitted.status == SubmissionStatus.PENDING_REVIEW.value

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        submission = await session.get(TaskSubmission, submitted.submission_id)
        assert attempt is not None and attempt.status is AttemptStatus.SUBMITTED
        assert submission is not None
        assert submission.review_status is SubmissionStatus.PENDING_REVIEW
        # The reservation is still held while review is pending.
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.ATTEMPT,
                owner_id=started.attempt_id,
                account_type=WalletAccountType.ATTEMPT_ESCROW,
            )
            == 100
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 100
        )


async def test_manual_premium_boost_approval_settles_exactly_once(
    clean_db, session_factory
) -> None:
    owner_id, worker_id, _, campaign_id, task_id = await _manual_campaign(
        session_factory, owner_tid=24020
    )
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="pb-file-2",
            file_unique_id="pb-unique-2",
        )

    async with UnitOfWork(session_factory) as uow:
        approved = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=True,
        )
    assert approved.status == SubmissionStatus.APPROVED.value
    assert approved.settlement is not None
    assert approved.settlement.reward_points == 90

    async with UnitOfWork(session_factory) as uow:
        repeated = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=True,
        )
    assert repeated.duplicate and repeated.settlement is None

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None and attempt.status is AttemptStatus.SETTLED
        assert await count(session, TaskCompletion) == 1
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.USER,
                owner_id=worker_id,
                account_type=WalletAccountType.USER_AVAILABLE,
            )
            == 90
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 100
        )


async def test_manual_premium_boost_rejection_releases_exactly_once(
    clean_db, session_factory
) -> None:
    owner_id, worker_id, _, campaign_id, task_id = await _manual_campaign(
        session_factory, owner_tid=24030
    )
    async with UnitOfWork(session_factory) as uow:
        started = await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="pb-file-3",
            file_unique_id="pb-unique-3",
        )

    async with UnitOfWork(session_factory) as uow:
        rejected = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=False,
            reason_code="not_completed",
        )
    assert rejected.status == SubmissionStatus.REJECTED.value
    assert rejected.release is not None and rejected.release.released

    async with UnitOfWork(session_factory) as uow:
        repeated = await SubmissionService(uow.session).review(
            submission_id=submitted.submission_id,
            reviewer_user_id=owner_id,
            approve=False,
            reason_code="not_completed",
        )
    assert repeated.duplicate and repeated.release is None

    async with session_factory() as session:
        attempt = await session.get(TaskAttempt, started.attempt_id)
        assert attempt is not None and attempt.status is AttemptStatus.FAILED
        assert (attempt.failure_code or "").startswith("manual_reject:")
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.ATTEMPT,
                owner_id=started.attempt_id,
                account_type=WalletAccountType.ATTEMPT_ESCROW,
            )
            == 0
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 200
        )
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.USER,
                owner_id=worker_id,
                account_type=WalletAccountType.USER_AVAILABLE,
            )
            == 0
        )


async def test_duplicate_manual_premium_boost_confirmation_funds_once(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 24040)
        campaign = await CampaignService(uow.session).create_draft(
            owner.id, draft(mode=VerifierMode.MANUAL), creation_key="pb-duplicate"
        )
        owner_id = owner.id
        campaign_id = campaign.id

    approval = await preflight(mode=VerifierMode.MANUAL, member_status="member")
    async with UnitOfWork(session_factory) as uow:
        first = await CampaignService(uow.session).confirm_draft(
            owner_id, campaign_id, preflight=approval
        )
        assert first.status is CampaignStatus.ACTIVE
    async with UnitOfWork(session_factory) as uow:
        second = await CampaignService(uow.session).confirm_draft(owner_id, campaign_id)
        assert second.status is CampaignStatus.ACTIVE

    async with session_factory() as session:
        assert await count(session, CampaignFundingOperation) == 1
        assert (
            await balance(
                session,
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign_id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            == 200
        )


async def test_stranger_cannot_review_premium_boost_submission(clean_db, session_factory) -> None:
    _, worker_id, stranger_id, _, task_id = await _manual_campaign(session_factory, owner_tid=24050)
    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).create_attempt(worker_id, task_id)
    async with UnitOfWork(session_factory) as uow:
        submitted = await SubmissionService(uow.session).submit_manual_evidence(
            user_id=worker_id,
            task_id=task_id,
            media_type="photo",
            file_id="pb-file-4",
            file_unique_id="pb-unique-4",
        )

    with pytest.raises(SubmissionForbiddenError):
        async with UnitOfWork(session_factory) as uow:
            await SubmissionService(uow.session).review(
                submission_id=submitted.submission_id,
                reviewer_user_id=stranger_id,
                approve=True,
            )

    async with session_factory() as session:
        submission = await session.get(TaskSubmission, submitted.submission_id)
        assert submission is not None
        assert submission.review_status is SubmissionStatus.PENDING_REVIEW
        assert await count(session, TaskSubmission) == 1
