"""Paginated per-user transaction history read model.

A posted transaction is visible when it touches one of the user's owned wallet
accounts:

* the user's own ``user_available`` account;
* ``campaign_escrow`` accounts of campaigns the user owns;
* ``attempt_escrow`` accounts of attempts under those campaigns;
* ``cheque_escrow`` accounts of cheques the user created.

The displayed amount is a documented projection, not a naive sum of every owned
entry. If the transaction touches the user's available balance, the amount is
the net change to that balance. Otherwise it is the net change to the user's
owned escrow. Internal escrow reclassification (reservation and release between
campaign and attempt escrow) is excluded because it does not change the user's
financial position and would duplicate the funding and settlement rows.

One row is returned per transaction per user. Raw transaction metadata is never
selected or exposed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    LedgerOperationType,
    LedgerTransactionStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.policies import HISTORY_PAGE_SIZE
from pr_point.infrastructure.db.models.campaign import Campaign, Task
from pr_point.infrastructure.db.models.cheque import Cheque
from pr_point.infrastructure.db.models.payment import StarOrder
from pr_point.infrastructure.db.models.task_execution import TaskAttempt
from pr_point.infrastructure.db.models.wallet import (
    LedgerEntry,
    LedgerTransaction,
    WalletAccount,
)

# Purely internal escrow movements. The advertiser already sees the funding
# debit and the settlement consumption, so showing the reservation and release
# would double-count the same Points without changing the user's position.
INTERNAL_OPERATION_TYPES: frozenset[LedgerOperationType] = frozenset(
    {
        LedgerOperationType.ATTEMPT_RESERVE,
        LedgerOperationType.ATTEMPT_RELEASE,
        LedgerOperationType.REFUND_RESERVE,
        LedgerOperationType.REFUND_RELEASE,
    }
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
    reference_kind: str | None = None
    reference_value: str | None = None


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


def _owned_account_ids(user_id: int):
    """Return a subquery of every wallet account the user owns financially."""
    user_accounts = select(WalletAccount.id).where(
        WalletAccount.owner_type == WalletOwnerType.USER,
        WalletAccount.owner_id == user_id,
        WalletAccount.account_type == WalletAccountType.USER_AVAILABLE,
        WalletAccount.currency == "PTS",
    )
    campaign_accounts = (
        select(WalletAccount.id)
        .join(Campaign, Campaign.id == WalletAccount.owner_id)
        .where(
            WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
            WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
            WalletAccount.currency == "PTS",
            Campaign.owner_id == user_id,
        )
    )
    attempt_accounts = (
        select(WalletAccount.id)
        .join(TaskAttempt, TaskAttempt.id == WalletAccount.owner_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .join(Campaign, Campaign.id == Task.campaign_id)
        .where(
            WalletAccount.owner_type == WalletOwnerType.ATTEMPT,
            WalletAccount.account_type == WalletAccountType.ATTEMPT_ESCROW,
            WalletAccount.currency == "PTS",
            Campaign.owner_id == user_id,
        )
    )
    cheque_accounts = (
        select(WalletAccount.id)
        .join(Cheque, Cheque.id == WalletAccount.owner_id)
        .where(
            WalletAccount.owner_type == WalletOwnerType.CHEQUE,
            WalletAccount.account_type == WalletAccountType.CHEQUE_ESCROW,
            WalletAccount.currency == "PTS",
            Cheque.creator_id == user_id,
        )
    )
    star_refund_accounts = (
        select(WalletAccount.id)
        .join(StarOrder, StarOrder.id == WalletAccount.owner_id)
        .where(
            WalletAccount.owner_type == WalletOwnerType.STAR_ORDER,
            WalletAccount.account_type == WalletAccountType.REFUND_ESCROW,
            WalletAccount.currency == "PTS",
            StarOrder.user_id == user_id,
        )
    )
    return union(
        user_accounts,
        campaign_accounts,
        attempt_accounts,
        cheque_accounts,
        star_refund_accounts,
    )


def _safe_reference(value: str) -> str:
    """Collapse whitespace and bound a user-provided reference for display."""
    text = " ".join(value.split())
    return text[:80]


def _reference_fields(
    reference_type: str,
    reference_id: int,
    campaign_titles: dict[int, str],
    attempt_titles: dict[int, str],
) -> tuple[str | None, str | None]:
    if reference_type == "campaign":
        title = campaign_titles.get(reference_id)
        if title:
            return "campaign", _safe_reference(title)
    elif reference_type == "task_attempt":
        title = attempt_titles.get(reference_id)
        if title:
            return "task", _safe_reference(title)
    elif reference_type == "cheque":
        # The code and deep link are never stored on the ledger. The internal
        # cheque id is the same non-secret reference used by the cheque screens.
        return "cheque", str(reference_id)
    elif reference_type == "star_order":
        # Payloads, Telegram charge ids, and update ids are never exposed.
        return "order", str(reference_id)
    return None, None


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
        owned_accounts = _owned_account_ids(user_id)
        excluded = list(INTERNAL_OPERATION_TYPES)

        total = int(
            (
                await self.session.execute(
                    select(func.count(func.distinct(LedgerTransaction.id)))
                    .select_from(LedgerTransaction)
                    .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
                    .where(
                        LedgerTransaction.status == LedgerTransactionStatus.POSTED,
                        LedgerTransaction.operation_type.notin_(excluded),
                        LedgerEntry.account_id.in_(owned_accounts),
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
                )
                .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
                .where(
                    LedgerTransaction.status == LedgerTransactionStatus.POSTED,
                    LedgerTransaction.operation_type.notin_(excluded),
                    LedgerEntry.account_id.in_(owned_accounts),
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

        transaction_ids = [row.id for row in rows]
        amounts = await self._amounts(transaction_ids, owned_accounts)
        campaign_titles, attempt_titles = await self._reference_titles(user_id, rows)

        items = []
        for row in rows:
            reference_kind, reference_value = _reference_fields(
                row.reference_type,
                row.reference_id,
                campaign_titles,
                attempt_titles,
            )
            items.append(
                HistoryEntry(
                    transaction_id=row.id,
                    operation_type=_enum_value(row.operation_type),
                    amount=amounts.get(row.id, 0),
                    status=_enum_value(row.status),
                    reference_type=row.reference_type,
                    reference_id=row.reference_id,
                    posted_at=row.posted_at,
                    reference_kind=reference_kind,
                    reference_value=reference_value,
                )
            )

        pages = max(1, (total + page_size - 1) // page_size)
        return HistoryPage(
            items=items,
            page=current_page,
            pages=pages,
            total=total,
            page_size=page_size,
        )

    async def _amounts(self, transaction_ids: list[int], owned_accounts) -> dict[int, int]:
        if not transaction_ids:
            return {}
        rows = (
            await self.session.execute(
                select(
                    LedgerEntry.transaction_id,
                    LedgerEntry.amount,
                    WalletAccount.account_type,
                )
                .join(WalletAccount, WalletAccount.id == LedgerEntry.account_id)
                .where(
                    LedgerEntry.transaction_id.in_(transaction_ids),
                    LedgerEntry.account_id.in_(owned_accounts),
                )
            )
        ).all()

        available: dict[int, int] = defaultdict(int)
        escrow: dict[int, int] = defaultdict(int)
        for row in rows:
            if row.account_type == WalletAccountType.USER_AVAILABLE:
                available[row.transaction_id] += row.amount
            else:
                escrow[row.transaction_id] += row.amount

        # A transaction that changes the spendable balance is shown from that
        # perspective. A transaction that only consumes or restores the user's
        # escrow is shown from the escrow perspective.
        return {
            transaction_id: (
                available[transaction_id]
                if transaction_id in available
                else escrow.get(transaction_id, 0)
            )
            for transaction_id in transaction_ids
        }

    async def _reference_titles(self, user_id: int, rows) -> tuple[dict[int, str], dict[int, str]]:
        campaign_ids = {row.reference_id for row in rows if row.reference_type == "campaign"}
        attempt_ids = {row.reference_id for row in rows if row.reference_type == "task_attempt"}

        campaign_titles: dict[int, str] = {}
        if campaign_ids:
            result = await self.session.execute(
                select(Campaign.id, Campaign.title).where(
                    Campaign.id.in_(campaign_ids),
                    Campaign.owner_id == user_id,
                )
            )
            campaign_titles = {row.id: row.title for row in result if row.title}

        attempt_titles: dict[int, str] = {}
        if attempt_ids:
            result = await self.session.execute(
                select(TaskAttempt.id, Campaign.title)
                .join(Task, Task.id == TaskAttempt.task_id)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(
                    TaskAttempt.id.in_(attempt_ids),
                    or_(TaskAttempt.user_id == user_id, Campaign.owner_id == user_id),
                )
            )
            attempt_titles = {row.id: row.title for row in result if row.title}

        return campaign_titles, attempt_titles
