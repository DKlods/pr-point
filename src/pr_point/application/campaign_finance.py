"""Campaign refund and cancellation-finalization helpers.

Both the advertiser service and the settlement service use this module. The
caller must already hold the campaign row lock; these helpers lock the wallet
accounts in ascending id order and never touch an active attempt reservation.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.campaign_anomaly import (
    AUTO_REVIEW_ELIGIBLE_STATUSES,
    detect_auto_escrow_anomaly,
    load_existing_campaign_escrow,
    route_auto_campaign_to_policy_review,
)
from pr_point.application.earn import ACTIVE_ATTEMPT_STATUSES
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    CampaignStatus,
    LedgerOperationType,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec, campaign_refund_key
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    Campaign,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import TaskAttempt

CANCELLATION_PENDING = "cancellation_pending"


async def active_attempt_count(session: AsyncSession, campaign_id: int) -> int:
    """Count reservations that still hold campaign money."""
    return (
        await session.execute(
            select(func.count(TaskAttempt.id))
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                Task.campaign_id == campaign_id,
                TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
        )
    ).scalar_one()


async def _auto_campaign_for(session: AsyncSession, campaign_id: int) -> AutoCampaign | None:
    return (
        await session.execute(select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id))
    ).scalar_one_or_none()


async def refund_unreserved_escrow(
    session: AsyncSession,
    campaign: Campaign,
    *,
    actor_user_id: int | None,
    reason_code: str = "cancellation",
) -> int:
    """Refund the current unreserved campaign-escrow balance exactly once.

    Active reservations have already moved their gross amount into attempt
    escrow, so the campaign-escrow balance is precisely the unreserved part.
    A zero balance creates no refund row and no ledger transaction.

    An anomalous auto campaign is routed to policy review instead of refunded
    and its missing campaign escrow account is never recreated.
    """
    ledger = WalletLedgerService(session)
    auto_campaign = await _auto_campaign_for(session, campaign.id)
    if auto_campaign is not None:
        anomaly = await detect_auto_escrow_anomaly(session, campaign)
        if anomaly is not None:
            if campaign.status in AUTO_REVIEW_ELIGIBLE_STATUSES:
                await route_auto_campaign_to_policy_review(
                    session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
            return 0
        escrow = await load_existing_campaign_escrow(session, campaign.id)
        if escrow is None:
            return 0
    else:
        escrow = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign.id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
    owner_account = await ledger.get_or_create_account(
        owner_type=WalletOwnerType.USER,
        owner_id=campaign.owner_id,
        account_type=WalletAccountType.USER_AVAILABLE,
    )
    locked = await ledger.lock_accounts([escrow.id, owner_account.id])
    amount = locked[escrow.id].balance
    if amount <= 0:
        return 0

    campaign.refund_seq += 1
    operation = CampaignRefundOperation(
        campaign_id=campaign.id,
        seq=campaign.refund_seq,
        amount=amount,
        reason_code=reason_code,
        created_by=actor_user_id,
    )
    session.add(operation)
    await session.flush()

    posting = await ledger.post(
        operation_type=LedgerOperationType.CAMPAIGN_REFUND,
        idempotency_key=campaign_refund_key(campaign.id, operation.id),
        reference_type="campaign",
        reference_id=campaign.id,
        description_code="campaign.refund",
        entries=(
            EntrySpec(account_id=escrow.id, amount=-amount),
            EntrySpec(account_id=owner_account.id, amount=amount),
        ),
        actor_user_id=actor_user_id,
        metadata={
            "campaign_id": campaign.id,
            "refund_seq": campaign.refund_seq,
            "reason_code": reason_code,
        },
        accounts_locked=True,
    )
    operation.ledger_transaction_id = posting.transaction_id
    await session.flush()
    return amount


async def maybe_finalize_cancellation(
    session: AsyncSession,
    campaign: Campaign,
    *,
    now: datetime,
) -> int:
    """Close a cancellation-pending campaign once no reservation remains.

    Returns the amount refunded in this call. Safe to call after every
    settlement/release; it does nothing unless cancellation was requested and
    the campaign is still draining.
    """
    if campaign.status is not CampaignStatus.DRAINING or campaign.cancellation_requested_at is None:
        return 0
    # Autoflush is disabled in sessions, so make released attempts visible to
    # the count query before deciding that the campaign is fully drained.
    await session.flush()
    if await active_attempt_count(session, campaign.id) > 0:
        return 0

    auto_campaign = await _auto_campaign_for(session, campaign.id)
    if auto_campaign is not None:
        anomaly = await detect_auto_escrow_anomaly(session, campaign, flush=False)
        if anomaly is not None:
            if campaign.status in AUTO_REVIEW_ELIGIBLE_STATUSES:
                await route_auto_campaign_to_policy_review(
                    session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
            return 0

    refunded = await refund_unreserved_escrow(
        session,
        campaign,
        actor_user_id=campaign.owner_id,
        reason_code=(
            "expired" if campaign.pause_detail == "expiry_pending" else "cancellation_finalized"
        ),
    )
    expired = campaign.pause_detail == "expiry_pending"
    campaign.status = CampaignStatus.EXPIRED if expired else CampaignStatus.CANCELLED
    campaign.closed_at = now
    campaign.draining_started_at = None
    campaign.pause_reason = None
    campaign.pause_detail = None

    owner = await session.get(User, campaign.owner_id)
    if owner is not None:
        await enqueue_notification(
            session,
            event_type="campaign.expired" if expired else "campaign.cancelled",
            template_key=("notify.campaign.expired" if expired else "notify.campaign.cancelled"),
            idempotency_key=(
                f"campaign_expired:{campaign.id}"
                if expired
                else f"campaign_cancelled:{campaign.id}"
            ),
            locale=owner.locale,
            recipient_user_id=owner.id,
            telegram_chat_id=owner.telegram_id,
            params={"campaign_id": campaign.id, "amount": refunded},
        )
    await session.flush()
    return refunded
