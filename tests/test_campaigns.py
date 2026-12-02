"""Phase 7 campaign funding, lifecycle, statistics, and financial invariants."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from db_helpers import FixedClock, fund_from_clearing, make_user, make_user_account
from pr_point.application.campaigns import (
    CampaignDraft,
    CampaignError,
    CampaignService,
)
from pr_point.application.earn import CampaignExhaustedError, EarnService
from pr_point.application.settlement import SettlementService
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    TaskStatus,
    TaskType,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import (
    Campaign,
    CampaignFundingOperation,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.task_execution import TaskAttempt, TaskCompletion
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

VIEW_POST_URL = "https://t.me/testchannel/123"


def draft(
    *,
    task_type: TaskType = TaskType.VIEW_POST,
    target: str = VIEW_POST_URL,
    gross: int = 100,
    budget: int = 1000,
    premium: bool = False,
    countries: tuple[str, ...] = (),
    retention: int | None = None,
) -> CampaignDraft:
    return CampaignDraft(
        task_type=task_type,
        target_raw=target,
        instructions="Open the post and confirm after the timer.",
        content_locale="ru",
        gross_cost_per_completion=gross,
        budget_total=budget,
        premium_only=premium,
        countries=countries,
        retention_days=retention,
    )


async def funded_owner(session, telegram_id: int, amount: int = 1000):
    owner = await make_user(session, telegram_id)
    account_id = await make_user_account(session, owner.id)
    await fund_from_clearing(session, account_id, amount, key=f"phase7_topup:{telegram_id}")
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


def test_preview_shows_gross_reward_and_capacity() -> None:
    preview = CampaignService(None).preview(draft())
    assert preview.gross_cost_per_completion == 100
    assert preview.platform_fee == 10
    assert preview.performer_reward == 90
    assert preview.completions == 10
    assert preview.budget_total == 1000
    assert preview.platform_fee_total == 100
    assert preview.reserve_total == 1000
    assert "timed_confirmation" in preview.limitations


def test_preview_rejects_budget_remainder_and_limits() -> None:
    with pytest.raises(CampaignError) as exc:
        CampaignService(None).preview(draft(budget=105))
    assert exc.value.code == "budget_not_multiple"
    with pytest.raises(CampaignError) as exc:
        CampaignService(None).preview(draft(gross=1001))
    assert exc.value.code == "invalid_gross"
    with pytest.raises(CampaignError) as exc:
        CampaignService(None).preview(draft(budget=1_000_001))
    assert exc.value.code == "invalid_budget"


async def test_create_and_fund_moves_exact_budget_to_escrow(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21001)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="confirm-1"
        )
        campaign_id = campaign.id
        owner_id = owner.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
        assert campaign.status is CampaignStatus.ACTIVE
        assert task.status is TaskStatus.ACTIVE
        assert await account_balance(uow.session, account_id) == 0
        assert await campaign_escrow(uow.session, campaign_id) == 1000

    async with session_factory() as session:
        funding = (
            await session.execute(
                select(CampaignFundingOperation).where(
                    CampaignFundingOperation.campaign_id == campaign_id
                )
            )
        ).scalar_one()
        assert funding.status == "confirmed"
        assert funding.amount == 1000
        assert funding.ledger_transaction_id is not None
        assert (
            await session.execute(select(Campaign).where(Campaign.id == campaign_id))
        ).scalar_one().owner_id == owner_id
        assert (
            await session.execute(select(Task).where(Task.id == task_id))
        ).scalar_one().max_completions == 10


async def test_duplicate_confirmation_is_idempotent(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21002)
        owner_id = owner.id
    async with UnitOfWork(session_factory) as uow:
        first = await CampaignService(uow.session).create_and_fund(
            owner_id, draft(), creation_key="same-key"
        )
        first_id = first.id
    async with UnitOfWork(session_factory) as uow:
        second = await CampaignService(uow.session).create_and_fund(
            owner_id, draft(), creation_key="same-key"
        )
        assert second.id == first_id
    async with session_factory() as session:
        assert (await session.execute(select(func.count()).select_from(Campaign))).scalar_one() == 1
        assert (
            await session.execute(select(func.count()).select_from(CampaignFundingOperation))
        ).scalar_one() == 1
        assert await account_balance(session, account_id) == 0


async def test_insufficient_balance_rolls_back_everything(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21003, amount=50)
        owner_id = owner.id
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).create_and_fund(
                owner_id, draft(budget=100), creation_key="no-money"
            )
    assert exc.value.code == "insufficient_balance"
    async with session_factory() as session:
        assert (await session.execute(select(func.count()).select_from(Campaign))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Task))).scalar_one() == 0
        assert await account_balance(session, account_id) == 50


async def test_draft_is_invisible_and_unfunded(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21004)
        worker = await make_user(uow.session, 21005)
        campaign = await CampaignService(uow.session).create_draft(
            owner.id, draft(), creation_key="draft-key"
        )
        campaign_id = campaign.id
        assert campaign.status is CampaignStatus.DRAFT
        assert await account_balance(uow.session, account_id) == 1000
        assert await campaign_escrow(uow.session, campaign_id) == 0
        page = await EarnService(uow.session, view_confirm_secret="secret").list_page(
            worker.id, "view_post"
        )
        assert page.total == 0


async def test_pause_hides_and_resume_restores_listing(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 21006)
        worker = await make_user(uow.session, 21007)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="pause-key"
        )
        owner_id = owner.id
        worker_id = worker.id
        campaign_id = campaign.id
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).pause(owner_id, campaign_id)
        assert result.changed
        assert result.status == "paused"
        assert (
            await uow.session.execute(select(Task.status).where(Task.campaign_id == campaign_id))
        ).scalar_one() is TaskStatus.PAUSED
        page = await EarnService(uow.session, view_confirm_secret="secret").list_page(
            worker_id, "view_post"
        )
        assert page.total == 0
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).resume(owner_id, campaign_id)
        assert result.changed
        assert result.status == "active"
        page = await EarnService(uow.session, view_confirm_secret="secret").list_page(
            worker_id, "view_post"
        )
        assert page.total == 1


async def test_terminal_campaign_cannot_resume(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 21008)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="terminal-key"
        )
        owner_id = owner.id
        campaign_id = campaign.id
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).cancel(owner_id, campaign_id)
    with pytest.raises(CampaignError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).resume(owner_id, campaign_id)
    assert exc.value.code == "campaign_not_resumable"


async def test_cancel_refunds_unreserved_once(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21009)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="cancel-key"
        )
        owner_id = owner.id
        campaign_id = campaign.id
        assert await account_balance(uow.session, account_id) == 0
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).cancel(owner_id, campaign_id)
        assert result.changed
        assert result.refunded == 1000
        assert result.status == "cancelled"
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).cancel(owner_id, campaign_id)
        assert not result.changed
        assert result.refunded == 0
    async with session_factory() as session:
        assert await account_balance(session, account_id) == 1000
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 1
        assert await campaign_escrow(session, campaign_id) == 0


async def test_cancel_keeps_active_reservation_and_refunds_after_release(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 21010)
        worker = await make_user(uow.session, 21011)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=100), creation_key="reserved-cancel"
        )
        owner_id = owner.id
        worker_id = worker.id
        campaign_id = campaign.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
            worker_id, task_id, ttl_minutes=30
        )
        attempt_id = start.attempt_id
        assert await campaign_escrow(uow.session, campaign_id) == 0
    async with UnitOfWork(session_factory) as uow:
        result = await CampaignService(uow.session).cancel(owner_id, campaign_id)
        assert result.pending
        assert result.status == "draining"
        assert result.refunded == 0
        campaign = await uow.session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.DRAINING
    async with UnitOfWork(session_factory) as uow:
        release = await SettlementService(uow.session).release_attempt(
            attempt_id,
            status=AttemptStatus.FAILED,
            failure_code="cancelled_campaign",
            user_id=worker_id,
        )
        assert release.released
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.CANCELLED
        assert await campaign_escrow(session, campaign_id) == 0
        assert await account_balance(session, account_id) == 1000
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 1


async def test_owner_only_campaign_access(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 21012)
        other = await make_user(uow.session, 21013)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="owner-only"
        )
        other_id = other.id
        campaign_id = campaign.id
    with pytest.raises(CampaignError) as exc:
        async with session_factory() as session:
            await CampaignService(session).get_campaign(other_id, campaign_id)
    assert exc.value.code == "campaign_not_found"
    async with session_factory() as session:
        page = await CampaignService(session).list_campaigns(other_id)
        assert page.total == 0


async def test_statistics_report_budget_reserved_spent_and_refunded(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 21014)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="stats-key"
        )
        owner_id = owner.id
        campaign_id = campaign.id
    async with session_factory() as session:
        detail = await CampaignService(session).get_campaign(owner_id, campaign_id)
        assert detail.summary.budget_total == 1000
        assert detail.summary.escrow_available == 1000
        assert detail.summary.completed_count == 0
        assert detail.summary.refunded == 0


# --------------------------------------------------------------------- races


async def _confirm(session_factory, owner_id: int, key: str):
    async with UnitOfWork(session_factory) as uow:
        return await CampaignService(uow.session).create_and_fund(
            owner_id, draft(), creation_key=key
        )


async def _start(session_factory, user_id: int, task_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await EarnService(uow.session, view_confirm_secret="secret").create_attempt(
            user_id, task_id, ttl_minutes=30
        )


async def test_concurrent_duplicate_confirmation_funds_once(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 22001)
        owner_id = owner.id
    results = await asyncio.gather(
        _confirm(session_factory, owner_id, "race-confirm"),
        _confirm(session_factory, owner_id, "race-confirm"),
        return_exceptions=True,
    )
    assert all(not isinstance(result, BaseException) for result in results)
    assert results[0].id == results[1].id
    async with session_factory() as session:
        assert (await session.execute(select(func.count()).select_from(Campaign))).scalar_one() == 1
        assert (
            await session.execute(select(func.count()).select_from(CampaignFundingOperation))
        ).scalar_one() == 1
        assert await account_balance(session, account_id) == 0


async def test_concurrent_last_capacity_start(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 22002)
        first = await make_user(uow.session, 22003)
        second = await make_user(uow.session, 22004)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=100), creation_key="capacity-key"
        )
        campaign_id = campaign.id
        first_id = first.id
        second_id = second.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
    results = await asyncio.gather(
        _start(session_factory, first_id, task_id),
        _start(session_factory, second_id, task_id),
        return_exceptions=True,
    )
    successes = [result for result in results if not isinstance(result, BaseException)]
    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], CampaignExhaustedError)
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(TaskAttempt))
        ).scalar_one() == 1


async def test_pause_start_race_never_overspends(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 22005)
        worker = await make_user(uow.session, 22006)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=200), creation_key="pause-race"
        )
        owner_id = owner.id
        worker_id = worker.id
        campaign_id = campaign.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id

    async def pause():
        async with UnitOfWork(session_factory) as uow:
            return await CampaignService(uow.session).pause(owner_id, campaign_id)

    await asyncio.gather(
        pause(),
        _start(session_factory, worker_id, task_id),
        return_exceptions=True,
    )
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status in {CampaignStatus.ACTIVE, CampaignStatus.PAUSED}
        balance = await account_balance(session, account_id)
        escrow = await campaign_escrow(session, campaign_id)
        reserved = (
            await session.execute(
                select(func.coalesce(func.sum(TaskAttempt.reserved_amount), 0)).where(
                    TaskAttempt.status.in_(
                        [
                            AttemptStatus.STARTED,
                            AttemptStatus.WAITING,
                            AttemptStatus.SUBMITTED,
                            AttemptStatus.PENDING_RETENTION,
                        ]
                    )
                )
            )
        ).scalar_one()
        # 1000 was funded to the owner; the campaign budget is 200. Every Point
        # is either back on the owner balance, still in campaign escrow, or
        # held by an active attempt reservation.
        assert balance + escrow + reserved == 1000


async def test_cancel_start_race_leaves_no_stranded_escrow(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 22007)
        worker = await make_user(uow.session, 22008)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=200), creation_key="cancel-race"
        )
        owner_id = owner.id
        worker_id = worker.id
        campaign_id = campaign.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id

    async def cancel():
        async with UnitOfWork(session_factory) as uow:
            return await CampaignService(uow.session).cancel(owner_id, campaign_id)

    await asyncio.gather(
        cancel(),
        _start(session_factory, worker_id, task_id),
        return_exceptions=True,
    )
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status in {CampaignStatus.DRAINING, CampaignStatus.CANCELLED}
    # Resolve anything that started, then let the worker-style finalizer close it.
    async with session_factory() as session:
        attempt_ids = list(
            (
                await session.execute(
                    select(TaskAttempt.id).where(
                        TaskAttempt.task_id == task_id,
                        TaskAttempt.status.in_(
                            [
                                AttemptStatus.STARTED,
                                AttemptStatus.WAITING,
                                AttemptStatus.SUBMITTED,
                                AttemptStatus.PENDING_RETENTION,
                            ]
                        ),
                    )
                )
            ).scalars()
        )
    for attempt_id in attempt_ids:
        async with UnitOfWork(session_factory) as uow:
            await SettlementService(uow.session).release_attempt(
                attempt_id, status=AttemptStatus.FAILED, failure_code="cancel_race"
            )
    async with UnitOfWork(session_factory) as uow:
        await CampaignService(uow.session).finalize_cancellation(owner_id, campaign_id)
    async with session_factory() as session:
        campaign = await session.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status is CampaignStatus.CANCELLED
        assert await campaign_escrow(session, campaign_id) == 0
        # The owner funded 1000 and committed a 200 budget; the whole budget
        # returns after cancellation, leaving the original 1000.
        assert await account_balance(session, account_id) == 1000


async def test_concurrent_duplicate_cancellation_refunds_once(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, account_id = await funded_owner(uow.session, 22009)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(), creation_key="dup-cancel"
        )
        owner_id = owner.id
        campaign_id = campaign.id

    async def cancel():
        async with UnitOfWork(session_factory) as uow:
            return await CampaignService(uow.session).cancel(owner_id, campaign_id)

    await asyncio.gather(cancel(), cancel(), return_exceptions=True)
    async with session_factory() as session:
        assert await account_balance(session, account_id) == 1000
        assert (
            await session.execute(select(func.count()).select_from(CampaignRefundOperation))
        ).scalar_one() == 1


async def test_concurrent_settlement_creates_one_completion(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        owner, _ = await funded_owner(uow.session, 22010)
        worker = await make_user(uow.session, 22011)
        campaign = await CampaignService(uow.session).create_and_fund(
            owner.id, draft(budget=100), creation_key="settle-race"
        )
        campaign_id = campaign.id
        worker_id = worker.id
        task = (
            await uow.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalar_one()
        task_id = task.id
    t0 = datetime.now(UTC)
    async with UnitOfWork(session_factory) as uow:
        start = await EarnService(
            uow.session, view_confirm_secret="secret", clock=FixedClock(t0)
        ).create_attempt(worker_id, task_id, ttl_minutes=30)
        attempt_id = start.attempt_id
    ready = FixedClock(t0 + timedelta(seconds=11))

    async def settle():
        async with UnitOfWork(session_factory) as uow:
            return await SettlementService(uow.session, clock=ready).settle_attempt(
                attempt_id,
                user_id=worker_id,
                verifier_result={"method": "timed_confirmation"},
            )

    results = await asyncio.gather(settle(), settle(), return_exceptions=True)
    assert all(not isinstance(result, BaseException) for result in results)
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(TaskCompletion))
        ).scalar_one() == 1
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.completed_count == 1
        settlement_count = (
            await session.execute(
                select(func.count())
                .select_from(TaskCompletion)
                .where(TaskCompletion.attempt_id == attempt_id)
            )
        ).scalar_one()
        assert settlement_count == 1
