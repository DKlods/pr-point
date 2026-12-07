"""Cheque funding, atomic claims, cancellation, and expiry refunds.

All money movement goes through :class:`WalletLedgerService`; this module never
edits a wallet balance directly. Each operation runs inside the caller's unit of
work and relies on a row lock on ``cheques`` plus the wallet-account lock order
(ascending account id) used by the rest of the ledger code.

Lifecycle::

    active -> partially_claimed -> fully_claimed
    active / partially_claimed -> cancelled  (creator)
    active / partially_claimed -> expired    (worker)

Only the unclaimed escrow remainder is refunded on cancel/expiry. A claim moves
exactly one ``amount_per_activation`` from cheque escrow to the claimant.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.outbox import enqueue_notification
from pr_point.core.cheque_tokens import (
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
from pr_point.domain.ledger import (
    EntrySpec,
    cheque_claim_key,
    cheque_create_key,
    cheque_refund_key,
)
from pr_point.domain.policies import (
    CHEQUE_PAGE_SIZE,
    DEFAULT_CHEQUE_EXPIRY_DAYS,
    MAX_CHEQUE_ACTIVATIONS,
    MAX_CHEQUE_EXPIRY_DAYS,
    MAX_CHEQUE_TOTAL_POINTS,
    MIN_CHEQUE_POINTS,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.cheque import Cheque, ChequeClaim
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

ACTIVE_CHEQUE_STATUSES: frozenset[ChequeStatus] = frozenset(
    {ChequeStatus.ACTIVE, ChequeStatus.PARTIALLY_CLAIMED}
)

_REFUND_NAMESPACE = uuid.UUID("6f3b6b1e-0f1f-4a5b-9c47-8f0f4f0f8d11")


class ChequeError(RuntimeError):
    """A cheque operation was rejected with a stable, localized reason code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ChequeDraft:
    amount_total: int
    activation_limit: int
    expires_in_days: int | None = None


@dataclass(frozen=True, slots=True)
class ChequePreview:
    amount_total: int
    activation_limit: int
    amount_per_activation: int
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ChequeView:
    cheque_id: int
    creator_id: int
    amount_total: int
    activation_limit: int
    activation_count: int
    amount_per_activation: int
    status: ChequeStatus
    expires_at: datetime
    created_at: datetime
    code: str | None
    remaining_amount: int
    remaining_activations: int
    key_version: int = 0


@dataclass(frozen=True, slots=True)
class ChequeCreated:
    cheque: Cheque
    code: str
    duplicate: bool


@dataclass(frozen=True, slots=True)
class ChequePage:
    items: list[ChequeView]
    page: int
    pages: int
    total: int
    page_size: int

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages


@dataclass(frozen=True, slots=True)
class ChequeClaimOutcome:
    cheque_id: int
    amount: int
    activation_count: int
    activation_limit: int
    status: ChequeStatus
    duplicate: bool = False
    already_claimed: bool = False
    expired: bool = False
    refunded: int = 0


@dataclass(frozen=True, slots=True)
class ChequeRefundOutcome:
    cheque_id: int
    refunded: int
    status: ChequeStatus
    duplicate: bool = False
    expired: bool = False


