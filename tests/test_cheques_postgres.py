"""Phase 8 real-PostgreSQL concurrency tests.

Each scenario runs against separate sessions and real row locks. Repeated
iterations catch lock-order or idempotency regressions that a single run can
miss. These tests require ``PR_POINT_TEST_DATABASE_URL``.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select, text
from tests.db_helpers import fund_from_clearing, make_user, make_user_account

from pr_point.application.cheques import (
    ChequeDraft,
    ChequeError,
    ChequeService,
    expire_due_cheques,
)
from pr_point.core.cheque_tokens import ChequeTokenCodec
from pr_point.domain.enums import (
    ChequeStatus,
    LedgerOperationType,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.cheque import Cheque, ChequeClaim
from pr_point.infrastructure.db.models.wallet import LedgerTransaction, WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

SECRET = "test-cheque-secret-" + "x" * 32
CODEC = ChequeTokenCodec(SECRET)
ITERATIONS = 3


async def _make_creator_and_claimants(session_factory, *, count: int, amount: int):
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 8001)
        creator_account_id = await make_user_account(uow.session, creator.id)
        await fund_from_clearing(
            uow.session,
            creator_account_id,
            amount,
            key=f"concurrency-fund:{uuid.uuid4()}",
        )
        claimants = []
        for index in range(count):
            user = await make_user(uow.session, 8100 + index)
            claimants.append(user)
        return creator.id, creator_account_id, [(user.id, user.telegram_id) for user in claimants]


async def _create(session_factory, creator_id: int, amount: int, limit: int):
    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id, ChequeDraft(amount_total=amount, activation_limit=limit)
        )
        return created.cheque.id, created.code, created.cheque.escrow_account_id


async def _claim(session_factory, code: str, user_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=user_id)


async def _cancel(session_factory, creator_id: int, cheque_id: int):
    async with UnitOfWork(session_factory) as uow:
        return await ChequeService(uow.session, codec=CODEC).cancel(creator_id, cheque_id)


async def _claim_many(session_factory, code: str, user_ids: list[int]):
    return await asyncio.gather(
        *[_claim(session_factory, code, user_id) for user_id in user_ids],
        return_exceptions=True,
    )


async def _balance(session, account_id: int) -> int:
    account = await session.get(WalletAccount, account_id)
    assert account is not None
    return account.balance


async def _user_balance(session, user_id: int) -> int:
    account = await WalletLedgerService(session).get_or_create_account(
        owner_type=WalletOwnerType.USER,
        owner_id=user_id,
        account_type=WalletAccountType.USER_AVAILABLE,
    )
    return account.balance


async def _claim_count(session, cheque_id: int) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(ChequeClaim).where(ChequeClaim.cheque_id == cheque_id)
        )
    ).scalar_one()


@pytest.mark.parametrize("iteration", range(ITERATIONS))
async def test_last_activation_has_exactly_one_winner(clean_db, session_factory, iteration) -> None:
    creator_id, _, claimants = await _make_creator_and_claimants(
        session_factory, count=2, amount=10
    )
    cheque_id, code, escrow_id = await _create(session_factory, creator_id, 10, 1)

    results = await _claim_many(session_factory, code, [user_id for user_id, _ in claimants])
    successes = [result for result in results if not isinstance(result, BaseException)]
    failures = [result for result in results if isinstance(result, ChequeError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == "cheque_exhausted"

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.activation_count == 1
        assert cheque.status is ChequeStatus.FULLY_CLAIMED
        assert await _balance(session, escrow_id) == 0
        assert await _claim_count(session, cheque_id) == 1


@pytest.mark.parametrize("iteration", range(ITERATIONS))
async def test_over_capacity_never_exceeds_activation_limit(
    clean_db, session_factory, iteration
) -> None:
    creator_id, _, claimants = await _make_creator_and_claimants(
        session_factory, count=5, amount=30
    )
    cheque_id, code, escrow_id = await _create(session_factory, creator_id, 30, 3)

    results = await _claim_many(session_factory, code, [user_id for user_id, _ in claimants])
    successes = [result for result in results if not isinstance(result, BaseException)]
    failures = [result for result in results if isinstance(result, ChequeError)]
    assert len(successes) == 3
    assert len(failures) == 2
    assert {failure.code for failure in failures} == {"cheque_exhausted"}

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.activation_count == 3
        assert cheque.status is ChequeStatus.FULLY_CLAIMED
        assert await _balance(session, escrow_id) == 0
        assert await _claim_count(session, cheque_id) == 3


@pytest.mark.parametrize("iteration", range(ITERATIONS))
async def test_duplicate_claim_request_credits_once(clean_db, session_factory, iteration) -> None:
    creator_id, _, claimants = await _make_creator_and_claimants(
        session_factory, count=1, amount=30
    )
    claimant_id, _ = claimants[0]
    cheque_id, code, escrow_id = await _create(session_factory, creator_id, 30, 3)

    results = await asyncio.gather(
        *[_claim(session_factory, code, claimant_id) for _ in range(5)],
        return_exceptions=True,
    )
    successes = [result for result in results if not isinstance(result, BaseException)]
    assert len(successes) == 5
    assert sum(1 for result in successes if result.duplicate) == 4
    assert sum(1 for result in successes if result.already_claimed) == 4

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.activation_count == 1
        assert cheque.status is ChequeStatus.PARTIALLY_CLAIMED
        assert await _balance(session, escrow_id) == 20
        assert await _user_balance(session, claimant_id) == 10
        assert await _claim_count(session, cheque_id) == 1
        ledger_claims = (
            await session.execute(
                select(func.count())
                .select_from(LedgerTransaction)
                .where(LedgerTransaction.operation_type == LedgerOperationType.CHEQUE_CLAIM)
            )
        ).scalar_one()
        assert ledger_claims == 1


@pytest.mark.parametrize("iteration", range(ITERATIONS))
async def test_claim_and_cancel_preserve_total_value(clean_db, session_factory, iteration) -> None:
    creator_id, creator_account_id, claimants = await _make_creator_and_claimants(
        session_factory, count=1, amount=100
    )
    claimant_id, _ = claimants[0]
    cheque_id, code, escrow_id = await _create(session_factory, creator_id, 100, 2)

    await asyncio.gather(
        _claim(session_factory, code, claimant_id),
        _cancel(session_factory, creator_id, cheque_id),
        return_exceptions=True,
    )

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.status is ChequeStatus.CANCELLED
        assert await _balance(session, escrow_id) == 0
        claims = await _claim_count(session, cheque_id)
        creator_balance = await _balance(session, creator_account_id)
        claimant_balance = await _user_balance(session, claimant_id)
        assert claims in {0, 1}
        assert creator_balance + claimant_balance == 100
        assert creator_balance == 100 - claims * cheque.amount_per_activation


@pytest.mark.parametrize("iteration", range(ITERATIONS))
async def test_claim_and_expiry_refund_exactly_once(clean_db, session_factory, iteration) -> None:
    creator_id, creator_account_id, claimants = await _make_creator_and_claimants(
        session_factory, count=1, amount=100
    )
    claimant_id, _ = claimants[0]
    cheque_id, code, escrow_id = await _create(session_factory, creator_id, 100, 2)

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE cheques SET created_at = clock_timestamp() - interval '2 days', "
                "expires_at = clock_timestamp() - interval '1 minute' WHERE id = :id"
            ),
            {"id": cheque_id},
        )
        await session.commit()

    await asyncio.gather(
        _claim(session_factory, code, claimant_id),
        expire_due_cheques(session_factory),
        return_exceptions=True,
    )

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.status is ChequeStatus.EXPIRED
        assert await _balance(session, escrow_id) == 0
        assert await _balance(session, creator_account_id) == 100
        assert await _claim_count(session, cheque_id) == 0
        refunds = (
            await session.execute(
                select(func.count())
                .select_from(LedgerTransaction)
                .where(
                    LedgerTransaction.operation_type == LedgerOperationType.CHEQUE_REFUND,
                    LedgerTransaction.reference_id == cheque_id,
                )
            )
        ).scalar_one()
        assert refunds == 1
