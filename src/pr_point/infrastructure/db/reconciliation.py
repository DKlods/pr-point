"""Reconciliation queries for ledger, balances, campaigns, cheques, referrals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(slots=True)
class ReconciliationIssue:
    code: str
    detail: dict[str, Any]


@dataclass(slots=True)
class ReconciliationReport:
    issues: list[ReconciliationIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def codes(self) -> set[str]:
        return {issue.code for issue in self.issues}


_ACCOUNT_DRIFT = """
SELECT a.id, a.owner_type, a.owner_id, a.account_type, a.balance,
       COALESCE(SUM(e.amount), 0) AS ledger_sum
FROM wallet_accounts a
LEFT JOIN ledger_entries e ON e.account_id = a.id
GROUP BY a.id
HAVING a.balance <> COALESCE(SUM(e.amount), 0)
ORDER BY a.id
"""

_INVALID_TRANSACTIONS = """
SELECT t.id, COUNT(e.id) AS entry_count,
       COUNT(*) FILTER (WHERE e.amount <> 0) AS nonzero_count,
       COALESCE(SUM(e.amount), 0) AS total
FROM ledger_transactions t
LEFT JOIN ledger_entries e ON e.transaction_id = t.id
WHERE t.status = 'posted'
GROUP BY t.id
HAVING COALESCE(SUM(e.amount), 0) <> 0
    OR COUNT(e.id) < 2
    OR COUNT(*) FILTER (WHERE e.amount <> 0) < 2
ORDER BY t.id
"""

_ORPHAN_ENTRIES = """
SELECT e.id
FROM ledger_entries e
LEFT JOIN ledger_transactions t ON t.id = e.transaction_id
LEFT JOIN wallet_accounts a ON a.id = e.account_id
WHERE t.id IS NULL OR a.id IS NULL
ORDER BY e.id
"""

_SIGN_VIOLATIONS = """
SELECT id, owner_type, owner_id, account_type, balance
FROM wallet_accounts
WHERE (account_type IN ('user_available','campaign_escrow','attempt_escrow',
                        'cheque_escrow','refund_escrow','platform_fee_revenue',
                        'marketing_budget','referral_payable')
       AND balance < 0)
   OR (account_type = 'referral_expense' AND balance > 0)
ORDER BY id
"""

_REFERRAL_ACCRUED_SUM = """
SELECT COALESCE(SUM(reward_amount), 0) AS accrued
FROM referral_rewards
WHERE status = 'accrued'
"""

_REFERRAL_BAD_STATUS = """
SELECT id, status, reward_amount, accrual_transaction_id, payout_transaction_id
FROM referral_rewards
WHERE (status = 'paid' AND payout_transaction_id IS NULL)
   OR (status IN ('calculated','accrued') AND payout_transaction_id IS NOT NULL)
   OR (status = 'accrued' AND accrual_transaction_id IS NULL)
ORDER BY id
"""

_CAMPAIGN_INVARIANT = """
SELECT c.id,
       COALESCE((
           SELECT SUM(f.amount) FROM campaign_funding_operations f
           WHERE f.campaign_id = c.id AND f.status = 'confirmed'
       ), 0) AS funded,
       COALESCE((
           SELECT w.balance FROM wallet_accounts w
           WHERE w.owner_type = 'campaign' AND w.owner_id = c.id
             AND w.account_type = 'campaign_escrow'
       ), 0) AS escrow,
       COALESCE((
           SELECT SUM(w.balance)
           FROM task_attempts ta
           JOIN tasks t ON t.id = ta.task_id
           JOIN wallet_accounts w ON w.id = ta.escrow_account_id
           WHERE t.campaign_id = c.id
       ), 0) AS reserved,
       COALESCE((
           SELECT SUM(tc.gross_cost)
           FROM task_completions tc
           JOIN tasks t ON t.id = tc.task_id
           WHERE t.campaign_id = c.id AND tc.status = 'settled'
       ), 0) AS settled,
       COALESCE((
           SELECT SUM(r.amount) FROM campaign_refund_operations r
           WHERE r.campaign_id = c.id AND r.ledger_transaction_id IS NOT NULL
       ), 0) AS refunded
