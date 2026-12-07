"""Phase 8 cheque tests: validation, funding, claims, refunds, and secrecy."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text

from db_helpers import fund_from_clearing, make_user, make_user_account
from pr_point.application.cheques import (
    ChequeDraft,
    ChequeError,
    ChequeService,
)
from pr_point.core.cheque_tokens import (
    CHEQUE_CODE_LENGTH,
    CHEQUE_LEGACY_KEY_VERSION,
    ChequeKeyError,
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
V1_SECRET = "test-cheque-secret-v1-" + "w" * 32
V2_SECRET = "test-cheque-secret-v2-" + "y" * 32
HIGH_SECRET = "test-cheque-secret-high-" + "h" * 32
WRONG_SECRET = "test-cheque-secret-wrong-" + "z" * 32
CODEC = ChequeTokenCodec(SECRET)
V1_CODEC = ChequeTokenCodec(keys={1: V1_SECRET}, active_version=1)
V2_CODEC = ChequeTokenCodec(keys={2: V2_SECRET}, active_version=2)
HIGH_CODEC = ChequeTokenCodec(keys={32768: HIGH_SECRET}, active_version=32768)
MAX_CODEC = ChequeTokenCodec(keys={65535: HIGH_SECRET}, active_version=65535)
ROTATED_CODEC = ChequeTokenCodec(keys={0: SECRET, 1: V1_SECRET, 2: V2_SECRET}, active_version=2)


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


def test_legacy_version_derivation_is_unchanged_by_rotation() -> None:
    code = generate_cheque_code()
    assert ROTATED_CODEC.digest(code, version=0) == CODEC.digest(code)
    legacy_payload = CODEC.encrypt(code)
    assert ROTATED_CODEC.decrypt(legacy_payload, version=0) == code
    assert ROTATED_CODEC.active_version == 2


def test_key_versions_are_domain_separated_even_with_the_same_secret() -> None:
    code = generate_cheque_code()
    same_material = ChequeTokenCodec(keys={0: SECRET, 1: SECRET}, active_version=1)
    assert same_material.digest(code, version=0) != same_material.digest(code, version=1)
    payload = same_material.encrypt(code, version=0)
    with pytest.raises(ChequeTokenError):
        same_material.decrypt(payload, version=1)
    assert same_material.claim_token(
        cheque_id=1, user_id=2, issued=3, version=0
    ) != same_material.claim_token(cheque_id=1, user_id=2, issued=3, version=1)


def test_unknown_key_version_fails_closed_without_leaking_material() -> None:
    code = generate_cheque_code()
    with pytest.raises(ChequeKeyError) as excinfo:
        ROTATED_CODEC.digest(code, version=9)
    assert "9" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)
    assert V2_SECRET not in str(excinfo.value)
    with pytest.raises(ChequeKeyError):
        ROTATED_CODEC.encrypt(code, version=9)
    with pytest.raises(ChequeKeyError):
        ROTATED_CODEC.claim_token(cheque_id=1, user_id=2, issued=3, version=9)
    with pytest.raises(ChequeKeyError):
        ChequeTokenCodec(keys={1: V2_SECRET}, active_version=9)


def test_wrong_key_or_tampered_ciphertext_never_returns_plaintext() -> None:
    code = generate_cheque_code()
    payload = V2_CODEC.encrypt(code)
    with pytest.raises(ChequeTokenError):
        CODEC.decrypt(payload, version=0)
    with pytest.raises(ChequeTokenError):
        ChequeTokenCodec(keys={2: WRONG_SECRET}, active_version=2).decrypt(payload, version=2)
    tampered = bytearray(payload)
    tampered[-1] ^= 0x01
    with pytest.raises(ChequeTokenError):
        V2_CODEC.decrypt(bytes(tampered), version=2)


def test_sealed_wizard_state_survives_rotation_and_keeps_its_version() -> None:
    code = generate_cheque_code()
    sealed = V2_CODEC.seal_for_state(code)
    recovered, version = ROTATED_CODEC.unseal_state(sealed)
    assert (recovered, version) == (code, 2)
    legacy_sealed = CODEC.seal_for_state(code)
    legacy_recovered, legacy_version = ROTATED_CODEC.unseal_state(legacy_sealed)
    assert (legacy_recovered, legacy_version) == (code, CHEQUE_LEGACY_KEY_VERSION)


def test_claim_token_accepts_retained_versions_after_rotation() -> None:
    token = V2_CODEC.claim_token(cheque_id=7, user_id=11, issued=1000)
    assert ROTATED_CODEC.valid_claim_token(token, cheque_id=7, user_id=11, issued=1000)
    assert not ROTATED_CODEC.valid_claim_token(token, cheque_id=7, user_id=11, issued=1001)
    legacy_token = CODEC.claim_token(cheque_id=7, user_id=11, issued=1000)
    assert ROTATED_CODEC.valid_claim_token(legacy_token, cheque_id=7, user_id=11, issued=1000)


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


async def _create_with_codec(
    session_factory,
    creator_id: int,
    amount: int,
    limit: int,
    *,
    codec: ChequeTokenCodec,
    code: str | None = None,
    key_version: int | None = None,
) -> tuple[int, str]:
    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=codec).create_cheque(
            creator_id,
            ChequeDraft(amount_total=amount, activation_limit=limit),
            code=code,
            key_version=key_version,
        )
        return created.cheque.id, created.code


async def test_v1_cheque_remains_claimable_under_active_v2(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9201)
        claimant = await make_user(uow.session, 9202)
        await _fund(uow.session, creator.id, 100)
        creator_id, claimant_id = creator.id, claimant.id

    cheque_id, code = await _create_with_codec(session_factory, creator_id, 100, 2, codec=V1_CODEC)

    async with UnitOfWork(session_factory) as uow:
        outcome = await ChequeService(uow.session, codec=ROTATED_CODEC).claim_by_code(
            code, user_id=claimant_id
        )
        assert outcome.amount == 50
        assert outcome.duplicate is False

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None
        assert cheque.code_key_version == 1
        assert cheque.status is ChequeStatus.PARTIALLY_CLAIMED


async def test_new_cheques_use_active_version_and_legacy_links_keep_working(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9211)
        first_claimant = await make_user(uow.session, 9212)
        second_claimant = await make_user(uow.session, 9213)
        await _fund(uow.session, creator.id, 200)
        creator_id = creator.id
        first_id, second_id = first_claimant.id, second_claimant.id

    legacy_id, legacy_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=CODEC
    )
    current_id, current_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=ROTATED_CODEC
    )

    async with session_factory() as session:
        legacy = await session.get(Cheque, legacy_id)
        current = await session.get(Cheque, current_id)
        assert legacy is not None and legacy.code_key_version == 0
        assert current is not None and current.code_key_version == 2
        assert legacy.code_hash == ROTATED_CODEC.digest(legacy_code, version=0)
        assert current.code_hash == ROTATED_CODEC.digest(current_code, version=2)

    async with UnitOfWork(session_factory) as uow:
        service = ChequeService(uow.session, codec=ROTATED_CODEC)
        assert (await service.claim_by_code(legacy_code, user_id=first_id)).amount == 100
        assert (await service.claim_by_code(current_code, user_id=second_id)).amount == 100


async def test_creator_detail_decrypts_retained_version_after_rotation(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9221)
        await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    cheque_id, code = await _create_with_codec(session_factory, creator_id, 100, 1, codec=V1_CODEC)

    async with UnitOfWork(session_factory) as uow:
        detail = await ChequeService(uow.session, codec=ROTATED_CODEC).get_creator_cheque(
            creator_id, cheque_id
        )
        assert detail.code == code
        assert detail.key_version == 1

    async with UnitOfWork(session_factory) as uow:
        items = await ChequeService(uow.session, codec=V2_CODEC).list_creator_cheques(creator_id)
        assert len(items) == 1
        assert items[0].code is None
        with pytest.raises(ChequeError) as excinfo:
            await ChequeService(uow.session, codec=V2_CODEC).get_creator_cheque(
                creator_id, cheque_id
            )
        assert excinfo.value.code == "cheque_key_unavailable"


async def test_missing_historical_key_is_an_explicit_operational_error(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9231)
        claimant = await make_user(uow.session, 9232)
        await _fund(uow.session, creator.id, 100)
        creator_id, claimant_id = creator.id, claimant.id

    _, code = await _create_with_codec(session_factory, creator_id, 100, 1, codec=V1_CODEC)

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(ChequeError) as excinfo:
            await ChequeService(uow.session, codec=V2_CODEC).lookup_by_code(code, key_version=1)
        assert excinfo.value.code == "cheque_key_unavailable"

        # A legacy link has no version hint. Without the old key there is no
        # digest to search, so it must fail closed as not found.
        with pytest.raises(ChequeError) as legacy_excinfo:
            await ChequeService(uow.session, codec=V2_CODEC).lookup_by_code(code)
        assert legacy_excinfo.value.code == "cheque_not_found"

        with pytest.raises(ChequeError) as claim_excinfo:
            await ChequeService(uow.session, codec=V2_CODEC).claim_by_code(
                code, user_id=claimant_id, key_version=1
            )
        assert claim_excinfo.value.code == "cheque_key_unavailable"


async def test_wrong_key_for_stored_version_fails_closed(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9241)
        await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    cheque_id, code = await _create_with_codec(session_factory, creator_id, 100, 1, codec=V1_CODEC)
    wrong_codec = ChequeTokenCodec(keys={1: WRONG_SECRET}, active_version=1)

    async with UnitOfWork(session_factory) as uow:
        with pytest.raises(ChequeError) as excinfo:
            await ChequeService(uow.session, codec=wrong_codec).get_creator_cheque(
                creator_id, cheque_id
            )
        assert excinfo.value.code == "cheque_key_invalid"
        assert code not in str(excinfo.value)


async def test_duplicate_creation_across_rotation_does_not_charge_twice(
    clean_db, session_factory
) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9251)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id = creator.id

    cheque_id, code = await _create_with_codec(session_factory, creator_id, 100, 1, codec=V1_CODEC)

    async with UnitOfWork(session_factory) as uow:
        duplicate = await ChequeService(uow.session, codec=ROTATED_CODEC).create_cheque(
            creator_id,
            ChequeDraft(amount_total=100, activation_limit=1),
            code=code,
            key_version=1,
        )
        assert duplicate.duplicate is True
        assert duplicate.cheque.id == cheque_id
        assert duplicate.code == code

    async with session_factory() as session:
        assert await _balance(session, creator_account_id) == 0
        rows = (await session.execute(select(Cheque))).scalars().all()
        assert [row.id for row in rows] == [cheque_id]


async def test_key_versions_above_smallint_round_trip(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9261)
        first_claimant = await make_user(uow.session, 9262)
        second_claimant = await make_user(uow.session, 9263)
        await _fund(uow.session, creator.id, 200)
        creator_id = creator.id
        first_claimant_id, second_claimant_id = first_claimant.id, second_claimant.id

    high_id, high_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=HIGH_CODEC
    )
    max_id, max_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=MAX_CODEC
    )

    async with session_factory() as session:
        high = await session.get(Cheque, high_id)
        maximum = await session.get(Cheque, max_id)
        assert high is not None and high.code_key_version == 32768
        assert maximum is not None and maximum.code_key_version == 65535

    async with UnitOfWork(session_factory) as uow:
        high_detail = await ChequeService(uow.session, codec=HIGH_CODEC).get_creator_cheque(
            creator_id, high_id
        )
        max_detail = await ChequeService(uow.session, codec=MAX_CODEC).get_creator_cheque(
            creator_id, max_id
        )
        assert high_detail.code == high_code and high_detail.key_version == 32768
        assert max_detail.code == max_code and max_detail.key_version == 65535
        assert (
            await ChequeService(uow.session, codec=HIGH_CODEC).claim_by_code(
                high_code, user_id=first_claimant_id
            )
        ).amount == 100
        assert (
            await ChequeService(uow.session, codec=MAX_CODEC).claim_by_code(
                max_code, user_id=second_claimant_id
            )
        ).amount == 100


async def test_terminal_cheque_details_survive_key_retirement(clean_db, session_factory) -> None:
    from pr_point.application.cheques import expire_due_cheques

    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 9271)
        claimant = await make_user(uow.session, 9272)
        await _fund(uow.session, creator.id, 400)
        creator_id, claimant_id = creator.id, claimant.id

    cancelled_id, cancelled_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=V1_CODEC
    )
    claimed_id, claimed_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=V1_CODEC
    )
    expired_id, _ = await _create_with_codec(session_factory, creator_id, 100, 1, codec=V1_CODEC)
    active_id, active_code = await _create_with_codec(
        session_factory, creator_id, 100, 1, codec=V1_CODEC
    )

    assert cancelled_code and claimed_code and active_code
    async with UnitOfWork(session_factory) as uow:
        service = ChequeService(uow.session, codec=V1_CODEC)
        assert (await service.cancel(creator_id, cancelled_id)).status is ChequeStatus.CANCELLED
        assert (await service.claim_by_code(claimed_code, user_id=claimant_id)).amount == 100

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE cheques SET created_at = clock_timestamp() - interval '2 days', "
                "expires_at = clock_timestamp() - interval '1 minute' WHERE id = :id"
            ),
            {"id": expired_id},
        )
        await session.commit()
    assert await expire_due_cheques(session_factory) == 1

    async with UnitOfWork(session_factory) as uow:
        # The retired version is absent, but terminal financial history remains
        # inspectable without a code or an invalid deep link.
        terminal_service = ChequeService(uow.session, codec=V2_CODEC)
        cancelled = await terminal_service.get_creator_cheque(creator_id, cancelled_id)
        claimed = await terminal_service.get_creator_cheque(creator_id, claimed_id)
        expired = await terminal_service.get_creator_cheque(creator_id, expired_id)
        assert cancelled.code is None and cancelled.key_version == 1
        assert claimed.code is None and claimed.key_version == 1
        assert expired.code is None and expired.key_version == 1
        assert cancelled.status is ChequeStatus.CANCELLED
        assert claimed.status is ChequeStatus.FULLY_CLAIMED
        assert expired.status is ChequeStatus.EXPIRED

        # A still-claimable cheque cannot silently lose its shareable link.
        with pytest.raises(ChequeError) as excinfo:
            await terminal_service.get_creator_cheque(creator_id, active_id)
        assert excinfo.value.code == "cheque_key_unavailable"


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
