"""Pure ledger rules: entry shape, account signs, idempotency keys, referral math."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from pr_point.domain.enums import WalletAccountType

CURRENCY_PTS = "PTS"
BPS_DENOMINATOR = 10_000
MAX_IDEMPOTENCY_KEY_LENGTH = 160

NON_NEGATIVE_ACCOUNT_TYPES: frozenset[WalletAccountType] = frozenset(
    {
        WalletAccountType.USER_AVAILABLE,
        WalletAccountType.CAMPAIGN_ESCROW,
        WalletAccountType.ATTEMPT_ESCROW,
        WalletAccountType.CHEQUE_ESCROW,
        WalletAccountType.REFUND_ESCROW,
        WalletAccountType.PLATFORM_FEE_REVENUE,
        WalletAccountType.MARKETING_BUDGET,
        WalletAccountType.REFERRAL_PAYABLE,
    }
)
NON_POSITIVE_ACCOUNT_TYPES: frozenset[WalletAccountType] = frozenset(
    {WalletAccountType.REFERRAL_EXPENSE}
)
UNRESTRICTED_ACCOUNT_TYPES: frozenset[WalletAccountType] = frozenset(
    {WalletAccountType.PLATFORM_ADJUSTMENT, WalletAccountType.PAYMENT_CLEARING}
)


class LedgerError(RuntimeError):
    """Base class for ledger failures that are safe to map to a user response."""


class LedgerValidationError(LedgerError):
    """The requested entry plan is structurally invalid."""


class InsufficientBalanceError(LedgerError):
    """A balance rule would be violated by the requested posting."""


class AccountNotFoundError(LedgerError):
    """An account referenced by the posting does not exist."""


class AccountStateError(LedgerError):
    """An account is frozen, closed, or uses the wrong currency."""


class IdempotencyConflictError(LedgerError):
    """A key was reused for a different financial operation."""


@dataclass(frozen=True, slots=True)
class EntrySpec:
    account_id: int
    amount: int


def validate_entry_plan(entries: tuple[EntrySpec, ...]) -> None:
    """Validate every application-level rule before touching PostgreSQL."""
    if len(entries) < 2:
        raise LedgerValidationError("a ledger transaction requires at least two entries")
    accounts: set[int] = set()
    total = 0
    for entry in entries:
        if entry.amount == 0:
            raise LedgerValidationError("ledger entry amounts must be non-zero")
        if entry.account_id in accounts:
            raise LedgerValidationError("one account may appear only once per transaction")
        accounts.add(entry.account_id)
        total += entry.amount
    if total != 0:
        raise LedgerValidationError(f"ledger entries must sum to zero, got {total}")


def balance_allowed(account_type: WalletAccountType, balance: int) -> bool:
    if account_type in NON_NEGATIVE_ACCOUNT_TYPES:
        return balance >= 0
    if account_type in NON_POSITIVE_ACCOUNT_TYPES:
        return balance <= 0
    return True


def calculate_referral_reward(
    base_reward: int, rate_bps: int, carry_before: int
) -> tuple[int, int]:
    """Return ``(reward_points, carry_after)`` using integer arithmetic only."""
    if base_reward < 0:
        raise LedgerValidationError("base reward cannot be negative")
    if not 0 <= rate_bps <= BPS_DENOMINATOR:
        raise LedgerValidationError("referral rate must be within 0..10000 bps")
    if not 0 <= carry_before < BPS_DENOMINATOR:
        raise LedgerValidationError("carry must be within 0..9999")
    raw = base_reward * rate_bps + carry_before
    return raw // BPS_DENOMINATOR, raw % BPS_DENOMINATOR


def validate_idempotency_key(key: str) -> None:
    if not key or len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise LedgerValidationError(
            f"idempotency key must contain 1..{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
        )


def campaign_fund_key(campaign_id: int, operation_id: UUID) -> str:
    return f"campaign_fund:{campaign_id}:{operation_id}"


def campaign_refund_key(campaign_id: int, operation_id: UUID) -> str:
    return f"campaign_refund:{campaign_id}:{operation_id}"


def attempt_reserve_key(attempt_id: int) -> str:
    return f"task_attempt_reserve:{attempt_id}"


def attempt_settlement_key(attempt_id: int) -> str:
    return f"task_attempt_settlement:{attempt_id}"


def attempt_release_key(attempt_id: int) -> str:
    return f"task_attempt_release:{attempt_id}"


def cheque_create_key(cheque_id: int) -> str:
    return f"cheque_create:{cheque_id}"


def cheque_claim_key(cheque_id: int, user_id: int) -> str:
    return f"cheque_claim:{cheque_id}:{user_id}"


def cheque_refund_key(cheque_id: int, operation_id: UUID) -> str:
    return f"cheque_refund:{cheque_id}:{operation_id}"


def stars_payment_key(telegram_payment_charge_id: str) -> str:
    return f"stars_payment:{telegram_payment_charge_id}"


def stars_refund_key(order_id: int, operation_id: UUID) -> str:
    return f"stars_refund:{order_id}:{operation_id}"


def stars_refund_reserve_key(order_id: int, operation_id: UUID) -> str:
    return f"stars_refund_reserve:{order_id}:{operation_id}"


def stars_refund_release_key(order_id: int, operation_id: UUID) -> str:
    return f"stars_refund_release:{order_id}:{operation_id}"


def referral_accrual_key(completion_id: int) -> str:
    return f"referral_accrual:{completion_id}"


def referral_reward_key(completion_id: int) -> str:
    return f"referral_reward:{completion_id}"


def referral_settlement_key(reward_id: int, operation_id: UUID) -> str:
    return f"referral_settlement:{reward_id}:{operation_id}"


def admin_adjustment_key(operation_id: UUID) -> str:
    return f"admin_adjustment:{operation_id}"
