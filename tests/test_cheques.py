"""Phase 8 cheque tests: validation, funding, claims, refunds, and secrecy."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text
from tests.db_helpers import fund_from_clearing, make_user, make_user_account

from pr_point.application.cheques import (
    ChequeDraft,
    ChequeError,
    ChequeService,
)
from pr_point.core.cheque_tokens import (
    CHEQUE_CODE_LENGTH,
    ChequeTokenCodec,
    ChequeTokenError,
    generate_cheque_code,
    normalize_cheque_code,
)
from pr_point.domain.enums import (
    ChequeStatus,
    LedgerOperationType,
    UserStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.cheque import Cheque, ChequeClaim
from pr_point.infrastructure.db.models.wallet import LedgerTransaction, WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

SECRET = "test-cheque-secret-" + "x" * 32
CODEC = ChequeTokenCodec(SECRET)


async def _fund(session, user_id: int, amount: int) -> int:
    account_id = await make_user_account(session, user_id)
    await fund_from_clearing(
        session,
        account_id,
        amount,
        key=f"cheque-test-fund:{user_id}:{uuid.uuid4()}",
    )
    return account_id


async def _balance(session, account_id: int) -> int:
    account = await session.get(WalletAccount, account_id)
    assert account is not None
    return account.balance


# --------------------------------------------------------------------- tokens


def test_code_generation_is_telegram_safe_and_high_entropy() -> None:
    codes = {generate_cheque_code() for _ in range(64)}
    assert len(codes) == 64
    for code in codes:
        assert len(code) == CHEQUE_CODE_LENGTH
        assert normalize_cheque_code(code) == code
        assert set(code) <= set("abcdefghijklmnopqrstuvwxyz234567")


@pytest.mark.parametrize("raw", [None, "", "short", "0" * 32, "!" * 32, "a" * 31, "a" * 33])
def test_invalid_codes_are_rejected(raw: str | None) -> None:
    assert normalize_cheque_code(raw) is None


def test_codec_digest_is_keyed_and_deterministic() -> None:
    code = generate_cheque_code()
    assert CODEC.digest(code) == CODEC.digest(code.upper())
    other = ChequeTokenCodec("another-secret-" + "y" * 32)
    assert CODEC.digest(code) != other.digest(code)
    assert code.encode("ascii") not in CODEC.digest(code)


def test_codec_ciphertext_roundtrip_and_plaintext_absence() -> None:
    code = generate_cheque_code()
    payload = CODEC.encrypt(code)
    assert code.encode("ascii") not in payload
    assert CODEC.decrypt(payload) == code
    with pytest.raises(ChequeTokenError):
        ChequeTokenCodec("another-secret-" + "y" * 32).decrypt(payload)
    with pytest.raises(ChequeTokenError):
        CODEC.decrypt(b"short")


def test_sealed_state_roundtrip_hides_the_code() -> None:
    code = generate_cheque_code()
    sealed = CODEC.seal_for_state(code)
    assert isinstance(sealed, str)
    assert code not in sealed
    assert CODEC.unseal_from_state(sealed) == code
    with pytest.raises(ChequeTokenError):
        CODEC.unseal_from_state("not-base64!")


def test_claim_token_is_bound_to_cheque_user_and_time() -> None:
    token = CODEC.claim_token(cheque_id=7, user_id=11, issued=1000)
    assert CODEC.valid_claim_token(token, cheque_id=7, user_id=11, issued=1000)
    assert not CODEC.valid_claim_token(token, cheque_id=8, user_id=11, issued=1000)
    assert not CODEC.valid_claim_token(token, cheque_id=7, user_id=12, issued=1000)
    assert not CODEC.valid_claim_token(token, cheque_id=7, user_id=11, issued=1001)
    assert not CODEC.valid_claim_token("x" * 24, cheque_id=7, user_id=11, issued=1000)


def test_short_secret_fails_closed() -> None:
    with pytest.raises(ChequeTokenError):
        ChequeTokenCodec("too-short")


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "draft",
    [
        ChequeDraft(amount_total=9, activation_limit=1),
        ChequeDraft(amount_total=10, activation_limit=0),
        ChequeDraft(amount_total=10, activation_limit=3),
        ChequeDraft(amount_total=1_000_001, activation_limit=1),
        ChequeDraft(amount_total=10, activation_limit=1, expires_in_days=0),
        ChequeDraft(amount_total=10, activation_limit=1, expires_in_days=91),
    ],
)
def test_invalid_drafts_are_rejected(draft: ChequeDraft) -> None:
    with pytest.raises(ChequeError):
        ChequeService._validate_draft(draft)


def test_valid_draft_calculates_exact_split() -> None:
    per_activation, days = ChequeService._validate_draft(ChequeDraft(100, 4))
    assert per_activation == 25
    assert days == 30


# -------------------------------------------------------------------- funding


async def test_funding_reserves_escrow_and_duplicate_code_is_idempotent(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9001)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id, ChequeDraft(amount_total=100, activation_limit=2)
        )
        cheque_id = created.cheque.id
        code = created.code
        escrow_id = created.cheque.escrow_account_id

    async with session_factory() as session:
        assert await _balance(session, creator_account_id) == 0
        assert await _balance(session, escrow_id) == 100
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.status is ChequeStatus.ACTIVE
        assert cheque.activation_count == 0
        assert cheque.amount_per_activation == 50

    async with UnitOfWork(session_factory) as uow:
        duplicate = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id,
            ChequeDraft(amount_total=100, activation_limit=2),
            code=code,
        )
        assert duplicate.duplicate is True
        assert duplicate.cheque.id == cheque_id

    async with session_factory() as session:
        assert await _balance(session, creator_account_id) == 0
        assert await _balance(session, escrow_id) == 100


async def test_insufficient_balance_rejects_without_rows(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9002)
        await _fund(uow.session, creator.id, 9)
        creator_id = creator.id

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).create_cheque(
                creator_id, ChequeDraft(amount_total=10, activation_limit=1)
            )
    assert exc.value.code == "cheque_insufficient_balance"

    async with session_factory() as session:
        assert (await session.execute(select(Cheque))).scalars().all() == []


async def test_restricted_creator_is_rejected(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9003)
        await _fund(uow.session, creator.id, 100)
        creator.status = UserStatus.RESTRICTED
        creator_id = creator.id

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).create_cheque(
                creator_id, ChequeDraft(amount_total=10, activation_limit=1)
            )
    assert exc.value.code == "cheque_creator_inactive"


# --------------------------------------------------------------------- claims


async def _create_cheque(
    session_factory, creator_id: int, amount: int, limit: int
) -> tuple[int, str]:
    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id, ChequeDraft(amount_total=amount, activation_limit=limit)
        )
        return created.cheque.id, created.code


async def test_claim_transfers_one_activation_and_duplicate_is_idempotent(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9101)
        claimant = await make_user(uow.session, 9102)
        await _fund(uow.session, creator.id, 100)
        creator_id, claimant_id = creator.id, claimant.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 100, 2)

    async with UnitOfWork(session_factory) as uow:
        outcome = await ChequeService(uow.session, codec=CODEC).claim_by_code(
            code, user_id=claimant_id
        )
        assert outcome.amount == 50
        assert outcome.activation_count == 1
        assert outcome.status is ChequeStatus.PARTIALLY_CLAIMED
        assert outcome.duplicate is False

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert await _balance(session, cheque.escrow_account_id) == 50
        claimant_account = await WalletLedgerService(session).get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=claimant_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        assert claimant_account.balance == 50

    async with UnitOfWork(session_factory) as uow:
        duplicate = await ChequeService(uow.session, codec=CODEC).claim_by_code(
            code, user_id=claimant_id
        )
        assert duplicate.duplicate is True
        assert duplicate.already_claimed is True
        assert duplicate.amount == 50

    async with session_factory() as session:
        claims = (
            (await session.execute(select(ChequeClaim).where(ChequeClaim.cheque_id == cheque_id)))
            .scalars()
            .all()
        )
        assert len(claims) == 1
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert await _balance(session, cheque.escrow_account_id) == 50


async def test_self_claim_and_exhausted_claim_are_rejected(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9201)
        first = await make_user(uow.session, 9202)
        second = await make_user(uow.session, 9203)
        await _fund(uow.session, creator.id, 10)
        creator_id, first_id, second_id = creator.id, first.id, second.id

    _, code = await _create_cheque(session_factory, creator_id, 10, 1)

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=creator_id)
    assert exc.value.code == "cheque_self_claim"

    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=first_id)

    # A retry after the last activation is still the claimant's own row, not a
    # fresh exhausted claim.
    async with UnitOfWork(session_factory) as uow:
        duplicate = await ChequeService(uow.session, codec=CODEC).claim_by_code(
            code, user_id=first_id
        )
    assert duplicate.duplicate is True
    assert duplicate.already_claimed is True

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=second_id)
    assert exc.value.code == "cheque_exhausted"


async def test_expired_claim_refunds_remainder(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9301)
        claimant = await make_user(uow.session, 9302)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id, claimant_id = creator.id, claimant.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 100, 2)
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE cheques SET created_at = clock_timestamp() - interval '2 days', "
                "expires_at = clock_timestamp() - interval '1 minute' WHERE id = :id"
            ),
            {"id": cheque_id},
        )
        await session.commit()

    async with UnitOfWork(session_factory) as uow:
        outcome = await ChequeService(uow.session, codec=CODEC).claim_by_code(
            code, user_id=claimant_id
        )
        assert outcome.expired is True
        assert outcome.refunded == 100

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.status is ChequeStatus.EXPIRED
        assert await _balance(session, cheque.escrow_account_id) == 0
        assert await _balance(session, creator_account_id) == 100

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)
    assert exc.value.code == "cheque_expired"


async def test_restricted_claimant_is_rejected(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9401)
        claimant = await make_user(uow.session, 9402)
        await _fund(uow.session, creator.id, 10)
        claimant.status = UserStatus.RESTRICTED
        creator_id, claimant_id = creator.id, claimant.id

    _, code = await _create_cheque(session_factory, creator_id, 10, 1)

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)
    assert exc.value.code == "cheque_claimant_inactive"


# --------------------------------------------------------------- cancel/refund


async def test_cancel_refunds_only_unclaimed_remainder_and_is_idempotent(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9501)
        claimant = await make_user(uow.session, 9502)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id, claimant_id = creator.id, claimant.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 100, 2)
    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)

    async with UnitOfWork(session_factory) as uow:
        outcome = await ChequeService(uow.session, codec=CODEC).cancel(creator_id, cheque_id)
        assert outcome.refunded == 50
        assert outcome.status is ChequeStatus.CANCELLED

    async with UnitOfWork(session_factory) as uow:
        duplicate = await ChequeService(uow.session, codec=CODEC).cancel(creator_id, cheque_id)
        assert duplicate.duplicate is True
        assert duplicate.refunded == 0

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.cancelled_at is not None
        assert cheque.cancel_reason_code == "creator_cancelled"
        assert await _balance(session, cheque.escrow_account_id) == 0
        assert await _balance(session, creator_account_id) == 50

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=9503)
    assert exc.value.code == "cheque_cancelled"


async def test_fully_claimed_cheque_cannot_be_cancelled(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9601)
        claimant = await make_user(uow.session, 9602)
        await _fund(uow.session, creator.id, 10)
        creator_id, claimant_id = creator.id, claimant.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 10, 1)
    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).cancel(creator_id, cheque_id)
    assert exc.value.code == "cheque_fully_claimed"


async def test_creator_cannot_cancel_another_creators_cheque(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9701)
        other = await make_user(uow.session, 9702)
        await _fund(uow.session, creator.id, 10)
        creator_id, other_id = creator.id, other.id

    cheque_id, _ = await _create_cheque(session_factory, creator_id, 10, 1)

    with pytest.raises(ChequeError) as exc:
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).cancel(other_id, cheque_id)
    assert exc.value.code == "cheque_not_found"


# ------------------------------------------------------------------- secrecy


async def test_code_is_not_stored_in_plaintext_or_ledger_metadata(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9801)
        await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 100, 2)

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.code_hash == CODEC.digest(code)
        assert code.encode("ascii") not in cheque.code_hash
        assert code.encode("ascii") not in cheque.code_ciphertext
        assert CODEC.decrypt(cheque.code_ciphertext) == code

        transactions = (
            await session.execute(
                select(LedgerTransaction).where(
                    LedgerTransaction.operation_type == LedgerOperationType.CHEQUE_CREATE
                )
            )
        ).scalars()
        for transaction in transactions:
            assert code not in str(transaction.metadata_json)
            assert code not in (transaction.idempotency_key or "")


async def test_creator_list_and_detail_include_link(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9901)
        other = await make_user(uow.session, 9902)
        await _fund(uow.session, creator.id, 100)
        creator_id, other_id = creator.id, other.id

    cheque_id, code = await _create_cheque(session_factory, creator_id, 100, 2)

    async with UnitOfWork(session_factory) as uow:
        service = ChequeService(uow.session, codec=CODEC)
        items = await service.list_creator_cheques(creator_id)
        assert len(items) == 1
        assert items[0].code == code
        assert items[0].remaining_amount == 100
        detail = await service.get_creator_cheque(creator_id, cheque_id)
        assert detail.code == code

    with pytest.raises(ChequeError):
        async with UnitOfWork(session_factory) as uow:
            await ChequeService(uow.session, codec=CODEC).get_creator_cheque(other_id, cheque_id)


async def test_expiry_worker_refunds_due_cheques_once(clean_db, session_factory) -> None:
    from pr_point.application.cheques import expire_due_cheques

    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9951)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    cheque_id, _ = await _create_cheque(session_factory, creator_id, 100, 2)
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE cheques SET created_at = clock_timestamp() - interval '2 days', "
                "expires_at = clock_timestamp() - interval '1 minute' WHERE id = :id"
            ),
            {"id": cheque_id},
        )
        await session.commit()

    assert await expire_due_cheques(session_factory) == 1
    assert await expire_due_cheques(session_factory) == 0

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.status is ChequeStatus.EXPIRED
        assert await _balance(session, cheque.escrow_account_id) == 0
        assert await _balance(session, creator_account_id) == 100
