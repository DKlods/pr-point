"""Atomic attempt settlement and exactly-once reservation release."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.campaign_anomaly import (
    AUTO_REVIEW_ELIGIBLE_STATUSES,
    detect_auto_escrow_anomaly,
    load_existing_campaign_escrow,
    route_auto_campaign_to_policy_review,
)
from pr_point.application.campaign_finance import (
    maybe_finalize_cancellation,
    refund_unreserved_escrow,
)
from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import ACTIVE_ATTEMPT_STATUSES
from pr_point.application.economy import load_referral_rates
from pr_point.application.levels import refresh_user_level
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    LedgerOperationType,
    TaskStatus,
    TaskType,
    WaiverStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec, attempt_release_key, attempt_settlement_key
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoSourceConnection,
    Campaign,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.payment import FeeWaiver
from pr_point.infrastructure.db.models.task_execution import TaskAttempt, TaskCompletion
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.referral import ReferralService
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

UNAVAILABLE_CAMPAIGN_STATUSES = frozenset(
    {
        CampaignStatus.CANCELLED,
        CampaignStatus.REJECTED,
        CampaignStatus.EXPIRED,
        CampaignStatus.COMPLETED,
    }
)
UNAVAILABLE_TASK_STATUSES = frozenset(
    {TaskStatus.CANCELLED, TaskStatus.REJECTED, TaskStatus.UNAVAILABLE}
)


class SettlementError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class SettlementOutcome:
    attempt_id: int
    status: str
    completion_id: int | None
    reward_points: int
    platform_fee_points: int
    fee_rate_bps: int
    fee_waiver_id: int | None
    duplicate: bool
    expired: bool = False
    released: bool = False


@dataclass(frozen=True, slots=True)
class ReleaseOutcome:
    attempt_id: int
    released: bool
    status: str
    destination: str


class SettlementService:
    def __init__(self, session: AsyncSession, *, clock: Clock | None = None) -> None:
        self.session = session
        self.ledger = WalletLedgerService(session)
        self.clock = clock or DatabaseClock()

    async def settle_attempt(
        self,
        attempt_id: int,
        *,
        user_id: int,
        verifier_result: dict[str, object],
        submission_id: int | None = None,
    ) -> SettlementOutcome:
        user, attempt, task, campaign, auto_campaign = await self._lock_context(attempt_id)
        if attempt is None:
            raise SettlementError("attempt_not_found")
        if attempt.user_id != user_id:
            raise SettlementError("attempt_not_owned")

        if attempt.status is AttemptStatus.SETTLED:
            completion = await self._completion_for_attempt(attempt.id)
            if completion is None:
                raise SettlementError("settled_without_completion")
            if auto_campaign is not None:
                await self._route_auto_anomaly_if_needed(campaign, auto_campaign, flush=False)
            return self._outcome(completion, duplicate=True)

        if attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            raise SettlementError("attempt_not_active")

        current = await self.clock.now(self.session)

        # Timed-confirmation tasks share this settlement path. The server-side
        # gate is enforced here as well as in the view-post service so no other
        # caller can settle before ``confirm_after``. A missing gate is a
        # corrupt state and fails closed instead of being treated as ready.
        if task.task_type is TaskType.VIEW_POST:
            if attempt.confirm_after is None:
                raise SettlementError("view_gate_missing")
            if attempt.confirm_after > current:
                raise SettlementError("view_not_ready")

        if attempt.expires_at <= current:
            release = await self._release_locked(
                attempt,
                task=task,
                campaign=campaign,
                auto_campaign=auto_campaign,
                status=AttemptStatus.EXPIRED,
                failure_code="expired",
                now=current,
            )
            if not release.released:
                return self._unreleased_outcome(attempt)
            return self._released_outcome(attempt, expired=True)

        existing = await self._completion_for_attempt(attempt.id)
        if existing is not None:
            attempt.status = AttemptStatus.SETTLED
            attempt.settled_at = attempt.settled_at or current
            attempt.closed_at = attempt.closed_at or current
            await self.session.flush()
            if auto_campaign is not None:
                await self._route_auto_anomaly_if_needed(campaign, auto_campaign, flush=False)
            return self._outcome(existing, duplicate=True)

        if (
            task.status in UNAVAILABLE_TASK_STATUSES
            or campaign.status in UNAVAILABLE_CAMPAIGN_STATUSES
        ):
            release = await self._release_locked(
                attempt,
                task=task,
                campaign=campaign,
                auto_campaign=auto_campaign,
                status=AttemptStatus.FAILED,
                failure_code="task_unavailable",
                now=current,
            )
            if not release.released:
                return self._unreleased_outcome(attempt)
            return self._released_outcome(attempt)

        if task.completed_count >= task.max_completions:
            release = await self._release_locked(
                attempt,
                task=task,
                campaign=campaign,
                auto_campaign=auto_campaign,
                status=AttemptStatus.FAILED,
                failure_code="capacity_reached",
                now=current,
            )
            if not release.released:
                return self._unreleased_outcome(attempt)
            return self._released_outcome(attempt)

        # The performer row was already locked first by ``_lock_context`` in
        # the documented global order, before the auto/campaign/task tiers, so
        # concurrent settlements cannot lose the completed-task increment or
        # interleave the derived level update and cannot deadlock with other
        # User-locking flows.
        if user is None:
            raise SettlementError("attempt_owner_missing")

        waiver = await self._active_waiver(user.id, current)
        effective_fee_bps = 0 if waiver is not None else attempt.fee_rate_bps
        gross = attempt.reserved_amount
        platform_fee = gross * effective_fee_bps // 10_000
        performer_reward = gross - platform_fee

        escrow = await self.session.get(WalletAccount, attempt.escrow_account_id)
        if escrow is None:
            raise SettlementError("attempt_escrow_missing")
        performer_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        fee_account = await self.ledger.get_system_account(WalletAccountType.PLATFORM_FEE_REVENUE)
        if auto_campaign is not None:
            # Auto-campaign anomalies must fail closed: never recreate a
            # missing campaign escrow account as a side effect of settlement.
            campaign_escrow = await load_existing_campaign_escrow(self.session, campaign.id)
        else:
            campaign_escrow = await self.ledger.get_or_create_account(
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign.id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
        account_ids = [escrow.id, performer_account.id, fee_account.id]
        if campaign_escrow is not None:
            account_ids.append(campaign_escrow.id)
        locked = await self.ledger.lock_accounts(account_ids)
        if locked[escrow.id].balance < gross:
            raise SettlementError("attempt_escrow_underfunded")

        entries = [
            EntrySpec(account_id=escrow.id, amount=-gross),
            EntrySpec(account_id=performer_account.id, amount=performer_reward),
        ]
        if platform_fee:
            entries.append(EntrySpec(account_id=fee_account.id, amount=platform_fee))

        posting = await self.ledger.post(
            operation_type=LedgerOperationType.ATTEMPT_SETTLE,
            idempotency_key=attempt_settlement_key(attempt.id),
            reference_type="task_attempt",
            reference_id=attempt.id,
            description_code="task.attempt.settle",
            entries=tuple(entries),
            actor_user_id=user.id,
            metadata={
                "task_id": task.id,
                "campaign_id": campaign.id,
                "fee_rate_bps": effective_fee_bps,
                "fee_waiver_id": waiver.id if waiver is not None else None,
            },
            accounts_locked=True,
        )

        completion = TaskCompletion(
            task_id=task.id,
            user_id=user.id,
            attempt_id=attempt.id,
            submission_id=submission_id,
            verifier_type=task.task_type,
            verifier_result=verifier_result,
            gross_cost=gross,
            performer_reward=performer_reward,
            platform_fee=platform_fee,
            fee_rate_bps=effective_fee_bps,
            fee_waiver_id=waiver.id if waiver is not None else None,
            settlement_transaction_id=posting.transaction_id,
            settled_at=current,
        )
        self.session.add(completion)
        await self.session.flush()

        attempt.status = AttemptStatus.SETTLED
        attempt.settled_at = current
        attempt.closed_at = current
        task.completed_count += 1
        if task.completed_count >= task.max_completions:
            task.status = TaskStatus.COMPLETED
            task.pause_reason = None
            task.pause_detail = None
            task.closed_at = current
        user.completed_tasks_count += 1
        await refresh_user_level(self.session, user)

        auto_review = False
        if auto_campaign is not None:
            auto_review = await self._route_auto_anomaly_if_needed(campaign, auto_campaign)

        if not auto_review and campaign.status is CampaignStatus.ACTIVE:
            expired = campaign.expires_at is not None and campaign.expires_at <= current
            if auto_campaign is not None:
                completed_total = await self._campaign_completed_total(campaign.id)
                capacity_reached = completed_total >= campaign.max_completions
                if expired:
                    # Preserve the explicit staged expiry drain: refund the
                    # unreserved escrow now and finalize as EXPIRED once no
                    # live reservation remains (never as COMPLETED unless the
                    # normal capacity rule allows it).
                    campaign.status = CampaignStatus.DRAINING
                    campaign.draining_started_at = current
                    campaign.activated_at = campaign.activated_at or current
                    campaign.cancellation_requested_at = (
                        campaign.cancellation_requested_at or current
                    )
                    campaign.pause_reason = None
                    campaign.pause_detail = "expiry_pending"
                    if auto_campaign.is_active:
                        auto_campaign.is_active = False
                        auto_campaign.queue_epoch += 1
                    await self.session.flush()
                    if await self._campaign_active_reservation_count(campaign.id) > 0:
                        # Staged drain: unreserved escrow returns now while
                        # live reservations keep their normal resolution rules;
                        # the last release finalizes and refunds the remainder.
                        await refund_unreserved_escrow(
                            self.session,
                            campaign,
                            actor_user_id=campaign.owner_id,
                            reason_code="expired",
                        )
                elif capacity_reached:
                    # Permanent exhaustion C >= M is the only capacity drain
                    # for an auto campaign: never DRAINING with C < M, and an
                    # escrow anomaly was already routed to policy review.
                    campaign.status = CampaignStatus.DRAINING
                    campaign.draining_started_at = current
                    campaign.activated_at = campaign.activated_at or current
                    if auto_campaign.is_active:
                        # D4/D8: a capacity-draining auto campaign never
                        # accepts new source posts. Bumping the epoch
                        # invalidates old work before the async sweep.
                        auto_campaign.is_active = False
                        auto_campaign.queue_epoch += 1
                    await self._maybe_finalize_capacity_drain(campaign, auto_campaign, current)
            else:
                capacity_reached = task.completed_count >= task.max_completions
                escrow_low = locked[campaign_escrow.id].balance < campaign.gross_cost_per_completion
                if capacity_reached or escrow_low or expired:
                    campaign.status = CampaignStatus.DRAINING
                    campaign.draining_started_at = current
                    campaign.activated_at = campaign.activated_at or current
                    await self._maybe_finalize_capacity_drain(campaign, auto_campaign, current)
        elif (
            not auto_review
            and campaign.status is CampaignStatus.DRAINING
            and campaign.cancellation_requested_at is None
        ):
            await self._maybe_finalize_capacity_drain(campaign, auto_campaign, current)

        if not auto_review:
            await maybe_finalize_cancellation(self.session, campaign, now=current)

        if user.referred_by_user_id is not None:
            # The rate is selected from the referred user's Premium snapshot at
            # settlement time, then stored on the reward for auditability.
            rates = await load_referral_rates(self.session)
            await ReferralService(self.session).create_reward(
                completion_id=completion.id,
                referrer_id=user.referred_by_user_id,
                referred_user_id=user.id,
                base_reward=performer_reward,
                rate_bps=rates.for_premium(user.is_premium),
            )

        await enqueue_notification(
            self.session,
            event_type="task.settled",
            template_key="notify.task.settled",
            idempotency_key=f"task_settled:{attempt.id}",
            locale=user.locale,
            recipient_user_id=user.id,
            telegram_chat_id=user.telegram_id,
            params={
                "task_id": task.id,
                "reward": performer_reward,
                "fee": platform_fee,
            },
        )
        owner = await self.session.get(User, campaign.owner_id)
        if owner is not None:
            await enqueue_notification(
                self.session,
                event_type="task.completed",
                template_key="notify.task.completed_owner",
                idempotency_key=f"task_completed_owner:{attempt.id}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"task_id": task.id},
            )
        await self.session.flush()
        return self._outcome(completion, duplicate=False)

    async def release_attempt(
        self,
        attempt_id: int,
        *,
        status: AttemptStatus = AttemptStatus.FAILED,
        failure_code: str = "verification_failed",
        user_id: int | None = None,
    ) -> ReleaseOutcome:
        if status not in {AttemptStatus.FAILED, AttemptStatus.EXPIRED, AttemptStatus.CANCELLED}:
            raise SettlementError("release_status_invalid")
        _user, attempt, task, campaign, auto_campaign = await self._lock_context(attempt_id)
        if attempt is None:
            raise SettlementError("attempt_not_found")
        if user_id is not None and attempt.user_id != user_id:
            raise SettlementError("attempt_not_owned")
        if attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            return ReleaseOutcome(
                attempt_id=attempt.id,
                released=False,
                status=attempt.status.value,
                destination="none",
            )
        current = await self.clock.now(self.session)
        return await self._release_locked(
            attempt,
            task=task,
            campaign=campaign,
            auto_campaign=auto_campaign,
            status=status,
            failure_code=failure_code,
            now=current,
        )

    async def lock_attempt_context(
        self, attempt_id: int
    ) -> tuple[
        User | None,
        TaskAttempt | None,
        Task | None,
        Campaign | None,
        AutoCampaign | None,
    ]:
        """Acquire the full global lock order for an attempt before validation.

        Public entry point for callers that must mutate or inspect an attempt
        (nonce, reaction watermark, submission state) and later settle/release
        in the same transaction. Locking the performer ``User`` first avoids
        the reverse-order deadlock created by pre-locking ``TaskAttempt``.
        """
        return await self._lock_context(attempt_id)

    async def _read_attempt(self, attempt_id: int) -> TaskAttempt | None:
        return (
            await self.session.execute(select(TaskAttempt).where(TaskAttempt.id == attempt_id))
        ).scalar_one_or_none()

    async def _lock_context(
        self, attempt_id: int
    ) -> tuple[
        User | None,
        TaskAttempt | None,
        Task | None,
        Campaign | None,
        AutoCampaign | None,
    ]:
        """Lock in the global order: User -> source -> auto -> campaign -> task -> attempt.

        Discovery is deliberately non-locking. The performer ``User`` row is
        locked before any auto or campaign tier, matching the documented
        global lock order. A settlement may race an auto campaign pause, edit,
        or another User-locking flow; after locks are acquired the state is
        re-read and the normal availability rules decide whether the attempt
        settles or is released. No earlier-tier lock is taken after a later-tier
        lock and attempt ownership/task linkage is revalidated after locking.
        """
        initial = await self._read_attempt(attempt_id)
        if initial is None:
            return None, None, None, None, None
        initial_task = (
            await self.session.execute(select(Task).where(Task.id == initial.task_id))
        ).scalar_one_or_none()
        if initial_task is None:
            raise SettlementError("attempt_task_changed")
        auto_campaign = (
            await self.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == initial_task.campaign_id)
            )
        ).scalar_one_or_none()
        # Highest tier first: lock the performer row before any lower tier.
        user = (
            await self.session.execute(
                select(User)
                .where(User.id == initial.user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if auto_campaign is not None and auto_campaign.source_connection_id is not None:
            await self.session.execute(
                select(AutoSourceConnection.id)
                .where(AutoSourceConnection.id == auto_campaign.source_connection_id)
                .with_for_update()
            )
        if auto_campaign is not None:
            auto_campaign = (
                await self.session.execute(
                    select(AutoCampaign)
                    .where(AutoCampaign.id == auto_campaign.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
        campaign = (
            await self.session.execute(
                select(Campaign)
                .where(Campaign.id == initial_task.campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        task = (
            await self.session.execute(
                select(Task)
                .where(Task.id == initial_task.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        attempt = (
            await self.session.execute(
                select(TaskAttempt)
                .where(TaskAttempt.id == attempt_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if attempt is not None:
            if attempt.task_id != task.id:
                raise SettlementError("attempt_task_changed")
            if attempt.user_id != initial.user_id:
                raise SettlementError("attempt_owner_changed")
        return user, attempt, task, campaign, auto_campaign

    async def _route_auto_anomaly_if_needed(
        self,
        campaign: Campaign,
        auto_campaign: AutoCampaign,
        *,
        flush: bool = True,
    ) -> bool:
        """Route an auto-campaign escrow invariant anomaly to policy review.

        Returns True when an anomaly was detected (including when the campaign
        was already paused for policy review), so callers skip drain/refund
        transitions. The helper never moves money.
        """
        if campaign.status not in AUTO_REVIEW_ELIGIBLE_STATUSES:
            return False
        anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=flush)
        if anomaly is None:
            return False
        await route_auto_campaign_to_policy_review(
            self.session,
            campaign,
            auto_campaign=auto_campaign,
            anomaly=anomaly,
        )
        return True

    async def _release_locked(
        self,
        attempt: TaskAttempt,
        *,
        task: Task,
        campaign: Campaign,
        auto_campaign: AutoCampaign | None,
        status: AttemptStatus,
        failure_code: str,
        now: datetime,
    ) -> ReleaseOutcome:
        escrow = await self.session.get(WalletAccount, attempt.escrow_account_id)
        if escrow is None:
            raise SettlementError("attempt_escrow_missing")
        auto_review = False
        if auto_campaign is not None:
            destination = await load_existing_campaign_escrow(self.session, campaign.id)
            if destination is None:
                # Fail closed without recreating the missing destination or
                # inventing a compensating ledger movement: route the campaign
                # to policy review and leave the active-attempt escrow intact.
                await self._route_auto_anomaly_if_needed(campaign, auto_campaign)
                await self.session.flush()
                return ReleaseOutcome(
                    attempt_id=attempt.id,
                    released=False,
                    status=attempt.status.value,
                    destination="none",
                )
            # A persisted shortfall must be classified before the release
            # moves the reserved amount back into campaign escrow (which would
            # otherwise mask a missing/negative/insufficient state).
            auto_review = await self._route_auto_anomaly_if_needed(
                campaign, auto_campaign, flush=False
            )
        else:
            destination = await self.ledger.get_or_create_account(
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign.id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
        locked = await self.ledger.lock_accounts([escrow.id, destination.id])
        if locked[escrow.id].balance < attempt.reserved_amount:
            raise SettlementError("attempt_escrow_underfunded")

        await self.ledger.post(
            operation_type=LedgerOperationType.ATTEMPT_RELEASE,
            idempotency_key=attempt_release_key(attempt.id),
            reference_type="task_attempt",
            reference_id=attempt.id,
            description_code="task.attempt.release",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-attempt.reserved_amount),
                EntrySpec(account_id=destination.id, amount=attempt.reserved_amount),
            ),
            metadata={
                "task_id": task.id,
                "campaign_id": campaign.id,
                "status": status.value,
                "destination": "campaign_escrow",
            },
            accounts_locked=True,
        )
        attempt.status = status
        attempt.failure_code = failure_code
        attempt.closed_at = now
        await self.session.flush()

        if not auto_review and auto_campaign is not None:
            auto_review = await self._route_auto_anomaly_if_needed(
                campaign, auto_campaign, flush=False
            )

        # A capacity-related drain (manual or auto) must reopen/finalize as
        # soon as the last reservation resolves instead of remaining stuck in
        # DRAINING. Explicit cancellation/expiry drains finalize below.
        if (
            not auto_review
            and campaign.status is CampaignStatus.DRAINING
            and campaign.cancellation_requested_at is None
        ):
            await self._maybe_finalize_capacity_drain(campaign, auto_campaign, now)

        if not auto_review:
            await maybe_finalize_cancellation(self.session, campaign, now=now)

        user = await self.session.get(User, attempt.user_id)
        if user is not None:
            await enqueue_notification(
                self.session,
                event_type="task.released",
                template_key="notify.task.released",
                idempotency_key=f"task_released:{attempt.id}",
                locale=user.locale,
                recipient_user_id=user.id,
                telegram_chat_id=user.telegram_id,
                params={"task_id": task.id, "status": status.value},
            )
        await self.session.flush()
        return ReleaseOutcome(
            attempt_id=attempt.id,
            released=True,
            status=status.value,
            destination="campaign_escrow",
        )

    async def _completion_for_attempt(self, attempt_id: int) -> TaskCompletion | None:
        return (
            await self.session.execute(
                select(TaskCompletion).where(TaskCompletion.attempt_id == attempt_id)
            )
        ).scalar_one_or_none()

    async def _active_waiver(self, user_id: int, now: datetime) -> FeeWaiver | None:
        return (
            await self.session.execute(
                select(FeeWaiver)
                .where(
                    FeeWaiver.user_id == user_id,
                    FeeWaiver.status == WaiverStatus.ACTIVE,
                    FeeWaiver.starts_at <= now,
                    FeeWaiver.ends_at > now,
                )
                .order_by(FeeWaiver.ends_at, FeeWaiver.id)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _campaign_completed_total(self, campaign_id: int) -> int:
        await self.session.flush()
        return (
            await self.session.execute(
                select(func.coalesce(func.sum(Task.completed_count), 0)).where(
                    Task.campaign_id == campaign_id
                )
            )
        ).scalar_one()

    async def _campaign_active_reservation_count(self, campaign_id: int) -> int:
        await self.session.flush()
        return int(
            (
                await self.session.execute(
                    select(func.count(TaskAttempt.id))
                    .join(Task, Task.id == TaskAttempt.task_id)
                    .where(
                        Task.campaign_id == campaign_id,
                        TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                    )
                )
            ).scalar_one()
        )

    async def _maybe_finalize_capacity_drain(
        self,
        campaign: Campaign,
        auto_campaign: AutoCampaign | None,
        now: datetime,
    ) -> bool:
        """Complete a non-cancellation drain once no live reservation remains.

        A capacity-drained auto campaign only completes when ``C >= M``; a
        temporary reservation-pressure campaign stays ACTIVE and never reaches
        this helper. The integer remainder refund happens at most once.
        """
        if (
            campaign.status is not CampaignStatus.DRAINING
            or campaign.cancellation_requested_at is not None
        ):
            return False
        await self.session.flush()
        if auto_campaign is not None:
            anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=False)
            if anomaly is not None:
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
                return False
            completed_total = await self._campaign_completed_total(campaign.id)
            if completed_total < campaign.max_completions:
                return False
        if await self._campaign_has_remaining_work(campaign.id, auto=auto_campaign is not None):
            return False
        campaign.status = CampaignStatus.COMPLETED
        campaign.draining_started_at = None
        campaign.closed_at = now
        if campaign.funding_seq > 0:
            # D8: when C reaches M, the integer remainder ``B0 mod G`` is not
            # spendable and is refunded exactly once. A repeated call refunds
            # zero because the campaign is no longer DRAINING.
            await refund_unreserved_escrow(
                self.session,
                campaign,
                actor_user_id=campaign.owner_id,
                reason_code="completion_remainder",
            )
        await self.session.flush()
        return True

    async def _campaign_has_remaining_work(self, campaign_id: int, *, auto: bool = False) -> bool:
        """True while any reservation or usable capacity remains in the campaign.

        Sessions run with autoflush disabled, so pending attempt/task changes are
        flushed before the query to avoid reading stale pre-settlement state.
        An auto campaign is a stream of one-post tasks, so only live reservations
        keep its drain open; task rows alone never do.
        """
        await self.session.flush()
        active_attempt = (
            await self.session.execute(
                select(TaskAttempt.id)
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(
                    Task.campaign_id == campaign_id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if active_attempt is not None:
            return True
        if auto:
            return False
        remaining_task = (
            await self.session.execute(
                select(Task.id)
                .where(
                    Task.campaign_id == campaign_id,
                    Task.status.in_([TaskStatus.ACTIVE, TaskStatus.PAUSED]),
                    Task.completed_count < Task.max_completions,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return remaining_task is not None

    def _outcome(self, completion: TaskCompletion, *, duplicate: bool) -> SettlementOutcome:
        return SettlementOutcome(
            attempt_id=completion.attempt_id,
            status=AttemptStatus.SETTLED.value,
            completion_id=completion.id,
            reward_points=completion.performer_reward,
            platform_fee_points=completion.platform_fee,
            fee_rate_bps=completion.fee_rate_bps,
            fee_waiver_id=completion.fee_waiver_id,
            duplicate=duplicate,
        )

    def _unreleased_outcome(self, attempt: TaskAttempt) -> SettlementOutcome:
        return SettlementOutcome(
            attempt_id=attempt.id,
            status=attempt.status.value,
            completion_id=None,
            reward_points=0,
            platform_fee_points=0,
            fee_rate_bps=attempt.fee_rate_bps,
            fee_waiver_id=None,
            duplicate=False,
            expired=False,
            released=False,
        )

    def _released_outcome(
        self, attempt: TaskAttempt, *, expired: bool = False
    ) -> SettlementOutcome:
        return SettlementOutcome(
            attempt_id=attempt.id,
            status=attempt.status.value,
            completion_id=None,
            reward_points=0,
            platform_fee_points=0,
            fee_rate_bps=attempt.fee_rate_bps,
            fee_waiver_id=None,
            duplicate=False,
            expired=expired,
            released=True,
        )


async def expire_due_attempts(
    session_factory,
    *,
    clock: Clock | None = None,
    limit: int = 100,
) -> int:
    """Expire attempts whose reservation window has elapsed. Safe to repeat."""
    clock = clock or DatabaseClock()
    async with UnitOfWork(session_factory) as uow:
        current = await clock.now(uow.session)
        attempt_ids = list(
            (
                await uow.session.execute(
                    select(TaskAttempt.id)
                    .where(
                        TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                        TaskAttempt.expires_at <= current,
                    )
                    .order_by(TaskAttempt.expires_at)
                    .limit(limit)
                )
            ).scalars()
        )
    expired = 0
    for attempt_id in attempt_ids:
        async with UnitOfWork(session_factory) as uow:
            outcome = await SettlementService(uow.session, clock=clock).release_attempt(
                attempt_id,
                status=AttemptStatus.EXPIRED,
                failure_code="expired",
            )
            expired += int(outcome.released)
    return expired
