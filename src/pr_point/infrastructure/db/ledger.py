"""PostgreSQL-backed wallet and double-entry ledger service.

The service owns no commit boundary. Callers wrap it in a unit of work; this is
what makes the deferred ledger-shape trigger the final authority at commit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    LedgerOperationType,
    LedgerTransactionStatus,
    WalletAccountStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import (
    CURRENCY_PTS,
    AccountNotFoundError,
    AccountStateError,
    EntrySpec,
    IdempotencyConflictError,
    InsufficientBalanceError,
    LedgerError,
    LedgerValidationError,
    balance_allowed,
    validate_entry_plan,
    validate_idempotency_key,
)
from pr_point.infrastructure.db.models.wallet import (
    LedgerEntry,
    LedgerTransaction,
    WalletAccount,
)


@dataclass(frozen=True, slots=True)
class PostingResult:
    transaction_id: int
    created: bool


class WalletLedgerService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create_account(
        self,
        *,
        owner_type: WalletOwnerType,
        owner_id: int,
        account_type: WalletAccountType,
        currency: str = CURRENCY_PTS,
    ) -> WalletAccount:
        stmt = (
            pg_insert(WalletAccount)
            .values(
                owner_type=owner_type,
                owner_id=owner_id,
                account_type=account_type,
                currency=currency,
                balance=0,
                status=WalletAccountStatus.ACTIVE,
            )
            .on_conflict_do_nothing(
                index_elements=["owner_type", "owner_id", "account_type", "currency"]
            )
            .returning(WalletAccount.id)
        )
        account_id = (await self.session.execute(stmt)).scalar_one_or_none()
        if account_id is None:
            account = (
                await self.session.execute(
                    select(WalletAccount).where(
                        WalletAccount.owner_type == owner_type,
                        WalletAccount.owner_id == owner_id,
                        WalletAccount.account_type == account_type,
                        WalletAccount.currency == currency,
                    )
                )
            ).scalar_one()
            return account
        account = await self.session.get(WalletAccount, account_id)
        assert account is not None
        return account

    async def get_system_account(self, account_type: WalletAccountType) -> WalletAccount:
        return await self.get_or_create_account(
            owner_type=WalletOwnerType.SYSTEM,
            owner_id=0,
            account_type=account_type,
        )

    async def lock_accounts(self, account_ids: Sequence[int]) -> dict[int, WalletAccount]:
        """Lock accounts in ascending id order and return fresh state."""
        unique_ids = sorted(set(account_ids))
        if not unique_ids:
            return {}
        rows = (
            await self.session.execute(
                select(WalletAccount)
                .where(WalletAccount.id.in_(unique_ids))
                .order_by(WalletAccount.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
        accounts = {account.id: account for account in rows}
        missing = set(unique_ids) - set(accounts)
        if missing:
            raise AccountNotFoundError(
                "wallet accounts not found: " + ", ".join(str(i) for i in sorted(missing))
            )
        return accounts

    async def post(
        self,
        *,
        operation_type: LedgerOperationType,
        idempotency_key: str,
        reference_type: str,
        reference_id: int,
        description_code: str,
        entries: Sequence[EntrySpec],
        actor_user_id: int | None = None,
        metadata: dict[str, Any] | None = None,
        reverses_transaction_id: int | None = None,
        accounts_locked: bool = False,
    ) -> PostingResult:
        """Post one balanced transaction. The caller commits.

        A duplicate idempotency key returns the stored transaction and never
        posts a second set of entries. If the key exists with a different
        operation or entry plan, ``IdempotencyConflictError`` is raised.
        """
        validate_idempotency_key(idempotency_key)
        entry_plan = tuple(entries)
        validate_entry_plan(entry_plan)
        if not reference_type or len(reference_type) > 32:
            raise LedgerValidationError("reference_type must contain 1..32 characters")

        insert_stmt = (
            pg_insert(LedgerTransaction)
            .values(
                operation_type=operation_type,
                idempotency_key=idempotency_key,
                status=LedgerTransactionStatus.DRAFT,
                currency=CURRENCY_PTS,
                reference_type=reference_type,
                reference_id=reference_id,
                actor_user_id=actor_user_id,
                description_code=description_code,
                metadata_json=metadata or {},
                reverses_transaction_id=reverses_transaction_id,
                posted_at=None,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(LedgerTransaction.id)
        )
        transaction_id = (await self.session.execute(insert_stmt)).scalar_one_or_none()

        if transaction_id is None:
            existing = (
                await self.session.execute(
                    select(LedgerTransaction).where(
                        LedgerTransaction.idempotency_key == idempotency_key
                    )
                )
            ).scalar_one()
            if existing.status is not LedgerTransactionStatus.POSTED:
                raise LedgerError("idempotency key belongs to a transaction that is not posted")
            if (
                existing.operation_type is not operation_type
                or existing.reference_type != reference_type
                or existing.reference_id != reference_id
            ):
                raise IdempotencyConflictError(
                    "idempotency key was already used by a different operation"
                )
            stored = await self.session.execute(
                select(LedgerEntry.account_id, LedgerEntry.amount).where(
                    LedgerEntry.transaction_id == existing.id
                )
            )
            stored_plan = sorted((row.account_id, row.amount) for row in stored)
            requested_plan = sorted((entry.account_id, entry.amount) for entry in entry_plan)
            if stored_plan != requested_plan:
                raise IdempotencyConflictError(
                    "idempotency key was already used with a different entry plan"
                )
            return PostingResult(transaction_id=existing.id, created=False)

        if accounts_locked:
            ids = sorted({entry.account_id for entry in entry_plan})
            rows = (
                await self.session.execute(
                    select(WalletAccount)
                    .where(WalletAccount.id.in_(ids))
                    .order_by(WalletAccount.id)
                    .execution_options(populate_existing=True)
                )
            ).scalars()
            accounts = {account.id: account for account in rows}
            missing = set(ids) - set(accounts)
            if missing:
                raise AccountNotFoundError(
                    "wallet accounts not found: " + ", ".join(str(i) for i in sorted(missing))
                )
        else:
            accounts = await self.lock_accounts([entry.account_id for entry in entry_plan])

        for account in accounts.values():
            if account.status is not WalletAccountStatus.ACTIVE:
                raise AccountStateError(f"wallet account {account.id} is not active")
            if account.currency != CURRENCY_PTS:
                raise AccountStateError(f"wallet account {account.id} does not use {CURRENCY_PTS}")

        now = datetime.now(UTC)
        for entry in entry_plan:
            account = accounts[entry.account_id]
            new_balance = account.balance + entry.amount
            if not balance_allowed(account.account_type, new_balance):
                raise InsufficientBalanceError(
                    f"posting would violate the balance rule for account {account.id}"
                )
            account.balance = new_balance
            account.updated_at = now

        await self.session.flush()

        self.session.add_all(
            [
                LedgerEntry(
                    transaction_id=transaction_id,
                    account_id=entry.account_id,
                    amount=entry.amount,
                    balance_after=accounts[entry.account_id].balance,
                    created_at=now,
                )
                for entry in entry_plan
            ]
        )
        await self.session.flush()

        await self.session.execute(
            update(LedgerTransaction)
            .where(LedgerTransaction.id == transaction_id)
            .values(
                status=LedgerTransactionStatus.POSTED,
                posted_at=now,
            )
        )
        await self.session.flush()
        return PostingResult(transaction_id=transaction_id, created=True)
