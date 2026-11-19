"""Referral reward accounting: carry, funded payout, accrual, later settlement."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    LedgerOperationType,
    ReferralRewardStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import (
    EntrySpec,
    InsufficientBalanceError,
    LedgerValidationError,
    calculate_referral_reward,
    referral_accrual_key,
    referral_reward_key,
    referral_settlement_key,
)
from pr_point.infrastructure.db.ledger import PostingResult, WalletLedgerService
from pr_point.infrastructure.db.models.referral import ReferralCarry, ReferralReward


class ReferralService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.ledger = WalletLedgerService(session)

    async def _lock_carry(self, referrer_id: int, rate_bps: int) -> ReferralCarry:
        await self.session.execute(
            pg_insert(ReferralCarry)
            .values(referrer_id=referrer_id, rate_bps=rate_bps, numerator=0)
            .on_conflict_do_nothing(index_elements=["referrer_id", "rate_bps"])
        )
        carry = (
            await self.session.execute(
                select(ReferralCarry)
                .where(
                    ReferralCarry.referrer_id == referrer_id,
                    ReferralCarry.rate_bps == rate_bps,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return carry

    async def create_reward(
        self,
        *,
        completion_id: int,
        referrer_id: int,
        referred_user_id: int,
        base_reward: int,
        rate_bps: int,
    ) -> ReferralReward:
        """Create the reward row and post the funded or unfunded entries.

        The row is created even for a zero whole-Point reward; no ledger
        transaction exists in that case.
        """
        existing = (
            await self.session.execute(
                select(ReferralReward).where(ReferralReward.completion_id == completion_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        carry = await self._lock_carry(referrer_id, rate_bps)
        reward_points, carry_after = calculate_referral_reward(
            base_reward, rate_bps, carry.numerator
        )

        carry_before = carry.numerator
        carry.numerator = carry_after
        carry.updated_at = datetime.now(UTC)

        def build_reward(
            status: ReferralRewardStatus,
            *,
            payout_transaction_id: int | None = None,
            accrual_transaction_id: int | None = None,
        ) -> ReferralReward:
            return ReferralReward(
                referrer_id=referrer_id,
                referred_user_id=referred_user_id,
                completion_id=completion_id,
                base_reward_amount=base_reward,
                rate_bps=rate_bps,
                reward_amount=reward_points,
                carry_before=carry_before,
                carry_after=carry_after,
                status=status,
                payout_transaction_id=payout_transaction_id,
                accrual_transaction_id=accrual_transaction_id,
                paid_at=datetime.now(UTC) if payout_transaction_id is not None else None,
            )

        if reward_points == 0:
            reward = build_reward(ReferralRewardStatus.CALCULATED)
            self.session.add(reward)
            await self.session.flush()
            return reward

        referrer_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=referrer_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        budget = await self.ledger.get_system_account(WalletAccountType.MARKETING_BUDGET)
        expense = await self.ledger.get_system_account(WalletAccountType.REFERRAL_EXPENSE)
        payable = await self.ledger.get_system_account(WalletAccountType.REFERRAL_PAYABLE)

        locked = await self.ledger.lock_accounts(
            [referrer_account.id, budget.id, expense.id, payable.id]
        )
        budget_locked = locked[budget.id]

        if budget_locked.balance >= reward_points:
            result = await self.ledger.post(
                operation_type=LedgerOperationType.REFERRAL_REWARD,
                idempotency_key=referral_reward_key(completion_id),
                reference_type="task_completion",
                reference_id=completion_id,
                description_code="referral.reward.funded",
                entries=(
                    EntrySpec(account_id=budget.id, amount=-reward_points),
                    EntrySpec(account_id=referrer_account.id, amount=reward_points),
                ),
                metadata={"rate_bps": rate_bps},
                accounts_locked=True,
            )
            reward = build_reward(
                ReferralRewardStatus.PAID, payout_transaction_id=result.transaction_id
            )
        else:
            result = await self.ledger.post(
                operation_type=LedgerOperationType.REFERRAL_ACCRUAL,
                idempotency_key=referral_accrual_key(completion_id),
                reference_type="task_completion",
                reference_id=completion_id,
                description_code="referral.reward.accrued",
                entries=(
                    EntrySpec(account_id=expense.id, amount=-reward_points),
                    EntrySpec(account_id=payable.id, amount=reward_points),
                ),
                metadata={"rate_bps": rate_bps},
                accounts_locked=True,
            )
            reward = build_reward(
                ReferralRewardStatus.ACCRUED, accrual_transaction_id=result.transaction_id
            )

        self.session.add(reward)
        await self.session.flush()
        return reward

    async def settle_accrued(
        self,
        *,
        reward_id: int,
        payout_operation_id: UUID | None = None,
    ) -> PostingResult:
        """Settle one accrued reward from marketing budget in one transaction."""
        operation_id = payout_operation_id or uuid4()
        reward = (
            await self.session.execute(
                select(ReferralReward)
                .where(ReferralReward.id == reward_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if reward is None:
            raise LedgerValidationError(f"referral reward {reward_id} does not exist")
        if reward.status is ReferralRewardStatus.PAID:
            assert reward.payout_transaction_id is not None
            return PostingResult(transaction_id=reward.payout_transaction_id, created=False)
        if reward.status is not ReferralRewardStatus.ACCRUED:
            raise LedgerValidationError(
                f"referral reward {reward_id} is not accrued and cannot be settled"
            )

        referrer_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=reward.referrer_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        budget = await self.ledger.get_system_account(WalletAccountType.MARKETING_BUDGET)
        expense = await self.ledger.get_system_account(WalletAccountType.REFERRAL_EXPENSE)
        payable = await self.ledger.get_system_account(WalletAccountType.REFERRAL_PAYABLE)

        locked = await self.ledger.lock_accounts(
            [referrer_account.id, budget.id, expense.id, payable.id]
        )
        if locked[budget.id].balance < reward.reward_amount:
            raise InsufficientBalanceError(
                "marketing budget cannot cover the accrued referral settlement"
            )

        result = await self.ledger.post(
            operation_type=LedgerOperationType.REFERRAL_SETTLEMENT,
            idempotency_key=referral_settlement_key(reward.id, operation_id),
            reference_type="referral_reward",
            reference_id=reward.id,
            description_code="referral.settlement.accrued",
            entries=(
                EntrySpec(account_id=budget.id, amount=-reward.reward_amount),
                EntrySpec(account_id=expense.id, amount=reward.reward_amount),
                EntrySpec(account_id=payable.id, amount=-reward.reward_amount),
                EntrySpec(account_id=referrer_account.id, amount=reward.reward_amount),
            ),
            metadata={"payout_operation_id": str(operation_id)},
            accounts_locked=True,
        )
        reward.status = ReferralRewardStatus.PAID
        reward.payout_transaction_id = result.transaction_id
        reward.paid_at = datetime.now(UTC)
        await self.session.flush()
        return result

    async def reverse_reward(
        self, *, reward_id: int, operation_id: UUID | None = None
    ) -> PostingResult:
        """Compensate a paid or accrued referral without editing history."""
        op_id = operation_id or uuid4()
        reward = (
            await self.session.execute(
                select(ReferralReward)
                .where(ReferralReward.id == reward_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if reward is None:
            raise LedgerValidationError(f"referral reward {reward_id} does not exist")
        if reward.status is ReferralRewardStatus.REVERSED:
            assert reward.reversal_transaction_id is not None
            return PostingResult(transaction_id=reward.reversal_transaction_id, created=False)
        if reward.status is ReferralRewardStatus.CALCULATED:
            raise LedgerValidationError("a zero reward has no ledger transaction to reverse")

        referrer_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=reward.referrer_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        budget = await self.ledger.get_system_account(WalletAccountType.MARKETING_BUDGET)
        expense = await self.ledger.get_system_account(WalletAccountType.REFERRAL_EXPENSE)
        payable = await self.ledger.get_system_account(WalletAccountType.REFERRAL_PAYABLE)
        locked = await self.ledger.lock_accounts(
            [referrer_account.id, budget.id, expense.id, payable.id]
        )

        if reward.status is ReferralRewardStatus.PAID:
            if locked[referrer_account.id].balance < reward.reward_amount:
                raise InsufficientBalanceError(
                    "referrer already spent the reward; route the case to support review"
                )
            entries = (
                EntrySpec(account_id=referrer_account.id, amount=-reward.reward_amount),
                EntrySpec(account_id=budget.id, amount=reward.reward_amount),
            )
        else:
            entries = (
                EntrySpec(account_id=payable.id, amount=-reward.reward_amount),
                EntrySpec(account_id=expense.id, amount=reward.reward_amount),
            )

        result = await self.ledger.post(
            operation_type=LedgerOperationType.REVERSAL,
            idempotency_key=f"referral_reversal:{reward.id}:{op_id}",
            reference_type="referral_reward",
            reference_id=reward.id,
            description_code="referral.reversal",
            entries=entries,
            metadata={"reversal_operation_id": str(op_id)},
            reverses_transaction_id=(reward.payout_transaction_id or reward.accrual_transaction_id),
            accounts_locked=True,
        )
        reward.status = ReferralRewardStatus.REVERSED
        reward.reversal_transaction_id = result.transaction_id
        reward.reversed_at = datetime.now(UTC)
        await self.session.flush()
        return result