class ChequeService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        codec: ChequeTokenCodec | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.session = session
        self.codec = codec
        self.clock = clock or DatabaseClock()
        self.ledger = WalletLedgerService(session)

    # ------------------------------------------------------------- validation

    @staticmethod
    def _validate_draft(draft: ChequeDraft) -> tuple[int, int]:
        if not isinstance(draft.amount_total, int) or draft.amount_total < MIN_CHEQUE_POINTS:
            raise ChequeError("cheque_invalid_amount")
        if draft.amount_total > MAX_CHEQUE_TOTAL_POINTS:
            raise ChequeError("cheque_invalid_amount")
        if not isinstance(draft.activation_limit, int) or draft.activation_limit < 1:
            raise ChequeError("cheque_invalid_activations")
        if draft.activation_limit > MAX_CHEQUE_ACTIVATIONS:
            raise ChequeError("cheque_invalid_activations")
        if draft.amount_total % draft.activation_limit != 0:
            raise ChequeError("cheque_amount_not_divisible")
        per_activation = draft.amount_total // draft.activation_limit
        if per_activation < 1:
            raise ChequeError("cheque_amount_not_divisible")
        days = (
            DEFAULT_CHEQUE_EXPIRY_DAYS if draft.expires_in_days is None else draft.expires_in_days
        )
        if not isinstance(days, int) or not 1 <= days <= MAX_CHEQUE_EXPIRY_DAYS:
            raise ChequeError("cheque_invalid_expiry")
        return per_activation, days

    async def preview(self, draft: ChequeDraft) -> ChequePreview:
        per_activation, days = self._validate_draft(draft)
        now = await self.clock.now(self.session)
        return ChequePreview(
            amount_total=draft.amount_total,
            activation_limit=draft.activation_limit,
            amount_per_activation=per_activation,
            expires_at=now + timedelta(days=days),
        )

    # ---------------------------------------------------------------- funding

    async def create_cheque(
        self,
        creator_id: int,
        draft: ChequeDraft,
        *,
        code: str | None = None,
        key_version: int | None = None,
    ) -> ChequeCreated:
        """Reserve the full amount and create one cheque.

        ``code`` is the creation idempotency key: the bot generates it once when
        the confirmation screen opens and reuses it on a duplicate confirm. The
        unique ``code_hash`` plus a transaction-scoped advisory lock make a
        repeated request return the already-funded cheque instead of charging
        the creator twice.

        ``key_version`` defaults to the codec's active version. The wizard passes
        the version sealed with its in-flight code so a rotation between the
        preview and confirm does not create a second cheque for the same code.
        """
        if self.codec is None:
            raise ChequeError("cheque_unavailable")
        per_activation, days = self._validate_draft(draft)
        creator = await self.session.get(User, creator_id)
        if creator is None:
            raise ChequeError("cheque_creator_missing")
        if creator.status is not UserStatus.ACTIVE:
            raise ChequeError("cheque_creator_inactive")

        normalized = normalize_cheque_code(code) if code is not None else generate_cheque_code()
        if normalized is None:
            raise ChequeError("cheque_code_invalid")
        selected_version = self.codec.active_version if key_version is None else key_version
        try:
            digest = self.codec.digest(normalized, version=selected_version)
            ciphertext = self.codec.encrypt(normalized, version=selected_version)
            candidates = self.codec.candidate_digests(normalized)
        except ChequeKeyError as exc:
            raise ChequeError("cheque_key_unavailable") from exc
        except ChequeTokenError as exc:
            raise ChequeError("cheque_code_invalid") from exc

        # Serialize duplicate confirms that carry the same pre-generated code.
        # The lock key is a plain SHA-256 of the code, not a versioned HMAC, so
        # a confirm that crosses a key rotation still serializes with the first
        # attempt. It is never persisted or logged.
        lock_key = hashlib.sha256(normalized.encode("ascii")).hexdigest()
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": lock_key},
        )
        existing_rows = list(
            (
                await self.session.execute(
                    select(Cheque).where(Cheque.code_hash.in_(candidates.values()))
                )
            ).scalars()
        )
        existing_matches = [
            row
            for row in existing_rows
            if row.code_key_version in candidates
            and self.codec.matches(normalized, version=row.code_key_version, digest=row.code_hash)
        ]
        if len(existing_matches) > 1:
            raise ChequeError("cheque_code_conflict")
        if existing_matches:
            existing = existing_matches[0]
            if existing.creator_id != creator_id:
                raise ChequeError("cheque_code_conflict")
            try:
                return ChequeCreated(
                    cheque=existing,
                    code=self.codec.decrypt(
                        existing.code_ciphertext, version=existing.code_key_version
                    ),
                    duplicate=True,
                )
            except ChequeKeyError as exc:
                raise ChequeError("cheque_key_unavailable") from exc
            except ChequeTokenError as exc:
                raise ChequeError("cheque_key_invalid") from exc

        now = await self.clock.now(self.session)
        expires_at = now + timedelta(days=days)

        # ``cheques.escrow_account_id`` is NOT NULL and references the account,
        # while the account owner id is the cheque id. Allocate the identity
        # value first, create the escrow, then insert the cheque with an
        # explicit id (OVERRIDING SYSTEM VALUE keeps the identity sequence
        # consistent).
        cheque_id = int(
            (
                await self.session.execute(
                    text("SELECT nextval(pg_get_serial_sequence('cheques','id'))")
                )
            ).scalar_one()
        )
        escrow = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.CHEQUE,
            owner_id=cheque_id,
            account_type=WalletAccountType.CHEQUE_ESCROW,
        )
        if escrow.balance != 0:
            raise ChequeError("cheque_escrow_mismatch")

        await self.session.execute(
            text(
                """
                INSERT INTO cheques
                    (id, creator_id, code_hash, code_ciphertext, code_key_version,
                     amount_total, activation_limit, activation_count,
                     amount_per_activation, status, escrow_account_id, expires_at)
                OVERRIDING SYSTEM VALUE
                VALUES
                    (:id, :creator_id, :code_hash, :code_ciphertext, :code_key_version,
                     :amount_total, :activation_limit, 0, :amount_per_activation,
                     'active', :escrow_account_id, :expires_at)
                """
            ),
            {
                "id": cheque_id,
                "creator_id": creator_id,
                "code_hash": digest,
                "code_ciphertext": ciphertext,
                "code_key_version": selected_version,
                "amount_total": draft.amount_total,
                "activation_limit": draft.activation_limit,
                "amount_per_activation": per_activation,
                "escrow_account_id": escrow.id,
                "expires_at": expires_at,
            },
        )
        cheque = await self.session.get(Cheque, cheque_id, populate_existing=True)
        if cheque is None:  # pragma: no cover - the insert above just succeeded
            raise ChequeError("cheque_not_found")

        creator_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=creator_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        locked = await self.ledger.lock_accounts([creator_account.id, escrow.id])
        if locked[creator_account.id].balance < draft.amount_total:
            raise ChequeError("cheque_insufficient_balance")

        await self.ledger.post(
            operation_type=LedgerOperationType.CHEQUE_CREATE,
            idempotency_key=cheque_create_key(cheque_id),
            reference_type="cheque",
            reference_id=cheque_id,
            description_code="cheque.create",
            entries=(
                EntrySpec(account_id=creator_account.id, amount=-draft.amount_total),
                EntrySpec(account_id=escrow.id, amount=draft.amount_total),
            ),
            actor_user_id=creator_id,
            metadata={
                "cheque_id": cheque_id,
                "activation_limit": draft.activation_limit,
                "amount_per_activation": per_activation,
            },
            accounts_locked=True,
        )
        await self.session.flush()
        return ChequeCreated(cheque=cheque, code=normalized, duplicate=False)

    # ------------------------------------------------------------------ claim

    async def _cheque_for_code(
        self,
        code: str,
        *,
        lock: bool = False,
        key_version: int | None = None,
    ) -> Cheque:
        """Find one cheque by key version, or by every retained version.

        New deep links carry a non-secret key-version hint, which makes a
        missing historical key an explicit ``cheque_key_unavailable`` error.
        Legacy links have no hint; they try every configured version and the
        matched row's own version is verified with a constant-time comparison.
        """
        if self.codec is None:
            raise ChequeError("cheque_unavailable")
        normalized = normalize_cheque_code(code)
        if normalized is None:
            raise ChequeError("cheque_not_found")

        if key_version is not None:
            try:
                digest = self.codec.digest(normalized, version=key_version)
            except ChequeKeyError as exc:
                raise ChequeError("cheque_key_unavailable") from exc
            except ChequeTokenError as exc:
                raise ChequeError("cheque_not_found") from exc
            statement = select(Cheque).where(Cheque.code_hash == digest)
            if lock:
                statement = statement.with_for_update().execution_options(populate_existing=True)
            cheque = (await self.session.execute(statement)).scalar_one_or_none()
            if cheque is None or cheque.code_key_version != key_version:
                raise ChequeError("cheque_not_found")
            if not self.codec.matches(normalized, version=key_version, digest=cheque.code_hash):
                raise ChequeError("cheque_not_found")
            return cheque

        try:
            candidates = self.codec.candidate_digests(normalized)
        except ChequeTokenError as exc:
            raise ChequeError("cheque_not_found") from exc
        statement = select(Cheque).where(Cheque.code_hash.in_(candidates.values()))
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        rows = list((await self.session.execute(statement)).scalars())
        matches = [
            row
            for row in rows
            if row.code_key_version in candidates
            and self.codec.matches(normalized, version=row.code_key_version, digest=row.code_hash)
        ]
        if not matches:
            raise ChequeError("cheque_not_found")
        if len(matches) > 1:
            # Two rows with the same code across versions should be impossible
            # under the creation guard; fail closed rather than guess.
            raise ChequeError("cheque_code_conflict")
        return matches[0]

    async def lookup_by_code(self, code: str, *, key_version: int | None = None) -> ChequeView:
        """Resolve a deep-link code for the confirmation screen without claiming."""
        cheque = await self._cheque_for_code(code, key_version=key_version)
        return self._view(cheque, code=None)

    async def claim_by_code(
        self, code: str, *, user_id: int, key_version: int | None = None
    ) -> ChequeClaimOutcome:
        cheque = await self._cheque_for_code(code, lock=True, key_version=key_version)
        return await self._claim_locked(cheque, user_id=user_id)

    async def claim_by_id(self, cheque_id: int, *, user_id: int) -> ChequeClaimOutcome:
        cheque = await self._lock_cheque(cheque_id)
        if cheque is None:
            raise ChequeError("cheque_not_found")
        return await self._claim_locked(cheque, user_id=user_id)

    async def _claim_locked(self, cheque: Cheque, *, user_id: int) -> ChequeClaimOutcome:
        if cheque.creator_id == user_id:
            raise ChequeError("cheque_self_claim")
        if cheque.status is ChequeStatus.CANCELLED:
            raise ChequeError("cheque_cancelled")

        now = await self.clock.now(self.session)
        if cheque.status is ChequeStatus.EXPIRED:
            raise ChequeError("cheque_expired")
        if cheque.expires_at <= now:
            refunded = await self._expire_locked(cheque, now=now)
            return ChequeClaimOutcome(
                cheque_id=cheque.id,
                amount=0,
                activation_count=cheque.activation_count,
                activation_limit=cheque.activation_limit,
                status=cheque.status,
                expired=True,
                refunded=refunded,
            )
        # Check the claimant's own row before capacity: a retry after the last
        # activation must stay idempotent instead of looking exhausted.
        existing = (
            await self.session.execute(
                select(ChequeClaim).where(
                    ChequeClaim.cheque_id == cheque.id,
                    ChequeClaim.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return ChequeClaimOutcome(
                cheque_id=cheque.id,
                amount=existing.amount,
                activation_count=cheque.activation_count,
                activation_limit=cheque.activation_limit,
                status=cheque.status,
                duplicate=True,
                already_claimed=True,
            )

        if (
            cheque.status is ChequeStatus.FULLY_CLAIMED
            or cheque.activation_count >= cheque.activation_limit
        ):
            raise ChequeError("cheque_exhausted")

        claimant = await self.session.get(User, user_id)
        if claimant is None:
            raise ChequeError("cheque_claimant_missing")
        if claimant.status is not UserStatus.ACTIVE:
            raise ChequeError("cheque_claimant_inactive")

        escrow = await self.session.get(WalletAccount, cheque.escrow_account_id)
        if escrow is None:
            raise ChequeError("cheque_escrow_missing")
        claimant_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        amount = cheque.amount_per_activation
        locked = await self.ledger.lock_accounts([escrow.id, claimant_account.id])
        if locked[escrow.id].balance < amount:
            raise ChequeError("cheque_escrow_underfunded")

        posting = await self.ledger.post(
            operation_type=LedgerOperationType.CHEQUE_CLAIM,
            idempotency_key=cheque_claim_key(cheque.id, user_id),
            reference_type="cheque",
            reference_id=cheque.id,
            description_code="cheque.claim",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-amount),
                EntrySpec(account_id=claimant_account.id, amount=amount),
            ),
            actor_user_id=user_id,
            metadata={
                "cheque_id": cheque.id,
                "user_id": user_id,
                "activation": cheque.activation_count + 1,
            },
            accounts_locked=True,
        )

        self.session.add(
            ChequeClaim(
                cheque_id=cheque.id,
                user_id=user_id,
                amount=amount,
                claim_transaction_id=posting.transaction_id,
                claimed_at=now,
            )
        )
        cheque.activation_count += 1
        if cheque.activation_count >= cheque.activation_limit:
            cheque.status = ChequeStatus.FULLY_CLAIMED
        else:
            cheque.status = ChequeStatus.PARTIALLY_CLAIMED
        await self.session.flush()

        await enqueue_notification(
            self.session,
            event_type="cheque.claimed",
            template_key="notify.cheque.claimed",
            idempotency_key=f"cheque_claimed:{cheque.id}:{user_id}",
            locale=claimant.locale,
            recipient_user_id=claimant.id,
            telegram_chat_id=claimant.telegram_id,
            params={"cheque_id": cheque.id, "amount": amount},
        )
        creator = await self.session.get(User, cheque.creator_id)
        if creator is not None:
            await enqueue_notification(
                self.session,
                event_type="cheque.claimed_creator",
                template_key="notify.cheque.claimed_creator",
                idempotency_key=f"cheque_claimed_creator:{cheque.id}:{cheque.activation_count}",
                locale=creator.locale,
                recipient_user_id=creator.id,
                telegram_chat_id=creator.telegram_id,
                params={
                    "cheque_id": cheque.id,
                    "amount": amount,
                    "activation_count": cheque.activation_count,
                    "activation_limit": cheque.activation_limit,
                },
            )
        await self.session.flush()
        return ChequeClaimOutcome(
            cheque_id=cheque.id,
            amount=amount,
            activation_count=cheque.activation_count,
            activation_limit=cheque.activation_limit,
            status=cheque.status,
        )

    # ---------------------------------------------------------- cancel/refund

    async def cancel(self, creator_id: int, cheque_id: int) -> ChequeRefundOutcome:
        cheque = await self._lock_cheque(cheque_id)
        if cheque is None or cheque.creator_id != creator_id:
            raise ChequeError("cheque_not_found")
        now = await self.clock.now(self.session)

        if cheque.status is ChequeStatus.CANCELLED:
            return ChequeRefundOutcome(
                cheque_id=cheque.id,
                refunded=0,
                status=cheque.status,
                duplicate=True,
            )
        if cheque.status is ChequeStatus.EXPIRED:
            return ChequeRefundOutcome(
                cheque_id=cheque.id,
                refunded=0,
                status=cheque.status,
                duplicate=True,
            )
        if cheque.status is ChequeStatus.FULLY_CLAIMED:
            raise ChequeError("cheque_fully_claimed")
        if cheque.expires_at <= now:
            refunded = await self._expire_locked(cheque, now=now)
            return ChequeRefundOutcome(
                cheque_id=cheque.id,
                refunded=refunded,
                status=cheque.status,
                expired=True,
            )

        refunded = await self._refund_remainder_locked(cheque, reason_code="creator_cancelled")
        cheque.status = ChequeStatus.CANCELLED
        cheque.cancelled_at = now
        cheque.cancel_reason_code = "creator_cancelled"
        await self._notify_creator(
            cheque,
            event_type="cheque.cancelled",
            template_key="notify.cheque.cancelled",
            idempotency_key=f"cheque_cancelled:{cheque.id}",
            params={"cheque_id": cheque.id, "refunded": refunded},
        )
        await self.session.flush()
        return ChequeRefundOutcome(cheque_id=cheque.id, refunded=refunded, status=cheque.status)

    async def _expire_locked(self, cheque: Cheque, *, now: datetime) -> int:
        if cheque.status not in ACTIVE_CHEQUE_STATUSES:
            return 0
        refunded = await self._refund_remainder_locked(cheque, reason_code="expired")
        cheque.status = ChequeStatus.EXPIRED
        cheque.cancel_reason_code = "expired"
        await self._notify_creator(
            cheque,
            event_type="cheque.expired",
            template_key="notify.cheque.expired",
            idempotency_key=f"cheque_expired:{cheque.id}",
            params={"cheque_id": cheque.id, "refunded": refunded},
        )
        await self.session.flush()
        return refunded

    async def _refund_remainder_locked(self, cheque: Cheque, *, reason_code: str) -> int:
        escrow = await self.session.get(WalletAccount, cheque.escrow_account_id)
        if escrow is None:
            raise ChequeError("cheque_escrow_missing")
        creator_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=cheque.creator_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        locked = await self.ledger.lock_accounts([escrow.id, creator_account.id])
        amount = locked[escrow.id].balance
        expected = (
            cheque.activation_limit - cheque.activation_count
        ) * cheque.amount_per_activation
        if amount != expected:
            raise ChequeError("cheque_escrow_mismatch")
        if amount <= 0:
            return 0

        operation_id = uuid.uuid5(_REFUND_NAMESPACE, f"cheque-refund:{cheque.id}")
        await self.ledger.post(
            operation_type=LedgerOperationType.CHEQUE_REFUND,
            idempotency_key=cheque_refund_key(cheque.id, operation_id),
            reference_type="cheque",
            reference_id=cheque.id,
            description_code=f"cheque.refund.{reason_code}",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-amount),
                EntrySpec(account_id=creator_account.id, amount=amount),
            ),
            actor_user_id=cheque.creator_id,
            metadata={
                "cheque_id": cheque.id,
                "refunded": amount,
                "reason_code": reason_code,
                "activation_count": cheque.activation_count,
                "activation_limit": cheque.activation_limit,
            },
            accounts_locked=True,
        )
        return amount

    async def _notify_creator(
        self,
        cheque: Cheque,
        *,
        event_type: str,
        template_key: str,
        idempotency_key: str,
        params: dict[str, object],
    ) -> None:
        creator = await self.session.get(User, cheque.creator_id)
        if creator is None:
            return
        await enqueue_notification(
            self.session,
            event_type=event_type,
            template_key=template_key,
            idempotency_key=idempotency_key,
            locale=creator.locale,
            recipient_user_id=creator.id,
            telegram_chat_id=creator.telegram_id,
            params=params,
        )

    # ------------------------------------------------------------------ reads

    async def list_creator_cheques(
        self, creator_id: int, *, page: int = 1, page_size: int = CHEQUE_PAGE_SIZE
    ) -> list[ChequeView]:
        offset = max(0, (max(1, page) - 1) * page_size)
        rows = list(
            (
                await self.session.execute(
                    select(Cheque)
                    .where(Cheque.creator_id == creator_id)
                    .order_by(Cheque.created_at.desc(), Cheque.id.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            ).scalars()
        )
        return [self._view(row, code=self._decrypt_for_creator(row)) for row in rows]

    async def list_creator_cheques_page(
        self, creator_id: int, *, page: int = 1, page_size: int = CHEQUE_PAGE_SIZE
    ) -> ChequePage:
        current_page = max(1, page)
        offset = (current_page - 1) * page_size
        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(Cheque).where(Cheque.creator_id == creator_id)
                )
            ).scalar_one()
        )
        rows = list(
            (
                await self.session.execute(
                    select(Cheque)
                    .where(Cheque.creator_id == creator_id)
                    .order_by(Cheque.created_at.desc(), Cheque.id.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            ).scalars()
        )
        pages = max(1, (total + page_size - 1) // page_size)
        return ChequePage(
            items=[self._view(row, code=None) for row in rows],
            page=current_page,
            pages=pages,
            total=total,
            page_size=page_size,
        )

    async def get_creator_cheque(self, creator_id: int, cheque_id: int) -> ChequeView:
        cheque = (
            await self.session.execute(
                select(Cheque).where(Cheque.id == cheque_id, Cheque.creator_id == creator_id)
            )
        ).scalar_one_or_none()
        if cheque is None:
            raise ChequeError("cheque_not_found")
        # Only a still-claimable cheque needs its historical key to produce a
        # shareable link. Once a cheque is terminal, financial and historical
        # details stay inspectable after that key has been retired; the code is
        # simply omitted instead of raising or substituting another key.
        still_claimable = cheque.status in ACTIVE_CHEQUE_STATUSES
        return self._view(
            cheque,
            code=self._decrypt_for_creator(cheque, strict=still_claimable),
        )

    def _decrypt_for_creator(self, cheque: Cheque, *, strict: bool = False) -> str | None:
        if self.codec is None:
            return None
        try:
            return self.codec.decrypt(cheque.code_ciphertext, version=cheque.code_key_version)
        except ChequeKeyError as exc:
            # The row depends on a key this process does not have. Do not try
            # another version: a wrong key must never produce accepted
            # plaintext. The detail screen surfaces a controlled error; list
            # pages simply omit the code.
            if strict:
                raise ChequeError("cheque_key_unavailable") from exc
            return None
        except ChequeTokenError as exc:
            if strict:
                raise ChequeError("cheque_key_invalid") from exc
            return None

    @staticmethod
    def _view(cheque: Cheque, *, code: str | None) -> ChequeView:
        remaining_activations = max(0, cheque.activation_limit - cheque.activation_count)
        return ChequeView(
            cheque_id=cheque.id,
            creator_id=cheque.creator_id,
            amount_total=cheque.amount_total,
            activation_limit=cheque.activation_limit,
            activation_count=cheque.activation_count,
            amount_per_activation=cheque.amount_per_activation,
            status=cheque.status,
            expires_at=cheque.expires_at,
            created_at=cheque.created_at,
            code=code,
            remaining_amount=remaining_activations * cheque.amount_per_activation,
            remaining_activations=remaining_activations,
            key_version=cheque.code_key_version,
        )

    async def _lock_cheque(self, cheque_id: int) -> Cheque | None:
        return (
            await self.session.execute(
                select(Cheque)
                .where(Cheque.id == cheque_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()


async def expire_due_cheques(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock | None = None,
    limit: int = 100,
) -> int:
    """Worker entry point: refund and close due cheques in short transactions."""
    clock = clock or DatabaseClock()
    async with UnitOfWork(session_factory) as uow:
        now = await clock.now(uow.session)
        due_ids = list(
            (
                await uow.session.execute(
                    select(Cheque.id)
                    .where(
                        Cheque.status.in_(tuple(ACTIVE_CHEQUE_STATUSES)),
                        Cheque.expires_at <= now,
                    )
                    .order_by(Cheque.expires_at, Cheque.id)
                    .limit(limit)
                )
            ).scalars()
        )
    expired = 0
    for cheque_id in due_ids:
        async with UnitOfWork(session_factory) as uow:
            service = ChequeService(uow.session, clock=clock)
            cheque = await service._lock_cheque(cheque_id)
            if cheque is None or cheque.status not in ACTIVE_CHEQUE_STATUSES:
                continue
            current = await clock.now(uow.session)
            if cheque.expires_at > current:
                continue
            await service._expire_locked(cheque, now=current)
            expired += 1
    return expired
