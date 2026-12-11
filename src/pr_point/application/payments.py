"""Telegram Stars top-ups, settlement, refunds, and reconciliation.

Money always moves through :class:`WalletLedgerService` as a balanced
double-entry transaction. PostgreSQL is the source of truth; Redis is never
consulted for a balance.

The purchase path is:

``created -> invoice_sent -> pre_checkout_passed -> paid``

Only a validated ``successful_payment`` credits Points. A payment is credited
from ``created``/``invoice_sent``/``pre_checkout_passed`` as well, because
Telegram may deliver the payment update after the invoice expiry or before the
pre-checkout update is committed; that case is durable and audited as an
anomaly instead of silently dropping the user's Stars.

The refund path is a recoverable saga. The Points reservation is committed
before any Telegram call, the external call happens outside every database
transaction, and an ambiguous result stays ``reconciling`` until
``getStarTransactions`` proves what happened. Points are never refunded from
another user's escrow and a user balance is never made negative.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.economy import (
    DEFAULT_POINTS_PER_STAR,
    StarsPolicy,
    load_stars_policy,
)
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
    LedgerOperationType,
    StarOrderStatus,
    UserStatus,
    WaiverStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import (
    EntrySpec,
    stars_payment_key,
    stars_refund_key,
    stars_refund_release_key,
    stars_refund_reserve_key,
)
from pr_point.domain.policies import (
    STAR_ORDER_TTL_MINUTES,
    STAR_PAYMENT_GRACE_HOURS,
    STAR_REFUND_MAX_RECONCILE_ATTEMPTS,
    STAR_REFUND_RECONCILE_MAX_PAGES,
    STAR_REFUND_RECONCILE_PAGE_SIZE,
    STAR_REFUND_RECONCILE_SECONDS,
    STAR_REFUND_RESERVED_GRACE_SECONDS,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.payment import (
    FeeWaiver,
    PaymentEvent,
    StarOrder,
    StarPackage,
    StarRefundOperation,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.payments import PaymentGateway, PaymentGatewayError

logger = logging.getLogger(__name__)

OPEN_REFUND_STATES = frozenset({"reserved", "sent", "unknown"})
SETTLEMENT_STATES = frozenset(
    {
        StarOrderStatus.CREATED,
        StarOrderStatus.INVOICE_SENT,
        StarOrderStatus.PRE_CHECKOUT_PASSED,
    }
)
EXPIRABLE_STATES = frozenset({StarOrderStatus.CREATED, StarOrderStatus.INVOICE_SENT})


class PaymentError(RuntimeError):
    """A safe payment error code for handlers and tests."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TopupPackageView:
    id: int
    code: str
    stars_amount: int
    points_amount: int


@dataclass(frozen=True, slots=True)
class CreatedOrder:
    order_id: int
    user_id: int
    telegram_id: int
    locale: str
    payload: str
    stars_amount: int
    points_amount: int
    expires_at: datetime
    status: str = "created"
    reused: bool = False


@dataclass(frozen=True, slots=True)
class RefundClaim:
    """An atomic claim of a ``reserved`` refund operation."""

    claimed: bool
    order_id: int
    operation_id: uuid.UUID | None = None
    telegram_id: int | None = None
    charge_id: str | None = None
    reserved_points: int = 0
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PreCheckoutDecision:
    ok: bool
    order_id: int | None
    reason: str
    locale: str = "ru"


@dataclass(frozen=True, slots=True)
class PaymentResult:
    order_id: int | None
    status: str
    credited_points: int = 0
    duplicate: bool = False
    anomaly: str | None = None


@dataclass(frozen=True, slots=True)
class RefundReservation:
    action: Literal["reserved", "duplicate", "support_review", "terminal"]
    order_id: int
    state: str
    operation_id: uuid.UUID | None = None
    telegram_id: int | None = None
    charge_id: str | None = None
    reserved_points: int = 0


@dataclass(frozen=True, slots=True)
class RefundResult:
    order_id: int
    state: str
    operation_id: uuid.UUID | None = None
    external_call: bool = False
    reserved_points: int = 0


@dataclass(frozen=True, slots=True)
class RecentOrderView:
    order_id: int
    stars_amount: int
    points_amount: int
    status: str
    created_at: datetime
    paid_at: datetime | None