FROM campaigns c
ORDER BY c.id
"""

_CHEQUE_INVARIANT = """
SELECT ch.id, ch.amount_total, ch.activation_count, ch.amount_per_activation,
       COALESCE((
           SELECT w.balance FROM wallet_accounts w WHERE w.id = ch.escrow_account_id
       ), 0) AS escrow,
       COALESCE((
           SELECT SUM(cc.amount) FROM cheque_claims cc WHERE cc.cheque_id = ch.id
       ), 0) AS claims
FROM cheques ch
WHERE ch.status IN ('active','partially_claimed','fully_claimed')
ORDER BY ch.id
"""

_STARS_MISSING_TOPUP = """
SELECT o.id, o.status
FROM star_orders o
WHERE o.status IN ('paid','refund_pending','reconciling','refunded')
  AND NOT EXISTS (
      SELECT 1 FROM ledger_transactions t
      WHERE t.reference_type = 'star_order' AND t.reference_id = o.id
        AND t.operation_type = 'stars_topup' AND t.status = 'posted'
  )
ORDER BY o.id
"""

_STARS_MISSING_REFUND = """
SELECT o.id
FROM star_orders o
WHERE o.status = 'refunded'
  AND NOT EXISTS (
      SELECT 1 FROM ledger_transactions t
      WHERE t.reference_type = 'star_order' AND t.reference_id = o.id
        AND t.operation_type = 'stars_refund' AND t.status = 'posted'
  )
ORDER BY o.id
"""


class ReconciliationService:
    """Read-only invariant checks. It never auto-corrects a balance."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def run(self) -> ReconciliationReport:
        report = ReconciliationReport()

        for row in await self._rows(_ACCOUNT_DRIFT):
            report.issues.append(ReconciliationIssue("account_balance_drift", row))
        for row in await self._rows(_INVALID_TRANSACTIONS):
            report.issues.append(ReconciliationIssue("invalid_ledger_transaction", row))
        for row in await self._rows(_ORPHAN_ENTRIES):
            report.issues.append(ReconciliationIssue("orphan_ledger_entry", row))
        for row in await self._rows(_SIGN_VIOLATIONS):
            report.issues.append(ReconciliationIssue("prohibited_negative_balance", row))
        for row in await self._rows(_REFERRAL_BAD_STATUS):
            report.issues.append(ReconciliationIssue("referral_status_mismatch", row))

        accrued = await self._scalar(_REFERRAL_ACCRUED_SUM, "accrued")
        payable = await self._system_balance("referral_payable")
        expense = await self._system_balance("referral_expense")
        if payable != accrued:
            report.issues.append(
                ReconciliationIssue(
                    "referral_payable_mismatch",
                    {"payable": payable, "accrued": accrued},
                )
            )
        if expense != -accrued:
            report.issues.append(
                ReconciliationIssue(
                    "referral_expense_mismatch",
                    {"expense": expense, "accrued": accrued},
                )
            )

        for row in await self._rows(_CAMPAIGN_INVARIANT):
            if row["funded"] != (
                row["escrow"] + row["reserved"] + row["settled"] + row["refunded"]
            ):
                report.issues.append(ReconciliationIssue("campaign_invariant", row))

        for row in await self._rows(_CHEQUE_INVARIANT):
            expected_claims = row["activation_count"] * row["amount_per_activation"]
            if (
                row["escrow"] + row["claims"] != row["amount_total"]
                or row["claims"] != expected_claims
            ):
                report.issues.append(ReconciliationIssue("cheque_invariant", row))

        for row in await self._rows(_STARS_MISSING_TOPUP):
            report.issues.append(ReconciliationIssue("stars_missing_topup", row))
        for row in await self._rows(_STARS_MISSING_REFUND):
            report.issues.append(ReconciliationIssue("stars_missing_refund", row))

        return report

    async def _rows(self, sql: str) -> list[dict[str, Any]]:
        result = await self.session.execute(text(sql))
        return [dict(row) for row in result.mappings()]

    async def _scalar(self, sql: str, key: str) -> int:
        result = await self.session.execute(text(sql))
        value = result.scalar_one()
        return int(value) if value is not None else 0

    async def _system_balance(self, account_type: str) -> int:
        result = await self.session.execute(
            text(
                "SELECT balance FROM wallet_accounts "
                "WHERE owner_type = 'system' AND owner_id = 0 AND account_type = :type"
            ),
            {"type": account_type},
        )
        value = result.scalar_one_or_none()
        return int(value) if value is not None else 0
