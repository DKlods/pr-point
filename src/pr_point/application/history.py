"""Paginated per-user transaction history read model.

Only posted ledger transactions that touch one of the user's own wallet
accounts are visible. One row is returned per transaction, so a settlement that
also credits an escrow or the platform fee cannot appear twice. Raw transaction
metadata is never selected or exposed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import LedgerTransactionStatus, WalletOwnerType
from pr_point.domain.policies import HISTORY_PAGE_SIZE
from pr_point.infrastructure.db.models.wallet import (
    LedgerEntry,
    LedgerTransaction,
    WalletAccount,
)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    transaction_id: int
    operation_type: str
    amount: int
    status: str
    reference_type: str
    reference_id: int
    posted_at: datetime


@dataclass(frozen=True, slots=True)
class HistoryPage:
    items: list[HistoryEntry]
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


def _enum_value(value: object) -> str:
    raw = getattr(value, "value", value)
    return str(raw)


class TransactionHistoryService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_user_transactions(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = HISTORY_PAGE_SIZE,
    ) -> HistoryPage:
        current_page = max(1, page)
        page_size = max(1, page_size)
        offset = (current_page - 1) * page_size
        user_accounts = select(WalletAccount.id).where(
            WalletAccount.owner_type == WalletOwnerType.USER,
            WalletAccount.owner_id == user_id,
            WalletAccount.currency == "PTS",
        )

        total = int(
            (
                await self.session.execute(
                    select(func.count(func.distinct(LedgerTransaction.id)))
                    .select_from(LedgerTransaction)
                    .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
                    .where(
                        LedgerTransaction.status == LedgerTransactionStatus.POSTED,
                        LedgerEntry.account_id.in_(user_accounts),
                    )
                )
            ).scalar_one()
        )

        rows = (
            await self.session.execute(
                select(
                    LedgerTransaction.id,
                    LedgerTransaction.operation_type,
                    LedgerTransaction.reference_type,
                    LedgerTransaction.reference_id,
                    LedgerTransaction.status,
                    LedgerTransaction.posted_at,
                    func.sum(LedgerEntry.amount).label("amount"),
                )
                .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
                .where(
                    LedgerTransaction.status == LedgerTransactionStatus.POSTED,
                    LedgerEntry.account_id.in_(user_accounts),
                )
                .group_by(
                    LedgerTransaction.id,
                    LedgerTransaction.operation_type,
                    LedgerTransaction.reference_type,
                    LedgerTransaction.reference_id,
                    LedgerTransaction.status,
                    LedgerTransaction.posted_at,
                )
                .order_by(LedgerTransaction.posted_at.desc(), LedgerTransaction.id.desc())
                .offset(offset)
                .limit(page_size)
            )
        ).all()

        items = [
            HistoryEntry(
                transaction_id=row.id,
                operation_type=_enum_value(row.operation_type),
                amount=int(row.amount),
                status=_enum_value(row.status),
                reference_type=row.reference_type,
                reference_id=row.reference_id,
                posted_at=row.posted_at,
            )
            for row in rows
        ]
        pages = max(1, (total + page_size - 1) // page_size)
        return HistoryPage(
            items=items,
            page=current_page,
            pages=pages,
            total=total,
            page_size=page_size,
        )