class PaymentService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        clock: Clock | None = None,
        policy: StarsPolicy | None = None,
    ) -> None:
        self.session = session
        self.ledger = WalletLedgerService(session)
        self.clock = clock or DatabaseClock()
        self._policy = policy

    async def policy(self) -> StarsPolicy:
        if self._policy is None:
            self._policy = await load_stars_policy(self.session)
        return self._policy

    # --------------------------------------------------------------- packages

    async def list_packages(self) -> list[TopupPackageView]:
        rows = (
            await self.session.execute(
                select(StarPackage)
                .where(StarPackage.is_active.is_(True))
                .order_by(StarPackage.sort_order, StarPackage.id)
            )
        ).scalars()
        policy = await self.policy()
        return [
            TopupPackageView(
                id=package.id,
                code=package.code,
                stars_amount=package.stars_amount,
                # The live conversion setting is authoritative for display and
                # for new orders. The stored package Points value is the seeded
                # baseline, kept for audit and legacy rows.
                points_amount=policy.points_for(package.stars_amount),
            )
            for package in rows
        ]

    async def _active_package(self, package_id: int) -> StarPackage:
        package = await self.session.get(StarPackage, package_id)
        if package is None or not package.is_active:
            raise PaymentError("package_not_found")
        return package

    # ------------------------------------------------------------ order create

    @staticmethod
    def _request_payload(user_id: int, package_id: int, request_key: str) -> str:
        """Derive an opaque, stable payload from one rendered purchase action.

        The callback request token is per render and never reused for a new
        action. Hashing it keeps the order payload opaque while the unique
        ``star_orders.payload`` constraint gives durable request idempotency.
        """
        digest = hashlib.sha256(
            f"star_purchase:{user_id}:{package_id}:{request_key}".encode()
        ).hexdigest()
        return f"pts_{digest[:40]}"

    async def create_order(
        self,
        user_id: int,
        package_id: int,
        *,
        request_key: str | None = None,
    ) -> CreatedOrder:
        if request_key is not None and not 1 <= len(request_key) <= 64:
            raise PaymentError("purchase_request_invalid")

        if request_key is None:
            user = await self.session.get(User, user_id)
        else:
            # Serialise one user's purchase requests so two deliveries of the
            # same rendered action cannot create two orders. The lock is held
            # only for this short database transaction, never across a network
            # call, and is scoped per user so different users do not contend.
            user = (
                await self.session.execute(
                    select(User)
                    .where(User.id == user_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
        if user is None:
            raise PaymentError("user_not_found")
        if user.status is not UserStatus.ACTIVE:
            raise PaymentError("user_not_eligible")

        policy = await self.policy()
        package = await self._active_package(package_id)
        points_amount = policy.points_for(package.stars_amount)
        baseline_points = package.stars_amount * DEFAULT_POINTS_PER_STAR
        if package.points_amount not in {baseline_points, points_amount}:
            # A package row that is neither the documented seeded baseline nor
            # the current conversion is an operator error. The global setting is
            # allowed to change; an arbitrary package value is not.
            logger.error(
                "payment.package_misconfigured package_id=%s stars=%s stored=%s baseline=%s",
                package.id,
                package.stars_amount,
                package.points_amount,
                baseline_points,
            )
            raise PaymentError("package_misconfigured")

        payload = (
            self._request_payload(user.id, package.id, request_key)
            if request_key is not None
            else f"pts_{uuid.uuid4().hex}"
        )
        if request_key is not None:
            existing = (
                await self.session.execute(
                    select(StarOrder)
                    .where(StarOrder.payload == payload)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if existing is not None:
                if (
                    existing.user_id != user.id
                    or existing.package_id != package.id
                    or existing.stars_amount != package.stars_amount
                ):
                    raise PaymentError("purchase_request_conflict")
                return CreatedOrder(
                    order_id=existing.id,
                    user_id=existing.user_id,
                    telegram_id=user.telegram_id,
                    locale=user.locale,
                    payload=existing.payload,
                    stars_amount=existing.stars_amount,
                    points_amount=existing.points_amount,
                    expires_at=existing.expires_at,
                    status=existing.status.value,
                    reused=True,
                )

        now = await self.clock.now(self.session)
        order = StarOrder(
            user_id=user.id,
            package_id=package.id,
            payload=payload,
            stars_amount=package.stars_amount,
            points_amount=points_amount,
            status=StarOrderStatus.CREATED,
            expires_at=now + timedelta(minutes=STAR_ORDER_TTL_MINUTES),
        )
        self.session.add(order)
        await self.session.flush()
        return CreatedOrder(
            order_id=order.id,
            user_id=user.id,
            telegram_id=user.telegram_id,
            locale=user.locale,
            payload=order.payload,
            stars_amount=order.stars_amount,
            points_amount=order.points_amount,
            expires_at=order.expires_at,
            status=order.status.value,
            reused=False,
        )

    async def claim_invoice_dispatch(self, order_id: int) -> bool:
        """Atomically claim the one allowed invoice send for an order.

        The status is committed as ``invoice_sent`` before the Telegram call so
        a duplicate callback delivery cannot send a second independent invoice.
        A crash after this commit is visible as an invoice-sent order without a
        message id and is handled by support/expiry, never by a blind resend.
        """
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        if order.status is StarOrderStatus.INVOICE_SENT:
            return False
        if order.status is not StarOrderStatus.CREATED:
            raise PaymentError("order_not_invoiceable")
        now = await self.clock.now(self.session)
        if order.expires_at <= now:
            order.status = StarOrderStatus.FAILED
            await self.session.flush()
            return False
        order.status = StarOrderStatus.INVOICE_SENT
        order.invoice_message_id = None
        await self.session.flush()
        return True

    async def mark_invoice_sent(self, order_id: int, message_id: int) -> bool:
        """Persist an invoice message id without regressing the order.

        Telegram may deliver the invoice and the user may act on it before this
        write commits, so the order can already be ``pre_checkout_passed`` or
        ``paid``. The message id is therefore monotonic metadata: it may fill a
        null slot in any live state, but it never changes the status and never
        overwrites a different stored id.
        """
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")

        if order.invoice_message_id is not None:
            if order.invoice_message_id == message_id:
                return False
            await self._record_anomaly(
                order_id=order.id,
                update_id=0,
                code="invoice_message_id_conflict",
                stored_message_id=order.invoice_message_id,
                received_message_id=message_id,
                prior_status=order.status.value,
            )
            await self.session.flush()
            return False

        if order.status is StarOrderStatus.CREATED:
            order.status = StarOrderStatus.INVOICE_SENT
            order.invoice_message_id = message_id
            await self.session.flush()
            return True
        if order.status in {
            StarOrderStatus.INVOICE_SENT,
            StarOrderStatus.PRE_CHECKOUT_PASSED,
            StarOrderStatus.PAID,
        }:
            order.invoice_message_id = message_id
            await self.session.flush()
            return True

        # A closed or refunding order must not be silently reopened by a late
        # send response. Keep the status and leave an inspectable record.
        await self._record_anomaly(
            order_id=order.id,
            update_id=0,
            code="invoice_message_after_order_closed",
            received_message_id=message_id,
            prior_status=order.status.value,
        )
        await self.session.flush()
        return False

    async def mark_invoice_delivery_unknown(self, order_id: int, reason_code: str) -> None:
        """Keep a possibly delivered invoice payable after an ambiguous send.

        A transport failure is not evidence that Telegram rejected the invoice.
        The claimed ``invoice_sent`` state is preserved with a null message id,
        so a legitimate pre-checkout or payment can still complete. The order
        expires through the normal lifecycle instead of being failed early.
        """
        order = await self._lock_order_by_id(order_id)
        if order is None:
            return
        await self._record_anomaly(
            order_id=order.id,
            update_id=0,
            code="invoice_delivery_unknown",
            reason_code=reason_code[:80],
            prior_status=order.status.value,
            message_id_present=order.invoice_message_id is not None,
        )
        await self.session.flush()

    async def mark_invoice_failed(self, order_id: int, reason_code: str) -> None:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            return
        if order.status is StarOrderStatus.INVOICE_SENT and order.invoice_message_id is not None:
            # The invoice reached Telegram; a later failure must not erase it.
            return
        if order.status not in {StarOrderStatus.CREATED, StarOrderStatus.INVOICE_SENT}:
            return
        order.status = StarOrderStatus.FAILED
        await self._record_anomaly(
            order_id=order.id,
            update_id=0,
            code="invoice_send_failed",
            detail=reason_code[:80],
        )
        await self.session.flush()

    # ------------------------------------------------------------ pre-checkout

    async def prepare_pre_checkout(
        self,
        *,
        payload: str,
        currency: str,
        total_amount: int,
        telegram_user_id: int,
        update_id: int,
    ) -> PreCheckoutDecision:
        order = (
            await self.session.execute(
                select(StarOrder)
                .where(StarOrder.payload == payload)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if order is None:
            await self._record_anomaly(
                order_id=None,
                update_id=update_id,
                code="pre_checkout_order_not_found",
            )
            await self.session.flush()
            return PreCheckoutDecision(ok=False, order_id=None, reason="order_not_found")

        user = await self.session.get(User, order.user_id)
        locale = user.locale if user is not None else "ru"
        if user is None or user.telegram_id != telegram_user_id:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="pre_checkout_owner_mismatch",
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PreCheckoutDecision(
                ok=False, order_id=order.id, reason="owner_mismatch", locale=locale
            )

        if order.status is StarOrderStatus.PRE_CHECKOUT_PASSED:
            if currency != "XTR" or total_amount != order.stars_amount:
                await self._record_anomaly(
                    order_id=order.id,
                    update_id=update_id,
                    code="pre_checkout_data_mismatch",
                    expected_stars=order.stars_amount,
                    received_stars=total_amount,
                )
                await self.session.flush()
                return PreCheckoutDecision(
                    ok=False, order_id=order.id, reason="data_mismatch", locale=locale
                )
            return PreCheckoutDecision(
                ok=True, order_id=order.id, reason="duplicate", locale=locale
            )
        if order.status is StarOrderStatus.PAID:
            return PreCheckoutDecision(
                ok=False, order_id=order.id, reason="already_paid", locale=locale
            )
        if order.status not in {StarOrderStatus.CREATED, StarOrderStatus.INVOICE_SENT}:
            return PreCheckoutDecision(
                ok=False, order_id=order.id, reason="order_closed", locale=locale
            )

        now = await self.clock.now(self.session)
        if order.expires_at <= now:
            order.status = StarOrderStatus.FAILED
            await self._record_payment_event(
                order_id=order.id,
                update_id=update_id,
                event_type="pre_checkout",
                safe_payload={"result": "expired"},
            )
            await self.session.flush()
            return PreCheckoutDecision(ok=False, order_id=order.id, reason="expired", locale=locale)

        if currency != "XTR" or total_amount != order.stars_amount or payload != order.payload:
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="pre_checkout_data_mismatch",
                expected_stars=order.stars_amount,
                received_stars=total_amount,
            )
            await self.session.flush()
            return PreCheckoutDecision(
                ok=False, order_id=order.id, reason="data_mismatch", locale=locale
            )

        if user.status is not UserStatus.ACTIVE:
            order.status = StarOrderStatus.FAILED
            await self._record_payment_event(
                order_id=order.id,
                update_id=update_id,
                event_type="pre_checkout",
                safe_payload={"result": "user_ineligible"},
            )
            await self.session.flush()
            return PreCheckoutDecision(
                ok=False, order_id=order.id, reason="user_ineligible", locale=locale
            )

        order.status = StarOrderStatus.PRE_CHECKOUT_PASSED
        order.pre_checkout_at = now
        await self._record_payment_event(
            order_id=order.id,
            update_id=update_id,
            event_type="pre_checkout",
            safe_payload={"result": "ok"},
        )
        await self.session.flush()
        return PreCheckoutDecision(ok=True, order_id=order.id, reason="ok", locale=locale)

    # --------------------------------------------------------------- settlement

    async def settle_payment(
        self,
        *,
        payload: str,
        currency: str,
        total_amount: int,
        telegram_charge_id: str,
        provider_charge_id: str | None,
        telegram_user_id: int,
        update_id: int,
    ) -> PaymentResult:
        if not telegram_charge_id:
            await self._record_anomaly(
                order_id=None,
                update_id=update_id,
                code="successful_payment_missing_charge",
            )
            await self.session.flush()
            return PaymentResult(order_id=None, status="anomaly", anomaly="missing_charge_id")

        order = (
            await self.session.execute(
                select(StarOrder)
                .where(StarOrder.payload == payload)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if order is None:
            await self._record_anomaly(
                order_id=None,
                update_id=update_id,
                code="successful_payment_order_not_found",
            )
            await self.session.flush()
            return PaymentResult(order_id=None, status="anomaly", anomaly="order_not_found")

        user = await self.session.get(User, order.user_id)
        if user is None or user.telegram_id != telegram_user_id:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_owner_mismatch",
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="owner_mismatch"
            )

        collision = (
            await self.session.execute(
                select(StarOrder.id).where(
                    StarOrder.telegram_payment_charge_id == telegram_charge_id,
                    StarOrder.id != order.id,
                )
            )
        ).scalar_one_or_none()
        if collision is not None:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_charge_collision",
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="charge_collision"
            )

        existing_event = (
            await self.session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.event_type == "successful_payment",
                    PaymentEvent.charge_id == telegram_charge_id,
                )
            )
        ).scalar_one_or_none()
        if existing_event is not None:
            if existing_event.order_id == order.id:
                await self.session.flush()
                return PaymentResult(
                    order_id=order.id,
                    status=order.status.value,
                    credited_points=0,
                    duplicate=True,
                )
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_charge_collision",
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="charge_collision"
            )

        if order.status is StarOrderStatus.PAID:
            if order.telegram_payment_charge_id == telegram_charge_id:
                return PaymentResult(
                    order_id=order.id,
                    status=order.status.value,
                    credited_points=0,
                    duplicate=True,
                )
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="paid_order_received_second_charge",
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="second_charge"
            )

        if order.status in {
            StarOrderStatus.REFUND_PENDING,
            StarOrderStatus.RECONCILING,
            StarOrderStatus.REFUNDED,
        }:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="payment_after_refund_started",
            )
            await self.session.flush()
            return PaymentResult(
                order_id=order.id,
                status=order.status.value,
                credited_points=0,
                duplicate=True,
                anomaly="refund_already_started",
            )

        if order.status in {StarOrderStatus.FAILED, StarOrderStatus.SUPPORT_REVIEW}:
            # The worker may have failed an abandoned order shortly before a
            # genuinely paid update arrived. Do not credit automatically and do
            # not silently discard the payment: route it to an inspectable case.
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_on_closed_order",
                prior_status=order.status.value,
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(order_id=order.id, status="support_review", anomaly="closed_order")

        if order.status not in SETTLEMENT_STATES:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_unexpected_state",
                prior_status=order.status.value,
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="unexpected_state"
            )

        # The persisted order snapshot is authoritative. A later change to the
        # conversion setting must never alter Points for an already-issued
        # order (ADR-101). Only Telegram's currency and Stars amount are
        # compared against the immutable snapshot here.
        if currency != "XTR" or total_amount != order.stars_amount:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="successful_payment_data_mismatch",
                expected_stars=order.stars_amount,
                received_stars=total_amount,
                stored_points=order.points_amount,
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="data_mismatch"
            )

        now = await self.clock.now(self.session)
        late = order.expires_at <= now
        missing_pre_checkout = order.status is not StarOrderStatus.PRE_CHECKOUT_PASSED

        inserted_event_id = (
            await self.session.execute(
                pg_insert(PaymentEvent)
                .values(
                    order_id=order.id,
                    update_id=update_id,
                    event_type="successful_payment",
                    charge_id=telegram_charge_id,
                    safe_payload={
                        "currency": currency,
                        "total_amount": total_amount,
                        "late_after_expiry": late,
                        "pre_checkout_missing": missing_pre_checkout,
                    },
                )
                .on_conflict_do_nothing()
                .returning(PaymentEvent.id)
            )
        ).scalar_one_or_none()
        if inserted_event_id is None:
            # The unique successful-payment charge index rejected this insert.
            # Re-read the winning event: the same order means Telegram delivered
            # the update twice; a different order is a cross-order charge
            # collision that must never credit the losing order.
            conflicting_event = (
                await self.session.execute(
                    select(PaymentEvent).where(
                        PaymentEvent.event_type == "successful_payment",
                        PaymentEvent.charge_id == telegram_charge_id,
                    )
                )
            ).scalar_one_or_none()
            if conflicting_event is not None and conflicting_event.order_id == order.id:
                await self.session.flush()
                return PaymentResult(
                    order_id=order.id,
                    status=order.status.value,
                    credited_points=0,
                    duplicate=True,
                )
            if conflicting_event is None:
                code = "successful_payment_event_missing_after_conflict"
            else:
                code = "successful_payment_charge_collision"
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code=code,
                conflicting_order_id=(
                    conflicting_event.order_id if conflicting_event is not None else None
                ),
            )
            order.status = StarOrderStatus.SUPPORT_REVIEW
            await self.session.flush()
            return PaymentResult(
                order_id=order.id, status="support_review", anomaly="charge_collision"
            )

        user_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        clearing = await self.ledger.get_system_account(WalletAccountType.PAYMENT_CLEARING)
        await self.ledger.lock_accounts([user_account.id, clearing.id])

        points = order.points_amount
        posting = await self.ledger.post(
            operation_type=LedgerOperationType.STARS_TOPUP,
            idempotency_key=stars_payment_key(telegram_charge_id),
            reference_type="star_order",
            reference_id=order.id,
            description_code="stars.topup",
            entries=(
                EntrySpec(account_id=clearing.id, amount=-points),
                EntrySpec(account_id=user_account.id, amount=points),
            ),
            actor_user_id=user.id,
            metadata={
                "stars_amount": order.stars_amount,
                "points_amount": points,
            },
            accounts_locked=True,
        )
        # The idempotency key is the final double-credit guard. If it belongs to
        # a different order the ledger service raises and this transaction rolls
        # back; the anomaly below is written by the retry path.
        if not posting.created:
            logger.warning("payment.ledger_key_reused order_id=%s charge_id_present=true", order.id)

        order.status = StarOrderStatus.PAID
        order.telegram_payment_charge_id = telegram_charge_id
        order.provider_payment_charge_id = provider_charge_id
        order.paid_at = now

        # The waiver window is a live marketing policy; the credited Points are
        # still exactly the immutable order snapshot above.
        policy = await self.policy()
        if policy.grants_waiver(order.stars_amount):
            await self.session.execute(
                pg_insert(FeeWaiver)
                .values(
                    user_id=user.id,
                    source_order_id=order.id,
                    starts_at=now,
                    ends_at=now + timedelta(hours=policy.waiver_hours),
                    status=WaiverStatus.ACTIVE,
                )
                .on_conflict_do_nothing(index_elements=["source_order_id"])
            )

        if late or missing_pre_checkout:
            await self._record_anomaly(
                order_id=order.id,
                update_id=update_id,
                code="late_or_out_of_order_payment_credited",
                late_after_expiry=late,
                pre_checkout_missing=missing_pre_checkout,
            )

        await enqueue_notification(
            self.session,
            event_type="stars.paid",
            template_key="notify.stars.paid",
            idempotency_key=f"stars_paid:{order.id}",
            locale=user.locale,
            recipient_user_id=user.id,
            telegram_chat_id=user.telegram_id,
            params={
                "stars": order.stars_amount,
                "points": order.points_amount,
                "order_id": order.id,
            },
        )
        await self.session.flush()
        return PaymentResult(
            order_id=order.id,
            status=StarOrderStatus.PAID.value,
            credited_points=points,
            duplicate=False,
        )

    # ------------------------------------------------------------------ refunds

    async def reserve_refund(
        self, *, order_id: int, offered_by: int, reason_code: str
    ) -> RefundReservation:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")

        if order.status is StarOrderStatus.REFUNDED:
            return RefundReservation(action="terminal", order_id=order.id, state=order.status.value)

        if order.status in {StarOrderStatus.REFUND_PENDING, StarOrderStatus.RECONCILING}:
            operation = await self._open_refund_operation(order.id)
            return RefundReservation(
                action="duplicate",
                order_id=order.id,
                state=order.status.value,
                operation_id=operation.id if operation is not None else None,
                reserved_points=order.refund_reserved_points or 0,
            )

        if order.status is StarOrderStatus.SUPPORT_REVIEW:
            return RefundReservation(
                action="support_review", order_id=order.id, state=order.status.value
            )

        if order.status is not StarOrderStatus.PAID:
            return RefundReservation(action="terminal", order_id=order.id, state=order.status.value)

        if not order.telegram_payment_charge_id:
            await self._escalate_refund_support(
                order, code="refund_missing_charge_id", reason_code=reason_code
            )
            await self.session.flush()
            return RefundReservation(
                action="support_review",
                order_id=order.id,
                state=StarOrderStatus.SUPPORT_REVIEW.value,
            )

        user = await self.session.get(User, order.user_id)
        if user is None:
            await self._escalate_refund_support(
                order, code="refund_owner_missing", reason_code=reason_code
            )
            await self.session.flush()
            return RefundReservation(
                action="support_review",
                order_id=order.id,
                state=StarOrderStatus.SUPPORT_REVIEW.value,
            )

        amount = order.points_amount
        user_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        escrow = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.STAR_ORDER,
            owner_id=order.id,
            account_type=WalletAccountType.REFUND_ESCROW,
        )
        locked = await self.ledger.lock_accounts([user_account.id, escrow.id])
        if locked[user_account.id].balance < amount:
            # Points were spent or are already reserved elsewhere. Never force a
            # negative balance and never compensate from unrelated escrow.
            await self._escalate_refund_support(
                order,
                code="refund_insufficient_available_points",
                reason_code=reason_code,
                available=locked[user_account.id].balance,
                required=amount,
            )
            await self.session.flush()
            return RefundReservation(
                action="support_review",
                order_id=order.id,
                state=StarOrderStatus.SUPPORT_REVIEW.value,
            )

        operation_id = uuid.uuid4()
        await self.ledger.post(
            operation_type=LedgerOperationType.REFUND_RESERVE,
            idempotency_key=stars_refund_reserve_key(order.id, operation_id),
            reference_type="star_order",
            reference_id=order.id,
            description_code="stars.refund.reserve",
            entries=(
                EntrySpec(account_id=user_account.id, amount=-amount),
                EntrySpec(account_id=escrow.id, amount=amount),
            ),
            actor_user_id=offered_by,
            metadata={"refund_operation_id": str(operation_id)},
            accounts_locked=True,
        )
        operation = StarRefundOperation(
            id=operation_id,
            order_id=order.id,
            offered_by=offered_by,
            reason_code=reason_code[:80],
            state="reserved",
            reserved_points=amount,
            telegram_charge_id=order.telegram_payment_charge_id,
        )
        self.session.add(operation)
        order.status = StarOrderStatus.REFUND_PENDING
        order.refund_reserved_points = amount
        order.refund_escrow_account_id = escrow.id
        order.refund_reason_code = reason_code[:80]
        order.refund_transaction_id = None
        order.reconciling_since = None
        order.last_refund_error_code = None
        await self.session.flush()
        return RefundReservation(
            action="reserved",
            order_id=order.id,
            state=order.status.value,
            operation_id=operation_id,
            telegram_id=user.telegram_id,
            charge_id=order.telegram_payment_charge_id,
            reserved_points=amount,
        )

    async def claim_reserved_refund(
        self,
        *,
        order_id: int,
        operation_id: uuid.UUID | None = None,
    ) -> RefundClaim:
        """Atomically promote one abandoned ``reserved`` operation to ``sent``.

        The caller must commit this claim before calling Telegram. ``reserved``
        proves no external request was initiated; ``sent`` means a request may
        have happened and must be reconciled, never repeated blindly.
        """
        order = await self._lock_order_by_id(order_id)
        if order is None or order.status is not StarOrderStatus.REFUND_PENDING:
            return RefundClaim(claimed=False, order_id=order_id)
        operation = (
            await self._lock_refund_operation(order.id, operation_id)
            if operation_id is not None
            else await self._open_refund_operation(order.id)
        )
        if operation is None:
            return RefundClaim(claimed=False, order_id=order.id)
        return await self._claim_refund_locked(order, operation)

    async def escalate_invalid_reservation(self, *, order_id: int, reason: str) -> bool:
        """Move a broken reservation to manual review in a durable transaction."""
        order = await self._lock_order_by_id(order_id)
        if order is None or order.status is not StarOrderStatus.REFUND_PENDING:
            return False
        await self._escalate_refund_support(
            order,
            code=f"refund_reservation_invalid:{reason}",
            reason_code="refund_reservation_invalid",
        )
        await self.session.flush()
        return True

    async def _claim_refund_locked(
        self, order: StarOrder, operation: StarRefundOperation
    ) -> RefundClaim:
        if operation.state != "reserved":
            return RefundClaim(claimed=False, order_id=order.id)

        user = await self.session.get(User, order.user_id)
        reason = None
        if order.refund_reserved_points != operation.reserved_points:
            reason = "reserved_points_mismatch"
        elif operation.reserved_points != order.points_amount:
            reason = "partial_reservation"
        elif operation.reserved_points <= 0:
            reason = "empty_reservation"
        elif not order.telegram_payment_charge_id or (
            operation.telegram_charge_id != order.telegram_payment_charge_id
        ):
            reason = "charge_snapshot_mismatch"
        elif order.refund_escrow_account_id is None:
            reason = "refund_escrow_missing"
        elif user is None:
            reason = "refund_owner_missing"

        escrow = None
        if reason is None:
            escrow = await self.session.get(WalletAccount, order.refund_escrow_account_id)
            if escrow is None:
                reason = "refund_escrow_missing"
            elif (
                escrow.owner_type is not WalletOwnerType.STAR_ORDER
                or escrow.owner_id != order.id
                or escrow.account_type is not WalletAccountType.REFUND_ESCROW
            ):
                reason = "refund_escrow_mismatch"
            else:
                locked = await self.ledger.lock_accounts([escrow.id])
                if locked[escrow.id].balance < operation.reserved_points:
                    reason = "refund_escrow_underfunded"

        if reason is not None:
            # The reservation is not intact. Never call Telegram and never use
            # another account's escrow. Return the reason so the caller can
            # persist an escalation in its own transaction.
            return RefundClaim(
                claimed=False,
                order_id=order.id,
                operation_id=operation.id,
                reserved_points=operation.reserved_points,
                reason=reason,
            )

        now = await self.clock.now(self.session)
        operation.state = "sent"
        operation.attempt_count += 1
        operation.last_attempt_at = now
        await self.session.flush()
        return RefundClaim(
            claimed=True,
            order_id=order.id,
            operation_id=operation.id,
            telegram_id=user.telegram_id,
            charge_id=order.telegram_payment_charge_id,
            reserved_points=operation.reserved_points,
        )

    async def mark_refund_sent(self, *, order_id: int, operation_id: uuid.UUID) -> RefundResult:
        """Record that the external call is about to be attempted.

        A crash after this commit is reconciled from Telegram history, never
        retried blindly.
        """
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        operation = await self._lock_refund_operation(order_id, operation_id)
        if order.status is not StarOrderStatus.REFUND_PENDING:
            raise PaymentError("refund_not_pending")
        if operation is None or operation.state != "reserved":
            raise PaymentError("refund_operation_not_open")
        claim = await self._claim_refund_locked(order, operation)
        if not claim.claimed:
            raise PaymentError("refund_reservation_invalid")
        return RefundResult(
            order_id=order.id,
            state=order.status.value,
            operation_id=operation.id,
            reserved_points=operation.reserved_points,
        )

    async def complete_refund(
        self,
        *,
        order_id: int,
        operation_id: uuid.UUID,
        response_code: str = "ok",
    ) -> RefundResult:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        operation = await self._lock_refund_operation(order_id, operation_id)
        if order.status is StarOrderStatus.REFUNDED:
            return RefundResult(
                order_id=order.id,
                state=order.status.value,
                operation_id=operation_id,
                reserved_points=order.points_amount,
            )
        if order.status not in {StarOrderStatus.REFUND_PENDING, StarOrderStatus.RECONCILING}:
            raise PaymentError("refund_not_pending")
        if operation is None or operation.state not in OPEN_REFUND_STATES:
            raise PaymentError("refund_operation_not_open")
        if order.refund_escrow_account_id is None:
            raise PaymentError("refund_escrow_missing")
        return await self._complete_refund_locked(
            order=order,
            operation=operation,
            response_code=response_code,
        )

    async def reject_refund(
        self,
        *,
        order_id: int,
        operation_id: uuid.UUID,
        response_code: str,
    ) -> RefundResult:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        operation = await self._lock_refund_operation(order_id, operation_id)
        if order.status is StarOrderStatus.PAID:
            return RefundResult(
                order_id=order.id, state=order.status.value, operation_id=operation_id
            )
        if order.status not in {StarOrderStatus.REFUND_PENDING, StarOrderStatus.RECONCILING}:
            raise PaymentError("refund_not_pending")
        if operation is None or operation.state not in OPEN_REFUND_STATES:
            raise PaymentError("refund_operation_not_open")
        if order.refund_escrow_account_id is None:
            raise PaymentError("refund_escrow_missing")

        await self._release_refund_locked(
            order=order,
            operation=operation,
            response_code=response_code,
        )
        return RefundResult(
            order_id=order.id,
            state=order.status.value,
            operation_id=operation_id,
            reserved_points=0,
        )

    async def mark_refund_unknown(
        self,
        *,
        order_id: int,
        operation_id: uuid.UUID,
        response_code: str,
    ) -> RefundResult:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        operation = await self._lock_refund_operation(order_id, operation_id)
        if order.status is StarOrderStatus.RECONCILING:
            return RefundResult(
                order_id=order.id, state=order.status.value, operation_id=operation_id
            )
        if order.status is not StarOrderStatus.REFUND_PENDING:
            raise PaymentError("refund_not_pending")
        if operation is None or operation.state not in OPEN_REFUND_STATES:
            raise PaymentError("refund_operation_not_open")

        now = await self.clock.now(self.session)
        operation.state = "unknown"
        operation.telegram_response_code = response_code[:160]
        operation.attempt_count += 1
        operation.last_attempt_at = now
        order.status = StarOrderStatus.RECONCILING
        order.reconciling_since = now
        order.last_refund_error_code = response_code[:160]
        await self._record_anomaly(
            order_id=order.id,
            update_id=0,
            code="refund_result_unknown",
            response=response_code[:80],
        )
        await self.session.flush()
        return RefundResult(
            order_id=order.id,
            state=order.status.value,
            operation_id=operation_id,
            reserved_points=operation.reserved_points,
        )

    async def mark_refund_unresolved(self, *, order_id: int) -> int:
        order = await self._lock_order_by_id(order_id)
        if order is None or order.status not in {
            StarOrderStatus.REFUND_PENDING,
            StarOrderStatus.RECONCILING,
        }:
            return 0
        operation = await self._open_refund_operation(order.id)
        if operation is None:
            return 0
        now = await self.clock.now(self.session)
        if operation.state == "sent":
            operation.state = "unknown"
        operation.attempt_count += 1
        operation.last_attempt_at = now
        if order.status is StarOrderStatus.REFUND_PENDING:
            order.status = StarOrderStatus.RECONCILING
            order.reconciling_since = now
        order.last_refund_error_code = "reconciliation_pending"
        await self.session.flush()
        return operation.attempt_count

    async def _release_refund_locked(
        self,
        *,
        order: StarOrder,
        operation: StarRefundOperation,
        response_code: str,
    ) -> None:
        amount = operation.reserved_points
        user = await self.session.get(User, order.user_id)
        if user is None:
            raise PaymentError("refund_owner_missing")
        user_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        escrow = await self.session.get(WalletAccount, order.refund_escrow_account_id)
        if escrow is None:
            raise PaymentError("refund_escrow_missing")
        await self.ledger.lock_accounts([user_account.id, escrow.id])
        await self.ledger.post(
            operation_type=LedgerOperationType.REFUND_RELEASE,
            idempotency_key=stars_refund_release_key(order.id, operation.id),
            reference_type="star_order",
            reference_id=order.id,
            description_code="stars.refund.release",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-amount),
                EntrySpec(account_id=user_account.id, amount=amount),
            ),
            actor_user_id=user.id,
            metadata={"refund_operation_id": str(operation.id)},
            accounts_locked=True,
        )
        operation.state = "rejected"
        operation.telegram_response_code = response_code[:160]
        operation.attempt_count += 1
        operation.last_attempt_at = await self.clock.now(self.session)
        order.status = StarOrderStatus.PAID
        order.refund_reserved_points = None
        order.reconciling_since = None
        order.last_refund_error_code = response_code[:160]
        await self._record_payment_event(
            order_id=order.id,
            update_id=0,
            event_type="refund",
            charge_id=order.telegram_payment_charge_id,
            safe_payload={"result": "rejected"},
        )
        await self.session.flush()

    async def reconcile_confirmed_refund(
        self, *, order_id: int, response_code: str = "reconciled"
    ) -> RefundResult:
        order = await self._lock_order_by_id(order_id)
        if order is None:
            raise PaymentError("order_not_found")
        if order.status is StarOrderStatus.REFUNDED:
            return RefundResult(order_id=order.id, state=order.status.value)
        if order.status not in {
            StarOrderStatus.REFUND_PENDING,
            StarOrderStatus.RECONCILING,
        }:
            raise PaymentError("refund_not_reconciling")
        operation = await self._open_refund_operation(order.id)
        if operation is None:
            raise PaymentError("refund_operation_not_open")
        return await self._complete_refund_locked(
            order=order,
            operation=operation,
            response_code=response_code,
        )

    async def _complete_refund_locked(
        self,
        *,
        order: StarOrder,
        operation: StarRefundOperation,
        response_code: str,
    ) -> RefundResult:
        amount = operation.reserved_points
        escrow = await self.session.get(WalletAccount, order.refund_escrow_account_id)
        clearing = await self.ledger.get_system_account(WalletAccountType.PAYMENT_CLEARING)
        if escrow is None:
            raise PaymentError("refund_escrow_missing")
        await self.ledger.lock_accounts([escrow.id, clearing.id])
        posting = await self.ledger.post(
            operation_type=LedgerOperationType.STARS_REFUND,
            idempotency_key=stars_refund_key(order.id, operation.id),
            reference_type="star_order",
            reference_id=order.id,
            description_code="stars.refund",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-amount),
                EntrySpec(account_id=clearing.id, amount=amount),
            ),
            actor_user_id=operation.offered_by,
            metadata={
                "refund_operation_id": str(operation.id),
                "stars_amount": order.stars_amount,
                "points_amount": amount,
            },
            accounts_locked=True,
        )
        now = await self.clock.now(self.session)
        operation.state = "settled"
        operation.telegram_response_code = response_code[:160]
        operation.attempt_count += 1
        operation.last_attempt_at = now
        order.status = StarOrderStatus.REFUNDED
        order.refunded_at = now
        order.refund_transaction_id = posting.transaction_id
        order.refund_reserved_points = None
        order.reconciling_since = None
        order.last_refund_error_code = None
        await self._revoke_future_waiver(order, now=now)
        await self._record_payment_event(
            order_id=order.id,
            update_id=0,
            event_type="refund",
            charge_id=order.telegram_payment_charge_id,
            safe_payload={"result": "completed"},
        )
        user = await self.session.get(User, order.user_id)
        if user is not None:
            await enqueue_notification(
                self.session,
                event_type="stars.refunded",
                template_key="notify.stars.refunded",
                idempotency_key=f"stars_refunded:{order.id}",
                locale=user.locale,
                recipient_user_id=user.id,
                telegram_chat_id=user.telegram_id,
                params={
                    "stars": order.stars_amount,
                    "points": amount,
                    "order_id": order.id,
                },
            )
        await self.session.flush()
        return RefundResult(
            order_id=order.id,
            state=order.status.value,
            operation_id=operation.id,
            reserved_points=0,
        )

    async def _escalate_refund_support(
        self,
        order: StarOrder,
        *,
        code: str,
        reason_code: str,
        **detail: object,
    ) -> None:
        order.status = StarOrderStatus.SUPPORT_REVIEW
        order.refund_reserved_points = None
        order.reconciling_since = None
        order.refund_reason_code = reason_code[:80]
        order.last_refund_error_code = code[:160]
        await self._record_anomaly(
            order_id=order.id,
            update_id=0,
            code=code,
            **detail,
        )

    async def _revoke_future_waiver(self, order: StarOrder, *, now: datetime) -> None:
        waiver = (
            await self.session.execute(
                select(FeeWaiver)
                .where(
                    FeeWaiver.source_order_id == order.id,
                    FeeWaiver.status == WaiverStatus.ACTIVE,
                    FeeWaiver.ends_at > now,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if waiver is None:
            return
        waiver.status = WaiverStatus.REVOKED
        waiver.revoked_at = now
        waiver.revoke_reason_code = "stars_refund"

    # ---------------------------------------------------------------- support

    async def list_recent_orders(self, user_id: int, *, limit: int = 3) -> list[RecentOrderView]:
        rows = (
            await self.session.execute(
                select(StarOrder)
                .where(StarOrder.user_id == user_id)
                .order_by(StarOrder.created_at.desc(), StarOrder.id.desc())
                .limit(max(1, min(limit, 10)))
            )
        ).scalars()
        return [
            RecentOrderView(
                order_id=order.id,
                stars_amount=order.stars_amount,
                points_amount=order.points_amount,
                status=order.status.value,
                created_at=order.created_at,
                paid_at=order.paid_at,
            )
            for order in rows
        ]

    # --------------------------------------------------------------- internals

    async def _lock_order_by_id(self, order_id: int) -> StarOrder | None:
        return (
            await self.session.execute(
                select(StarOrder)
                .where(StarOrder.id == order_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def _lock_refund_operation(
        self, order_id: int, operation_id: uuid.UUID
    ) -> StarRefundOperation | None:
        return (
            await self.session.execute(
                select(StarRefundOperation)
                .where(
                    StarRefundOperation.id == operation_id,
                    StarRefundOperation.order_id == order_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def _open_refund_operation(self, order_id: int) -> StarRefundOperation | None:
        return (
            await self.session.execute(
                select(StarRefundOperation)
                .where(
                    StarRefundOperation.order_id == order_id,
                    StarRefundOperation.state.in_(OPEN_REFUND_STATES),
                )
                .order_by(StarRefundOperation.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _record_payment_event(
        self,
        *,
        order_id: int | None,
        update_id: int,
        event_type: str,
        charge_id: str | None = None,
        safe_payload: dict[str, object] | None = None,
    ) -> None:
        await self.session.execute(
            pg_insert(PaymentEvent).values(
                order_id=order_id,
                update_id=update_id,
                event_type=event_type,
                charge_id=charge_id,
                safe_payload=safe_payload or {},
            )
        )

    async def _record_anomaly(
        self,
        *,
        order_id: int | None,
        update_id: int,
        code: str,
        **detail: object,
    ) -> None:
        payload: dict[str, object] = {"code": code}
        payload.update({key: value for key, value in detail.items() if value is not None})
        await self._record_payment_event(
            order_id=order_id,
            update_id=update_id,
            event_type="anomaly",
            safe_payload=payload,
        )
        logger.warning(
            "payment.anomaly code=%s order_id=%s update_id=%s",
            code,
            order_id,
            update_id,
        )


async def _execute_claimed_refund(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: PaymentGateway,
    *,
    claim: RefundClaim,
    clock: Clock,
) -> RefundResult:
    """Call Telegram for a durably ``sent`` claim and apply its classified result."""
    if claim.operation_id is None or claim.telegram_id is None or not claim.charge_id:
        raise PaymentError("refund_claim_incomplete")

    try:
        await gateway.refund_star_payment(
            user_id=claim.telegram_id,
            charge_id=claim.charge_id,
        )
    except PaymentGatewayError as exc:
        if exc.definitive:
            async with UnitOfWork(session_factory) as uow:
                return await PaymentService(uow.session, clock=clock).reject_refund(
                    order_id=claim.order_id,
                    operation_id=claim.operation_id,
                    response_code=f"definitive:{exc.method}",
                )
        # Temporary transport errors and ambiguous replies are not retried
        # blindly; the reservation stays and the worker reconciles.
        async with UnitOfWork(session_factory) as uow:
            return await PaymentService(uow.session, clock=clock).mark_refund_unknown(
                order_id=claim.order_id,
                operation_id=claim.operation_id,
                response_code=f"{exc.failure.value}:{exc.method}",
            )
    except Exception:
        logger.exception("payment.refund_unexpected_error order_id=%s", claim.order_id)
        async with UnitOfWork(session_factory) as uow:
            return await PaymentService(uow.session, clock=clock).mark_refund_unknown(
                order_id=claim.order_id,
                operation_id=claim.operation_id,
                response_code="unexpected",
            )

    try:
        async with UnitOfWork(session_factory) as uow:
            return await PaymentService(uow.session, clock=clock).reconcile_confirmed_refund(
                order_id=claim.order_id,
                response_code="telegram_ok",
            )
    except Exception:
        # The external refund succeeded but our finalization did not commit.
        # Keep the reservation and let reconciliation prove the outcome again.
        logger.exception("payment.refund_finalize_failed order_id=%s", claim.order_id)
        async with UnitOfWork(session_factory) as uow:
            return await PaymentService(uow.session, clock=clock).mark_refund_unknown(
                order_id=claim.order_id,
                operation_id=claim.operation_id,
                response_code="finalize_after_external_ok",
            )


async def request_full_refund(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: PaymentGateway,
    *,
    order_id: int,
    offered_by: int,
    reason_code: str,
    clock: Clock | None = None,
) -> RefundResult:
    """Run the recoverable refund saga, keeping the Telegram call outside any DB transaction."""
    clock = clock or DatabaseClock()
    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session, clock=clock).reserve_refund(
            order_id=order_id,
            offered_by=offered_by,
            reason_code=reason_code,
        )

    if reservation.action != "reserved":
        state = reservation.state
        return RefundResult(
            order_id=reservation.order_id,
            state=state,
            operation_id=reservation.operation_id,
            external_call=False,
            reserved_points=reservation.reserved_points,
        )
    if (
        reservation.operation_id is None
        or reservation.telegram_id is None
        or not reservation.charge_id
    ):
        raise PaymentError("refund_reservation_incomplete")
    if reservation.reserved_points <= 0:
        raise PaymentError("refund_reservation_empty")

    # This durable ``sent`` marker is committed before the network call. A
    # crash between the commit and the response is therefore reconciled from
    # Telegram history instead of being silently retried or abandoned.
    async with UnitOfWork(session_factory) as uow:
        await PaymentService(uow.session, clock=clock).mark_refund_sent(
            order_id=order_id,
            operation_id=reservation.operation_id,
        )

    return await _execute_claimed_refund(
        session_factory,
        gateway,
        claim=RefundClaim(
            claimed=True,
            order_id=reservation.order_id,
            operation_id=reservation.operation_id,
            telegram_id=reservation.telegram_id,
            charge_id=reservation.charge_id,
            reserved_points=reservation.reserved_points,
        ),
        clock=clock,
    )


async def recover_reserved_refunds(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: PaymentGateway,
    *,
    clock: Clock | None = None,
    limit: int = 20,
) -> int:
    """Finish refunds stranded between the reservation commit and ``sent``.

    Only operations older than the grace window are eligible, so a live
    ``request_full_refund`` that has just reserved but not yet marked ``sent``
    cannot be raced. The claim is committed before the external call; a second
    worker sees ``sent`` and does nothing.
    """
    clock = clock or DatabaseClock()
    async with session_factory() as session:
        now = await clock.now(session)
        threshold = now - timedelta(seconds=STAR_REFUND_RESERVED_GRACE_SECONDS)
        due_ids = list(
            (
                await session.execute(
                    select(StarOrder.id)
                    .join(
                        StarRefundOperation,
                        StarRefundOperation.order_id == StarOrder.id,
                    )
                    .where(
                        StarOrder.status == StarOrderStatus.REFUND_PENDING,
                        StarRefundOperation.state == "reserved",
                        StarRefundOperation.created_at <= threshold,
                        StarOrder.refund_reserved_points.is_not(None),
                    )
                    .distinct()
                    .order_by(StarOrder.id)
                    .limit(limit)
                )
            ).scalars()
        )

    recovered = 0
    for order_id in due_ids:
        async with UnitOfWork(session_factory) as uow:
            claim = await PaymentService(uow.session, clock=clock).claim_reserved_refund(
                order_id=order_id
            )
        if not claim.claimed:
            if claim.reason is not None:
                async with UnitOfWork(session_factory) as uow:
                    await PaymentService(uow.session, clock=clock).escalate_invalid_reservation(
                        order_id=order_id, reason=claim.reason
                    )
            continue
        recovered += 1
        await _execute_claimed_refund(
            session_factory,
            gateway,
            claim=claim,
            clock=clock,
        )
    return recovered


async def collect_refunded_charge_ids(gateway: PaymentGateway) -> set[str]:
    """Return charge ids for which Telegram reports a negative Star transaction."""
    refunded: set[str] = set()
    for page in range(STAR_REFUND_RECONCILE_MAX_PAGES):
        transactions = await gateway.get_star_transactions(
            offset=page * STAR_REFUND_RECONCILE_PAGE_SIZE,
            limit=STAR_REFUND_RECONCILE_PAGE_SIZE,
        )
        for transaction in transactions:
            if transaction.amount < 0:
                refunded.add(transaction.id)
        if len(transactions) < STAR_REFUND_RECONCILE_PAGE_SIZE:
            break
    return refunded


async def reconcile_due_refunds(
    session_factory: async_sessionmaker[AsyncSession],
    gateway: PaymentGateway,
    *,
    clock: Clock | None = None,
    limit: int = 20,
) -> int:
    """Resolve uncertain refunds only from positive Telegram evidence."""
    clock = clock or DatabaseClock()
    async with session_factory() as session:
        now = await clock.now(session)
        threshold = now - timedelta(seconds=STAR_REFUND_RECONCILE_SECONDS)
        due_ids = list(
            (
                await session.execute(
                    select(StarOrder.id)
                    .join(
                        StarRefundOperation,
                        StarRefundOperation.order_id == StarOrder.id,
                    )
                    .where(
                        or_(
                            (
                                (StarOrder.status == StarOrderStatus.RECONCILING)
                                & (StarOrder.reconciling_since <= threshold)
                            ),
                            (
                                (StarOrder.status == StarOrderStatus.REFUND_PENDING)
                                & (StarRefundOperation.state == "sent")
                                & (StarRefundOperation.last_attempt_at <= threshold)
                            ),
                        )
                    )
                    .distinct()
                    .order_by(StarOrder.id)
                    .limit(limit)
                )
            ).scalars()
        )
    if not due_ids:
        return 0

    refunded_charges = await collect_refunded_charge_ids(gateway)
    resolved = 0
    for order_id in due_ids:
        async with session_factory() as session:
            order = await session.get(StarOrder, order_id)
            charge_id = order.telegram_payment_charge_id if order is not None else None
        if charge_id is not None and charge_id in refunded_charges:
            async with UnitOfWork(session_factory) as uow:
                await PaymentService(uow.session, clock=clock).reconcile_confirmed_refund(
                    order_id=order_id, response_code="get_star_transactions"
                )
            resolved += 1
            continue
        async with UnitOfWork(session_factory) as uow:
            attempts = await PaymentService(uow.session, clock=clock).mark_refund_unresolved(
                order_id=order_id
            )
        if attempts >= STAR_REFUND_MAX_RECONCILE_ATTEMPTS:
            # Retain the reservation and keep the case visible. Releasing would
            # risk paying the user back after Telegram already refunded them.
            logger.error(
                "payment.refund_reconciliation_overdue order_id=%s attempts=%s",
                order_id,
                attempts,
            )
    return resolved


async def expire_due_star_orders(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock | None = None,
    limit: int = 100,
) -> int:
    """Fail abandoned orders. Paid/refund states are never touched."""
    clock = clock or DatabaseClock()
    async with session_factory() as session:
        now = await clock.now(session)
        grace = timedelta(hours=STAR_PAYMENT_GRACE_HOURS)
        due_ids = list(
            (
                await session.execute(
                    select(StarOrder.id)
                    .where(
                        or_(
                            (
                                StarOrder.status.in_(EXPIRABLE_STATES)
                                & (StarOrder.expires_at <= now)
                            ),
                            (
                                (StarOrder.status == StarOrderStatus.PRE_CHECKOUT_PASSED)
                                & (StarOrder.expires_at + grace <= now)
                            ),
                        )
                    )
                    .order_by(StarOrder.expires_at)
                    .limit(limit)
                )
            ).scalars()
        )
    expired = 0
    for order_id in due_ids:
        async with UnitOfWork(session_factory) as uow:
            service = PaymentService(uow.session, clock=clock)
            order = await service._lock_order_by_id(order_id)
            if order is None:
                continue
            now = await clock.now(uow.session)
            if (order.status in EXPIRABLE_STATES and order.expires_at <= now) or (
                order.status is StarOrderStatus.PRE_CHECKOUT_PASSED
                and order.expires_at + timedelta(hours=STAR_PAYMENT_GRACE_HOURS) <= now
            ):
                order.status = StarOrderStatus.FAILED
                expired += 1
    return expired


__all__ = [
    "CreatedOrder",
    "PaymentError",
    "PaymentResult",
    "PaymentService",
    "PreCheckoutDecision",
    "RecentOrderView",
    "RefundClaim",
    "RefundReservation",
    "RefundResult",
    "TopupPackageView",
    "collect_refunded_charge_ids",
    "expire_due_star_orders",
    "reconcile_due_refunds",
    "recover_reserved_refunds",
    "request_full_refund",
]
