"""Fail-closed handling for auto-campaign escrow invariant discrepancies.

Auto campaigns distinguish three cases that must never be conflated:

* permanent exhaustion (``C >= M``) is a legitimate capacity drain;
* temporary reservation pressure (``C < M`` and ``C + A >= M``) keeps the
  campaign and its ``AutoCampaign`` active and defers work;
* an escrow balance that cannot explain the remaining capacity (missing or
  negative account, or ``R < G`` with ``C < M`` outside reservation pressure)
  is an invariant anomaly routed to human policy review, never
  ``BUDGET_EXHAUSTED`` or an automatic refund.

This module is deliberately narrow and dependency-light so settlement, Start,
the Worker, and campaign lifecycle services can share the same classification
and idempotent transition without import cycles.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    PauseReason,
    SupportStatus,
    TaskStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    Campaign,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt
from pr_point.infrastructure.db.models.trust import AdminAuditLog, SupportTicket
from pr_point.infrastructure.db.models.wallet import WalletAccount

ANOMALY_CODE = "escrow_anomaly_policy_review"
ANOMALY_PAUSE_DETAIL = ANOMALY_CODE
ANOMALY_WORK_FAILURE_CODE = ANOMALY_CODE
ANOMALY_TICKET_CATEGORY = "policy_review"

ACTIVE_ATTEMPT_STATUSES = (
    AttemptStatus.STARTED,
    AttemptStatus.WAITING,
    AttemptStatus.SUBMITTED,
    AttemptStatus.PENDING_RETENTION,
)
AUTO_REVIEW_ELIGIBLE_STATUSES = frozenset(
    {CampaignStatus.ACTIVE, CampaignStatus.DRAINING, CampaignStatus.PAUSED}
)


@dataclass(frozen=True, slots=True)
class EscrowAnomaly:
    code: str
    completed_total: int
    active_reservations: int
    escrow_balance: int | None
    reservation_pressure: bool
    escrow_missing: bool

    @property
    def kind(self) -> str:
        if self.escrow_missing:
            return "missing_escrow"
        if self.escrow_balance is not None and self.escrow_balance < 0:
            return "negative_escrow"
        return "escrow_shortfall"


def is_policy_review_campaign(campaign: Campaign) -> bool:
    return (
        campaign.status is CampaignStatus.PAUSED
        and campaign.pause_reason is PauseReason.POLICY_REVIEW
    )


async def load_existing_campaign_escrow(
    session: AsyncSession, campaign_id: int
) -> WalletAccount | None:
    """Read the campaign escrow account without ever creating a replacement."""
    return (
        await session.execute(
            select(WalletAccount)
            .where(
                WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                WalletAccount.owner_id == campaign_id,
                WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                WalletAccount.currency == "PTS",
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def auto_campaign_usage(session: AsyncSession, campaign_id: int) -> tuple[int, int]:
    """Return campaign-wide ``(C, A)`` without issuing an implicit flush."""
    completed_total = (
        await session.execute(
            select(func.coalesce(func.sum(Task.completed_count), 0)).where(
                Task.campaign_id == campaign_id
            )
        )
    ).scalar_one()
    active_reservations = (
        await session.execute(
            select(func.count(TaskAttempt.id))
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                Task.campaign_id == campaign_id,
                TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
        )
    ).scalar_one()
    return int(completed_total), int(active_reservations)


async def _escrow_invariant_reconciles(
    session: AsyncSession,
    campaign: Campaign,
    *,
    completed_total: int,
    escrow_balance: int,
) -> bool:
    """True when ``R + E + F + C*G = B0`` explains a sub-``G`` balance.

    Explicit cancellation/expiry drains legitimately refund unreserved escrow
    before active reservations resolve, so ``R < G`` with ``C < M`` is not an
    anomaly when the staged refund and live attempt escrow reconcile the budget.
    """
    active_escrow = (
        await session.execute(
            select(func.coalesce(func.sum(WalletAccount.balance), 0))
            .select_from(TaskAttempt)
            .join(WalletAccount, WalletAccount.id == TaskAttempt.escrow_account_id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                Task.campaign_id == campaign.id,
                TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
        )
    ).scalar_one()
    refunds = (
        await session.execute(
            select(func.coalesce(func.sum(CampaignRefundOperation.amount), 0)).where(
                CampaignRefundOperation.campaign_id == campaign.id
            )
        )
    ).scalar_one()
    return (
        escrow_balance
        + int(active_escrow)
        + int(refunds)
        + completed_total * campaign.gross_cost_per_completion
        == campaign.budget_total
    )


async def detect_auto_escrow_anomaly(
    session: AsyncSession,
    campaign: Campaign,
    *,
    completed_total: int | None = None,
    active_reservations: int | None = None,
    flush: bool = True,
) -> EscrowAnomaly | None:
    """Classify an auto-campaign escrow state for the current ``(C, A)``.

    Missing escrow accounts and negative balances are always anomalous.
    ``0 <= R < G`` is anomalous whenever ``C < M`` and the financial invariant
    ``R + E + F + C*G = B0`` does not reconcile, even under reservation
    pressure: pressure explains a low unreserved balance only when the total
    accounting still balances. When ``C >= M`` a sub-``G`` balance is the
    expected integer completion remainder, never an anomaly.
    """
    if flush:
        await session.flush()
    if completed_total is None or active_reservations is None:
        measured_completed, measured_active = await auto_campaign_usage(session, campaign.id)
        if completed_total is None:
            completed_total = measured_completed
        if active_reservations is None:
            active_reservations = measured_active

    escrow = await load_existing_campaign_escrow(session, campaign.id)
    reservation_pressure = (
        completed_total < campaign.max_completions
        and completed_total + active_reservations >= campaign.max_completions
    )
    if escrow is None:
        anomalous = True
        missing = True
    elif escrow.balance < 0:
        anomalous = True
        missing = False
    elif escrow.balance < campaign.gross_cost_per_completion:
        anomalous = (
            completed_total < campaign.max_completions
            and not await _escrow_invariant_reconciles(
                session,
                campaign,
                completed_total=completed_total,
                escrow_balance=int(escrow.balance),
            )
        )
        missing = False
    else:
        anomalous = False
        missing = False
    if not anomalous:
        return None
    return EscrowAnomaly(
        code=ANOMALY_CODE,
        completed_total=completed_total,
        active_reservations=active_reservations,
        escrow_balance=None if escrow is None else int(escrow.balance),
        reservation_pressure=reservation_pressure,
        escrow_missing=missing,
    )


async def route_auto_campaign_to_policy_review(
    session: AsyncSession,
    campaign: Campaign,
    *,
    auto_campaign: AutoCampaign | None,
    anomaly: EscrowAnomaly,
) -> bool:
    """Idempotently pause an anomalous auto campaign for human policy review.

    The caller holds the campaign row lock (and the ``AutoCampaign`` row lock
    where one exists). Active attempts and every escrow balance are preserved:
    no refund or compensating ledger movement is posted here. Repeated calls
    are safe no-ops once the campaign already carries the policy-review pause.
    """
    if is_policy_review_campaign(campaign):
        return False

    previous_status = campaign.status.value
    previous_pause_reason = (
        campaign.pause_reason.value if campaign.pause_reason is not None else None
    )
    auto_was_active = bool(auto_campaign is not None and auto_campaign.is_active)
    epoch_before = int(auto_campaign.queue_epoch) if auto_campaign is not None else 0

    if auto_campaign is not None and auto_campaign.is_active:
        auto_campaign.is_active = False
        auto_campaign.queue_epoch += 1

    paused_tasks = list(
        (
            await session.execute(
                select(Task)
                .where(
                    Task.campaign_id == campaign.id,
                    Task.status.in_([TaskStatus.ACTIVE, TaskStatus.PAUSED]),
                )
                .order_by(Task.id)
                .with_for_update()
            )
        ).scalars()
    )
    for task in paused_tasks:
        task.status = TaskStatus.PAUSED
        task.pause_reason = PauseReason.POLICY_REVIEW
        task.pause_detail = ANOMALY_PAUSE_DETAIL

    campaign.status = CampaignStatus.PAUSED
    campaign.pause_reason = PauseReason.POLICY_REVIEW
    campaign.pause_detail = ANOMALY_PAUSE_DETAIL
    campaign.draining_started_at = None

    epoch_after = int(auto_campaign.queue_epoch) if auto_campaign is not None else 0
    session.add(
        AdminAuditLog(
            actor_user_id=None,
            action_code=ANOMALY_CODE,
            entity_type="campaign",
            entity_id=campaign.id,
            reason=ANOMALY_CODE,
            before_state={
                "status": previous_status,
                "pause_reason": previous_pause_reason,
                "auto_is_active": auto_was_active,
                "queue_epoch": epoch_before,
                "anomaly_kind": anomaly.kind,
                "completed_total": anomaly.completed_total,
                "active_reservations": anomaly.active_reservations,
                "escrow_balance": anomaly.escrow_balance,
            },
            after_state={
                "status": CampaignStatus.PAUSED.value,
                "pause_reason": PauseReason.POLICY_REVIEW.value,
                "pause_detail": ANOMALY_PAUSE_DETAIL,
                "auto_is_active": bool(auto_campaign is not None and auto_campaign.is_active),
                "queue_epoch": epoch_after,
                "tasks_paused": len(paused_tasks),
            },
        )
    )
    session.add(
        SupportTicket(
            user_id=campaign.owner_id,
            category=ANOMALY_TICKET_CATEGORY,
            subject=ANOMALY_CODE,
            status=SupportStatus.OPEN,
            related_type="campaign",
            related_id=campaign.id,
        )
    )

    owner = await session.get(User, campaign.owner_id)
    if owner is not None:
        await enqueue_notification(
            session,
            event_type="campaign.policy_review",
            template_key="notify.campaign.policy_review",
            idempotency_key=f"campaign_policy_review:{campaign.id}",
            locale=owner.locale,
            recipient_user_id=owner.id,
            telegram_chat_id=owner.telegram_id,
            params={"campaign_id": campaign.id},
        )
    await session.flush()
    return True
