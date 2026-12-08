"""Real-PostgreSQL Phase 9 correction tests: ownership-aware history and levels.

The history read model must show every posted transaction that touches money the
user owns, project each transaction from the user's perspective, and exclude
purely internal escrow reclassification. The levels view must be data-driven and
work for custom level codes without a hardcoded whitelist.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import fund_from_clearing, make_campaign_task, make_user
from pr_point.application.campaign_finance import refund_unreserved_escrow
from pr_point.application.cheques import ChequeDraft, ChequeService
from pr_point.application.earn import EarnService
from pr_point.application.history import TransactionHistoryService
from pr_point.application.levels import get_levels_view
from pr_point.application.settlement import SettlementService
from pr_point.core.cheque_tokens import ChequeTokenCodec
from pr_point.domain.enums import (
    LedgerOperationType,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import Campaign
from pr_point.infrastructure.db.models.identity import Level
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

CODEC = ChequeTokenCodec("test-history-levels-secret-" + "y" * 32)


async def _campaign_fund(session, owner_id: int, campaign: Campaign, amount: int) -> int:
    ledger = WalletLedgerService(session)
    owner_account = await ledger.get_or_create_account(
        owner_type=WalletOwnerType.USER,
        owner_id=owner_id,
        account_type=WalletAccountType.USER_AVAILABLE,
    )
    escrow = await ledger.get_or_create_account(
        owner_type=WalletOwnerType.CAMPAIGN,
        owner_id=campaign.id,
        account_type=WalletAccountType.CAMPAIGN_ESCROW,
    )
    posting = await ledger.post(
        operation_type=LedgerOperationType.CAMPAIGN_FUND,
        idempotency_key=f"history-campaign-fund:{campaign.id}",
        reference_type="campaign",
        reference_id=campaign.id,
        description_code="campaign.fund",
        entries=(
            EntrySpec(account_id=owner_account.id, amount=-amount),
            EntrySpec(account_id=escrow.id, amount=amount),
        ),
        actor_user_id=owner_id,
    )
    return posting.transaction_id


async def _settle(session_factory, attempt_id: int, user_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await SettlementService(uow.session).settle_attempt(
            attempt_id,
            user_id=user_id,
            verifier_result={"result": "pass"},
        )


async def test_history_covers_owner_funding_settlement_refund_without_internal_rows(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        owner = await make_user(session, 26001)
        performer = await make_user(session, 26002)
        owner_account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=owner.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        await fund_from_clearing(session, owner_account.id, 300, key="history-owner-funding")
        campaign, task = await make_campaign_task(
            session,
            owner=owner,
            gross=100,
            max_completions=3,
            title="History campaign",
            fund=False,
        )
        await _campaign_fund(session, owner.id, campaign, 300)
        owner_id = owner.id
        performer_id = performer.id
        task_id = task.id
        campaign_id = campaign.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        attempt = await EarnService(uow.session).create_attempt(
            performer_id, task_id, ttl_minutes=30
        )

    # The reserve moved campaign escrow to attempt escrow but is internal to the
    # advertiser's own money and must never appear as a funding/settlement row.
    async with session_factory() as session:
        owner_page = await TransactionHistoryService(session).list_user_transactions(owner_id)
    owner_operations = [item.operation_type for item in owner_page.items]
    assert "attempt_reserve" not in owner_operations
    assert "attempt_release" not in owner_operations
    assert owner_page.total == 2

    await _settle(session_factory, attempt.attempt_id, performer_id)

    async with session_factory() as session:
        campaign_row = await session.get(Campaign, campaign_id)
        assert campaign_row is not None
        await refund_unreserved_escrow(session, campaign_row, actor_user_id=owner_id)
        await session.commit()

    async with session_factory() as session:
        owner_page = await TransactionHistoryService(session).list_user_transactions(owner_id)
        performer_page = await TransactionHistoryService(session).list_user_transactions(
            performer_id
        )

    by_operation = {item.operation_type: item for item in owner_page.items}
    assert owner_page.total == 4
    assert set(by_operation) == {
        "stars_topup",
        "campaign_fund",
        "attempt_settle",
        "campaign_refund",
    }
    # Funding, settlement and refund are shown from the user's balance or owned
    # escrow, never as a naive sum of both sides.
    assert by_operation["stars_topup"].amount == 300
    assert by_operation["campaign_fund"].amount == -300
    assert by_operation["attempt_settle"].amount == -100
    assert by_operation["campaign_refund"].amount == 200
    assert by_operation["campaign_fund"].reference_kind == "campaign"
    assert by_operation["campaign_fund"].reference_value == "History campaign"
    assert by_operation["attempt_settle"].reference_kind == "task"
    assert by_operation["attempt_settle"].reference_value == "History campaign"
    assert all(item.status == "posted" for item in owner_page.items)
    assert all(item.posted_at.tzinfo is not None for item in owner_page.items)
    assert all(not hasattr(item, "metadata_json") for item in owner_page.items)

    # The performer owns only the available balance: one settlement credit.
    assert performer_page.total == 1
    performer_item = performer_page.items[0]
    assert performer_item.operation_type == "attempt_settle"
    assert performer_item.amount == 90
    assert performer_item.reference_kind == "task"
    assert performer_item.reference_value == "History campaign"


async def test_history_covers_cheque_creation_claim_and_refund_per_side(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        creator = await make_user(session, 26101)
        claimant = await make_user(session, 26102)
        creator_account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=creator.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        await fund_from_clearing(session, creator_account.id, 100, key="history-cheque-funding")
        creator_id = creator.id
        claimant_id = claimant.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id, ChequeDraft(amount_total=100, activation_limit=2)
        )
        cheque_id = created.cheque.id
        code = created.code

    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)

    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).cancel(creator_id, cheque_id)

    async with session_factory() as session:
        creator_page = await TransactionHistoryService(session).list_user_transactions(creator_id)
        claimant_page = await TransactionHistoryService(session).list_user_transactions(claimant_id)

    creator_by_operation = {item.operation_type: item for item in creator_page.items}
    assert creator_page.total == 4
    assert set(creator_by_operation) == {
        "stars_topup",
        "cheque_create",
        "cheque_claim",
        "cheque_refund",
    }
    assert creator_by_operation["cheque_create"].amount == -100
    # The creator does not receive the claim; it leaves their owned cheque escrow.
    assert creator_by_operation["cheque_claim"].amount == -50
    assert creator_by_operation["cheque_refund"].amount == 50
    for item in creator_page.items:
        if item.operation_type.startswith("cheque_"):
            assert item.reference_kind == "cheque"
            assert item.reference_value == str(cheque_id)

    assert claimant_page.total == 1
    claim_item = claimant_page.items[0]
    assert claim_item.operation_type == "cheque_claim"
    assert claim_item.amount == 50
    assert claim_item.reference_kind == "cheque"
    assert claim_item.reference_value == str(cheque_id)


async def test_history_referral_reward_visible_and_accrual_excluded(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        referrer = await make_user(session, 26201)
        referred = await make_user(session, 26202, referred_by_user_id=referrer.id)
        owner = await make_user(session, 26203)
        _campaign, task = await make_campaign_task(
            session, owner=owner, gross=100, max_completions=3, fund=True
        )
        ledger = WalletLedgerService(session)
        clearing = await ledger.get_system_account(WalletAccountType.PAYMENT_CLEARING)
        marketing = await ledger.get_system_account(WalletAccountType.MARKETING_BUDGET)
        await ledger.post(
            operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
            idempotency_key="history-marketing-funding",
            reference_type="test_funding",
            reference_id=marketing.id,
            description_code="test.funding",
            entries=(
                EntrySpec(account_id=clearing.id, amount=-100),
                EntrySpec(account_id=marketing.id, amount=100),
            ),
        )
        referrer_id = referrer.id
        referred_id = referred.id
        task_id = task.id
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        attempt = await EarnService(uow.session).create_attempt(
            referred_id, task_id, ttl_minutes=30
        )
    await _settle(session_factory, attempt.attempt_id, referred_id)

    # System-only accrual entries stay invisible even if one is posted against
    # the same completion reference.
    async with session_factory() as session:
        ledger = WalletLedgerService(session)
        expense = await ledger.get_system_account(WalletAccountType.REFERRAL_EXPENSE)
        payable = await ledger.get_system_account(WalletAccountType.REFERRAL_PAYABLE)
        await ledger.post(
            operation_type=LedgerOperationType.REFERRAL_ACCRUAL,
            idempotency_key="history-referral-accrual",
            reference_type="task_completion",
            reference_id=999999,
            description_code="referral.reward.accrued",
            entries=(
                EntrySpec(account_id=expense.id, amount=-10),
                EntrySpec(account_id=payable.id, amount=10),
            ),
        )
        await session.commit()

    async with session_factory() as session:
        page = await TransactionHistoryService(session).list_user_transactions(referrer_id)

    assert page.total == 1
    item = page.items[0]
    assert item.operation_type == "referral_reward"
    assert item.amount == 9
    assert item.reference_kind is None
    assert all(entry.operation_type != "referral_accrual" for entry in page.items)


async def test_history_pagination_is_deterministic_and_deduplicated(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 26301)
        account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        for index in range(12):
            await fund_from_clearing(session, account.id, 5, key=f"history-page-funding:{index}")
        user_id = user.id
        await session.commit()

    async with session_factory() as session:
        first = await TransactionHistoryService(session).list_user_transactions(
            user_id, page=1, page_size=5
        )
        first_again = await TransactionHistoryService(session).list_user_transactions(
            user_id, page=1, page_size=5
        )
        second = await TransactionHistoryService(session).list_user_transactions(
            user_id, page=2, page_size=5
        )
        third = await TransactionHistoryService(session).list_user_transactions(
            user_id, page=3, page_size=5
        )

    assert first.total == 12
    assert first.pages == 3
    assert [item.transaction_id for item in first.items] == [
        item.transaction_id for item in first_again.items
    ]
    seen = [item.transaction_id for page in (first, second, third) for item in page.items]
    assert len(seen) == 12
    assert len(set(seen)) == 12
    assert seen == sorted(seen, reverse=True)
    assert all(item.amount == 5 for item in first.items + second.items + third.items)


async def test_levels_view_orders_active_levels_and_computes_progress(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 26401)
        levels = list(
            (
                await session.execute(
                    select(Level)
                    .where(Level.is_active.is_(True))
                    .order_by(Level.sort_order, Level.threshold_completed_tasks)
                )
            )
            .scalars()
            .all()
        )
        assert [level.code for level in levels] == [
            "starter",
            "bronze",
            "silver",
            "gold",
            "platinum",
        ]
        bronze = next(level for level in levels if level.code == "bronze")
        user.completed_tasks_count = 12
        user.current_level_id = bronze.id

        view = await get_levels_view(session, user)

    assert [entry.code for entry in view.levels] == [
        "starter",
        "bronze",
        "silver",
        "gold",
        "platinum",
    ]
    assert view.current_code == "bronze"
    assert view.current_name_key == "level.bronze.name"
    assert view.next_code == "silver"
    assert view.next_name_key == "level.silver.name"
    assert view.next_threshold == 50
    assert view.completed_tasks == 12
    assert view.remaining_to_next == 38
    # Bronze starts at 10 and silver at 50: (12 - 10) / (50 - 10) = 5%.
    assert view.progress_percent == 5
    assert view.is_max is False
    assert [entry.is_current for entry in view.levels] == [False, True, False, False, False]
    assert [entry.is_next for entry in view.levels] == [False, False, True, False, False]
    assert all(entry.description_key == f"level.{entry.code}.description" for entry in view.levels)


async def test_levels_view_supports_custom_codes_max_state_and_inactive_exclusion(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with session_factory() as session:
        user = await make_user(session, 26501)
        platinum = (
            await session.execute(select(Level).where(Level.code == "platinum"))
        ).scalar_one()
        gold = (await session.execute(select(Level).where(Level.code == "gold"))).scalar_one()
        custom = Level(
            code="legendary",
            name_message_key="level.legendary.name",
            description_message_key="level.legendary.description",
            threshold_completed_tasks=2000,
            sort_order=5,
            benefits={"priority_support": True},
            is_active=True,
        )
        session.add(custom)
        await session.flush()

        try:
            user.completed_tasks_count = 2500
            user.current_level_id = custom.id
            max_view = await get_levels_view(session, user)
            assert max_view.current_code == "legendary"
            assert max_view.current_name_key == "level.legendary.name"
            assert max_view.next_code is None
            assert max_view.remaining_to_next is None
            assert max_view.progress_percent == 100
            assert max_view.is_max is True
            custom_view = next(entry for entry in max_view.levels if entry.code == "legendary")
            assert custom_view.benefits == {"priority_support": True}
            assert custom_view.name_key == "level.legendary.name"

            # A persisted level that no longer matches an active row falls back
            # to the highest reached active threshold.
            gold.is_active = False
            await session.flush()
            user.completed_tasks_count = 60
            user.current_level_id = platinum.id
            fallback_view = await get_levels_view(session, user)
            assert "gold" not in [entry.code for entry in fallback_view.levels]
            # The persisted platinum row is still active and remains current.
            assert fallback_view.current_code == "platinum"

            user.current_level_id = None
            threshold_view = await get_levels_view(session, user)
            assert threshold_view.current_code == "silver"
            assert threshold_view.next_code == "platinum"
        finally:
            gold.is_active = True
            await session.delete(custom)
            await session.commit()
