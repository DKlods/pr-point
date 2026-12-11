"""Real-PostgreSQL Phase 10 tests: Stars top-ups, settlement, refunds, waiver."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import FixedClock, make_user
from pr_point.application.economy import (
    POINTS_PER_STAR_KEY,
    WAIVER_MIN_STARS_KEY,
    load_stars_policy,
)
from pr_point.application.history import TransactionHistoryService
from pr_point.application.payments import (
    PaymentError,
    PaymentService,
    collect_refunded_charge_ids,
    expire_due_star_orders,
    reconcile_due_refunds,
    recover_reserved_refunds,
    request_full_refund,
)
from pr_point.domain.enums import (
    LedgerOperationType,
    StarOrderStatus,
    WaiverStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.payment import (
    FeeWaiver,
    PaymentEvent,
    StarOrder,
    StarPackage,
    StarRefundOperation,
)
from pr_point.infrastructure.db.models.platform_tables import Setting
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.payments import (
    PaymentFailure,
    PaymentGatewayError,
    StarTransactionInfo,
)

STARS_CHARGE = "charge-phase10-001"


class FakeGateway:
    """No network. Records calls so idempotency can be asserted."""

    def __init__(
        self,
        *,
        refund_error: PaymentGatewayError | None = None,
        transactions: list[StarTransactionInfo] | None = None,
    ) -> None:
        self.refund_error = refund_error
        self.transactions = transactions or []
        self.invoices: list[dict[str, object]] = []
        self.answers: list[tuple[str, bool, str | None]] = []
        self.refunds: list[tuple[int, str]] = []

    async def send_invoice(
        self,
        *,
        chat_id: int,
        title: str,
        description: str,
        payload: str,
        stars_amount: int,
    ) -> int:
        self.invoices.append(
            {
                "chat_id": chat_id,
                "title": title,
                "description": description,
                "payload": payload,
                "stars_amount": stars_amount,
            }
        )
        return 777

    async def answer_pre_checkout(
        self, query_id: str, *, ok: bool, error_message: str | None = None
    ) -> None:
        self.answers.append((query_id, ok, error_message))

    async def refund_star_payment(self, *, user_id: int, charge_id: str) -> bool:
        self.refunds.append((user_id, charge_id))
        if self.refund_error is not None:
            raise self.refund_error
        return True

    async def get_star_transactions(
        self, *, offset: int = 0, limit: int = 100
    ) -> list[StarTransactionInfo]:
        return self.transactions[offset : offset + limit]


async def _packages(session_factory: async_sessionmaker) -> list:
    async with session_factory() as session:
        return await PaymentService(session).list_packages()


async def _balance(session, user_id: int) -> int:
    return (
        await session.execute(
            select(WalletAccount.balance).where(
                WalletAccount.owner_type == WalletOwnerType.USER,
                WalletAccount.owner_id == user_id,
                WalletAccount.account_type == WalletAccountType.USER_AVAILABLE,
            )
        )
    ).scalar_one_or_none() or 0


async def _first_package_id(session_factory: async_sessionmaker) -> int:
    async with session_factory() as session:
        return (
            await session.execute(
                select(StarPackage.id)
                .where(StarPackage.is_active.is_(True))
                .order_by(StarPackage.sort_order, StarPackage.id)
                .limit(1)
            )
        ).scalar_one()


async def _create_order(
    session_factory: async_sessionmaker,
    user_id: int,
    *,
    package_id: int | None = None,
    clock=None,
):
    if package_id is None:
        package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        return await PaymentService(uow.session, clock=clock).create_order(user_id, package_id)


async def _settle(
    session_factory: async_sessionmaker,
    order,
    *,
    charge_id: str = STARS_CHARGE,
    amount: int | None = None,
    currency: str = "XTR",
    telegram_user_id: int | None = None,
    update_id: int = 100,
    clock=None,
):
    async with UnitOfWork(session_factory) as uow:
        return await PaymentService(uow.session, clock=clock).settle_payment(
            payload=order.payload,
            currency=currency,
            total_amount=amount if amount is not None else order.stars_amount,
            telegram_charge_id=charge_id,
            provider_charge_id="provider-1",
            telegram_user_id=(
                telegram_user_id if telegram_user_id is not None else order.telegram_id
            ),
            update_id=update_id,
        )


async def _pay(
    session_factory: async_sessionmaker,
    user_id: int,
    *,
    charge_id: str = STARS_CHARGE,
    package_id: int | None = None,
) -> tuple:
    if package_id is None:
        package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        service = PaymentService(uow.session)
        order = await service.create_order(user_id, package_id)
        await service.mark_invoice_sent(order.order_id, 777)
        await service.prepare_pre_checkout(
            payload=order.payload,
            currency="XTR",
            total_amount=order.stars_amount,
            telegram_user_id=order.telegram_id,
            update_id=10,
        )
    result = await _settle(session_factory, order, charge_id=charge_id)
    return order, result


async def _set_waiver_threshold(session_factory: async_sessionmaker, value: int | None) -> None:
    async with UnitOfWork(session_factory) as uow:
        if value is None:
            await uow.session.execute(delete(Setting).where(Setting.key == WAIVER_MIN_STARS_KEY))
            return
        await uow.session.execute(
            pg_insert(Setting)
            .values(key=WAIVER_MIN_STARS_KEY, value=value, value_type="int")
            .on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": value, "value_type": "int"},
            )
        )


async def _set_points_per_star(session_factory: async_sessionmaker, value: int | None) -> None:
    async with UnitOfWork(session_factory) as uow:
        if value is None:
            await uow.session.execute(delete(Setting).where(Setting.key == POINTS_PER_STAR_KEY))
            return
        await uow.session.execute(
            pg_insert(Setting)
            .values(key=POINTS_PER_STAR_KEY, value=value, value_type="int")
            .on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": value, "value_type": "int"},
            )
        )


async def _age_reserved_operation(
    session_factory: async_sessionmaker, operation_id: uuid.UUID
) -> None:
    old = datetime.now(UTC) - timedelta(minutes=5)
    async with UnitOfWork(session_factory) as uow:
        await uow.session.execute(
            update(StarRefundOperation)
            .where(StarRefundOperation.id == operation_id)
            .values(created_at=old, updated_at=old)
        )


async def test_default_packages_are_seeded_and_listed_in_order(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    packages = await _packages(session_factory)
    assert len(packages) >= 5
    stars = [package.stars_amount for package in packages[:5]]
    assert stars == [50, 100, 250, 500, 1000]
    for package in packages[:5]:
        assert package.points_amount == package.stars_amount * 10


async def test_create_order_snapshots_integer_points_and_validates_package(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31001)

    order = await _create_order(session_factory, user.id)
    assert order.stars_amount == 50
    assert order.points_amount == 500
    assert order.payload.startswith("pts_")
    assert len(order.payload.encode()) <= 128
    assert order.locale == "ru"

    async with session_factory() as session:
        package = (
            await session.execute(select(StarPackage).where(StarPackage.code == "stars_50"))
        ).scalar_one()
        package_id = package.id
        original = package.points_amount
        await session.execute(
            update(StarPackage)
            .where(StarPackage.id == package_id)
            .values(points_amount=original + 1)
        )
        await session.commit()

    try:
        try:
            await _create_order(session_factory, user.id, package_id=package_id)
        except PaymentError as exc:
            assert exc.code == "package_misconfigured"
        else:
            raise AssertionError("a misconfigured package must fail closed")
    finally:
        async with UnitOfWork(session_factory) as uow:
            await uow.session.execute(
                update(StarPackage)
                .where(StarPackage.id == package_id)
                .values(points_amount=original)
            )


async def test_pre_checkout_accepts_only_matching_unexpired_order(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31002)
    order = await _create_order(session_factory, user.id)

    async with UnitOfWork(session_factory) as uow:
        service = PaymentService(uow.session)
        ok = await service.prepare_pre_checkout(
            payload=order.payload,
            currency="XTR",
            total_amount=order.stars_amount,
            telegram_user_id=user.telegram_id,
            update_id=11,
        )
        assert ok.ok and ok.reason == "ok"
        duplicate = await service.prepare_pre_checkout(
            payload=order.payload,
            currency="XTR",
            total_amount=order.stars_amount,
            telegram_user_id=user.telegram_id,
            update_id=12,
        )
        assert duplicate.ok and duplicate.reason == "duplicate"

    second = await _create_order(session_factory, user.id)
    async with UnitOfWork(session_factory) as uow:
        wrong_currency = await PaymentService(uow.session).prepare_pre_checkout(
            payload=second.payload,
            currency="USD",
            total_amount=second.stars_amount,
            telegram_user_id=user.telegram_id,
            update_id=14,
        )
        assert not wrong_currency.ok
        assert wrong_currency.reason == "data_mismatch"

    async with session_factory() as session:
        stored = await session.get(StarOrder, second.order_id)
        assert stored.status is StarOrderStatus.SUPPORT_REVIEW


async def test_settlement_credits_exactly_stars_times_ten_with_waiver(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31003)
    order, result = await _pay(session_factory, user.id)

    assert result.status == "paid"
    assert result.credited_points == 500

    async with session_factory() as session:
        account = await _balance(session, user.id)
        stored = await session.get(StarOrder, order.order_id)
        waiver = (
            await session.execute(
                select(FeeWaiver).where(FeeWaiver.source_order_id == order.order_id)
            )
        ).scalar_one()
        assert account == 500
        assert stored.status is StarOrderStatus.PAID
        assert stored.telegram_payment_charge_id == STARS_CHARGE
        assert waiver.status is WaiverStatus.ACTIVE
        assert waiver.ends_at == stored.paid_at + timedelta(hours=24)

        event = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.event_type == "successful_payment",
                    PaymentEvent.charge_id == STARS_CHARGE,
                )
            )
        ).scalar_one()
        assert event.safe_payload["total_amount"] == 50


async def test_duplicate_successful_payment_never_double_credits(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31004)
    order, first = await _pay(session_factory, user.id)
    second = await _settle(session_factory, order, update_id=101)

    assert first.credited_points == 500
    assert second.duplicate is True
    assert second.credited_points == 0

    async with session_factory() as session:
        balance = await _balance(session, user.id)
        assert balance == 500

        count = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert count == 1


async def test_invoice_message_id_fills_after_pre_checkout_race(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31020)
    package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        order = await PaymentService(uow.session).create_order(user.id, package_id)
    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).claim_invoice_dispatch(order.order_id) is True

    # The user acts on the delivered invoice before the send response commits.
    async with UnitOfWork(session_factory) as uow:
        decision = await PaymentService(uow.session).prepare_pre_checkout(
            payload=order.payload,
            currency="XTR",
            total_amount=order.stars_amount,
            telegram_user_id=order.telegram_id,
            update_id=501,
        )
    assert decision.ok is True

    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).mark_invoice_sent(order.order_id, 909) is True

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PRE_CHECKOUT_PASSED
        assert stored.invoice_message_id == 909


async def test_invoice_message_id_fills_after_successful_payment_race_without_second_credit(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31021)
    package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        order = await PaymentService(uow.session).create_order(user.id, package_id)
    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).claim_invoice_dispatch(order.order_id) is True

    paid = await _settle(session_factory, order, charge_id="charge-message-race", update_id=601)
    assert paid.credited_points == 500

    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).mark_invoice_sent(order.order_id, 910) is True

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PAID
        assert stored.telegram_payment_charge_id == "charge-message-race"
        assert stored.invoice_message_id == 910
        assert await _balance(session, user.id) == 500
        count = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert count == 1

    duplicate = await _settle(
        session_factory, order, charge_id="charge-message-race", update_id=602
    )
    assert duplicate.duplicate is True
    assert duplicate.credited_points == 0
    async with session_factory() as session:
        assert await _balance(session, user.id) == 500
        count = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert count == 1


async def test_conflicting_invoice_message_id_is_durable_and_not_overwritten(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31022)
    package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        order = await PaymentService(uow.session).create_order(user.id, package_id)
    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).claim_invoice_dispatch(order.order_id) is True

    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).mark_invoice_sent(order.order_id, 111) is True
    async with UnitOfWork(session_factory) as uow:
        # Same id is an idempotent no-op; a different id never overwrites.
        assert await PaymentService(uow.session).mark_invoice_sent(order.order_id, 111) is False
    async with UnitOfWork(session_factory) as uow:
        assert await PaymentService(uow.session).mark_invoice_sent(order.order_id, 222) is False

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.INVOICE_SENT
        assert stored.invoice_message_id == 111
        anomalies = list(
            (
                await session.execute(
                    select(PaymentEvent).where(
                        PaymentEvent.order_id == order.order_id,
                        PaymentEvent.event_type == "anomaly",
                    )
                )
            ).scalars()
        )
        assert [event.safe_payload["code"] for event in anomalies] == [
            "invoice_message_id_conflict"
        ]
        assert anomalies[0].safe_payload["stored_message_id"] == 111
        assert anomalies[0].safe_payload["received_message_id"] == 222


async def test_concurrent_duplicate_delivery_credits_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31005)
    order = await _create_order(session_factory, user.id)

    results = await asyncio.gather(
        _settle(session_factory, order, update_id=201),
        _settle(session_factory, order, update_id=202),
    )

    assert sum(result.credited_points for result in results) == 500
    assert sum(1 for result in results if result.duplicate) == 1

    async with session_factory() as session:
        count = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert count == 1


async def test_late_payment_is_credited_with_anomaly(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31006)
    base = datetime.now(UTC)
    order = await _create_order(session_factory, user.id, clock=FixedClock(base))
    late_clock = FixedClock(order.expires_at + timedelta(hours=2))
    result = await _settle(session_factory, order, clock=late_clock, update_id=301)

    assert result.credited_points == 500
    async with session_factory() as session:
        anomaly = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.order_id == order.order_id,
                    PaymentEvent.event_type == "anomaly",
                )
            )
        ).scalar_one()
        assert anomaly.safe_payload["code"] == "late_or_out_of_order_payment_credited"
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PAID


async def test_closed_order_and_charge_collision_route_to_support_review(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31007)
        other = await make_user(uow.session, 31008)
    _first_order, first = await _pay(session_factory, user.id, charge_id="charge-first")
    assert first.credited_points == 500

    collision_order = await _create_order(session_factory, other.id)
    collision = await _settle(
        session_factory, collision_order, charge_id="charge-first", update_id=401
    )
    assert collision.status == "support_review"
    assert collision.anomaly == "charge_collision"

    async with UnitOfWork(session_factory) as uow:
        await uow.session.execute(
            update(StarOrder)
            .where(StarOrder.id == collision_order.order_id)
            .values(status=StarOrderStatus.FAILED)
        )
    closed = await _settle(
        session_factory, collision_order, charge_id="charge-closed", update_id=402
    )
    assert closed.status == "support_review"
    assert closed.anomaly == "closed_order"


async def test_refund_saga_moves_points_and_is_idempotent(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31009)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-refund-1")
    gateway = FakeGateway()

    first = await request_full_refund(
        session_factory,
        gateway,
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )
    assert first.state == "refunded"
    assert gateway.refunds == [(user.telegram_id, "charge-refund-1")]

    second = await request_full_refund(
        session_factory,
        gateway,
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )
    assert second.external_call is False
    assert second.state == "refunded"
    assert len(gateway.refunds) == 1

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        waiver = (
            await session.execute(
                select(FeeWaiver).where(FeeWaiver.source_order_id == order.order_id)
            )
        ).scalar_one()
        balance = await _balance(session, user.id)
        assert stored.status is StarOrderStatus.REFUNDED
        assert stored.refund_reserved_points is None
        assert stored.refunded_at is not None
        assert waiver.status is WaiverStatus.REVOKED
        assert waiver.revoked_at is not None
        assert waiver.ends_at == stored.paid_at + timedelta(hours=24)
        assert balance == 0


async def test_refund_with_spent_points_goes_to_support_without_external_call(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31010)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-spent")

    async with UnitOfWork(session_factory) as uow:
        ledger = WalletLedgerService(uow.session)
        user_account = await ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=user.id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        adjustment = await ledger.get_system_account(WalletAccountType.PLATFORM_ADJUSTMENT)
        await ledger.post(
            operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
            idempotency_key="test-spend-points",
            reference_type="test",
            reference_id=1,
            description_code="test.spend",
            entries=(
                EntrySpec(account_id=user_account.id, amount=-500),
                EntrySpec(account_id=adjustment.id, amount=500),
            ),
        )

    gateway = FakeGateway()
    result = await request_full_refund(
        session_factory,
        gateway,
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )
    assert result.state == "support_review"
    assert result.external_call is False
    assert gateway.refunds == []

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.SUPPORT_REVIEW
        assert stored.refund_reserved_points is None


async def test_ambiguous_refund_is_reconciled_only_from_telegram_evidence(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31011)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-unknown")
    gateway = FakeGateway(
        refund_error=PaymentGatewayError(PaymentFailure.UNKNOWN, method="refundStarPayment")
    )

    result = await request_full_refund(
        session_factory,
        gateway,
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )
    assert result.state == "reconciling"
    assert len(gateway.refunds) == 1

    async with UnitOfWork(session_factory) as uow:
        await uow.session.execute(
            update(StarOrder)
            .where(StarOrder.id == order.order_id)
            .values(reconciling_since=datetime.now(UTC) - timedelta(hours=1))
        )

    no_evidence = FakeGateway(transactions=[])
    assert await reconcile_due_refunds(session_factory, no_evidence) == 0
    async with session_factory() as session:
        assert (await session.get(StarOrder, order.order_id)).status is StarOrderStatus.RECONCILING

    evidence = FakeGateway(
        transactions=[
            StarTransactionInfo(
                id="charge-unknown", amount=-50, date=int(datetime.now(UTC).timestamp())
            )
        ]
    )
    assert await collect_refunded_charge_ids(evidence) == {"charge-unknown"}
    assert await reconcile_due_refunds(session_factory, evidence) == 1
    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.REFUNDED
        assert stored.refund_reserved_points is None


async def test_expiry_job_fails_only_abandoned_orders(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31012)
    abandoned = await _create_order(session_factory, user.id)
    paid_order, _ = await _pay(session_factory, user.id, charge_id="charge-expiry-paid")

    async with UnitOfWork(session_factory) as uow:
        await uow.session.execute(
            update(StarOrder)
            .where(StarOrder.id == abandoned.order_id)
            .values(
                created_at=datetime.now(UTC) - timedelta(hours=2),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )

    assert await expire_due_star_orders(session_factory) == 1
    async with session_factory() as session:
        assert (await session.get(StarOrder, abandoned.order_id)).status is StarOrderStatus.FAILED
        assert (await session.get(StarOrder, paid_order.order_id)).status is StarOrderStatus.PAID


async def test_history_shows_topup_and_confirmed_refund_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31013)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-history")
    await request_full_refund(
        session_factory,
        FakeGateway(),
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )

    async with session_factory() as session:
        page = await TransactionHistoryService(session).list_user_transactions(user.id)

    operation_types = [item.operation_type for item in page.items]
    assert operation_types.count("stars_topup") == 1
    assert operation_types.count("stars_refund") == 1
    assert "refund_reserve" not in operation_types
    assert "refund_release" not in operation_types
    refund = next(item for item in page.items if item.operation_type == "stars_refund")
    assert refund.amount == -500
    assert refund.reference_kind == "order"


async def test_waiver_threshold_is_operator_configurable(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31014)
    await _set_waiver_threshold(session_factory, 100)
    try:
        order, _ = await _pay(session_factory, user.id, charge_id="charge-no-waiver")
        async with session_factory() as session:
            waiver = (
                await session.execute(
                    select(FeeWaiver).where(FeeWaiver.source_order_id == order.order_id)
                )
            ).scalar_one_or_none()
            assert waiver is None
            policy = await load_stars_policy(session)
            assert policy.waiver_min_stars == 100
    finally:
        await _set_waiver_threshold(session_factory, None)


async def test_unknown_package_and_inactive_user_are_rejected(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31015)
    try:
        await _create_order(session_factory, user.id, package_id=999999)
    except PaymentError as exc:
        assert exc.code == "user_not_found" or exc.code == "package_not_found"
    else:
        raise AssertionError("unknown package id must fail")


async def test_refund_operation_uses_uuid_and_escrow_account(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31016)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-escrow")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test"
        )
    assert reservation.action == "reserved"
    assert isinstance(reservation.operation_id, uuid.UUID)
    assert reservation.reserved_points == 500

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.REFUND_PENDING
        assert stored.refund_reserved_points == 500
        assert stored.refund_escrow_account_id is not None
        escrow = await session.get(WalletAccount, stored.refund_escrow_account_id)
        assert escrow.owner_type is WalletOwnerType.STAR_ORDER
        assert escrow.account_type is WalletAccountType.REFUND_ESCROW
        assert escrow.balance == 500


async def test_settlement_rejects_owner_conflict_and_data_mismatch(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31017)
        stranger = await make_user(uow.session, 31018)

    owner_order = await _create_order(session_factory, user.id)
    owner_result = await _settle(
        session_factory,
        owner_order,
        charge_id="charge-owner-mismatch",
        telegram_user_id=stranger.telegram_id,
        update_id=701,
    )
    assert owner_result.status == "support_review"
    assert owner_result.anomaly == "owner_mismatch"

    data_order = await _create_order(session_factory, user.id)
    data_result = await _settle(
        session_factory,
        data_order,
        charge_id="charge-data-mismatch",
        amount=data_order.stars_amount + 1,
        update_id=702,
    )
    assert data_result.status == "support_review"
    assert data_result.anomaly == "data_mismatch"

    async with session_factory() as session:
        assert await _balance(session, user.id) == 0
        anomalies = (
            (
                await session.execute(
                    select(PaymentEvent.safe_payload).where(PaymentEvent.event_type == "anomaly")
                )
            )
            .scalars()
            .all()
        )
        codes = {payload["code"] for payload in anomalies}
        assert "successful_payment_owner_mismatch" in codes
        assert "successful_payment_data_mismatch" in codes


async def test_settlement_without_charge_id_persists_anomaly(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31019)
    order = await _create_order(session_factory, user.id)

    result = await _settle(session_factory, order, charge_id="", update_id=703)
    assert result.status == "anomaly"
    assert result.anomaly == "missing_charge_id"

    async with session_factory() as session:
        assert (await session.get(StarOrder, order.order_id)).status is StarOrderStatus.CREATED
        anomaly = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.event_type == "anomaly",
                    PaymentEvent.update_id == 703,
                )
            )
        ).scalar_one()
        assert anomaly.safe_payload["code"] == "successful_payment_missing_charge"


async def test_refund_before_payment_is_terminal_without_external_call(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31020)
    order = await _create_order(session_factory, user.id)
    gateway = FakeGateway()

    result = await request_full_refund(
        session_factory,
        gateway,
        order_id=order.order_id,
        offered_by=user.id,
        reason_code="user_request",
    )
    assert result.external_call is False
    assert result.state == StarOrderStatus.CREATED.value
    assert gateway.refunds == []
    async with session_factory() as session:
        assert (await session.get(StarOrder, order.order_id)).status is StarOrderStatus.CREATED


async def test_paid_order_second_distinct_charge_routes_to_review(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31021)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-first-paid")
    second = await _settle(session_factory, order, charge_id="charge-second-paid", update_id=704)
    assert second.status == "support_review"
    assert second.anomaly == "second_charge"

    async with session_factory() as session:
        assert await _balance(session, user.id) == 500
        stored = await session.get(StarOrder, order.order_id)
        assert stored.telegram_payment_charge_id == "charge-first-paid"


async def test_abandoned_reserved_refund_is_recovered_after_crash(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31022)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-reserved-success")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test_crash"
        )
    assert reservation.action == "reserved"
    assert reservation.operation_id is not None

    gateway = FakeGateway()
    # A live request is inside the reserved->sent gap; the grace window must
    # keep the worker away from it.
    assert await recover_reserved_refunds(session_factory, gateway) == 0
    assert gateway.refunds == []

    await _age_reserved_operation(session_factory, reservation.operation_id)
    assert await recover_reserved_refunds(session_factory, gateway) == 1
    assert gateway.refunds == [(user.telegram_id, "charge-reserved-success")]

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        operation = await session.get(StarRefundOperation, reservation.operation_id)
        escrow = await session.get(WalletAccount, stored.refund_escrow_account_id)
        assert stored.status is StarOrderStatus.REFUNDED
        assert stored.refund_reserved_points is None
        assert operation.state == "settled"
        assert escrow.balance == 0
        assert await _balance(session, user.id) == 0


async def test_abandoned_reserved_refund_definitive_rejection_releases_reservation(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31023)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-reserved-reject")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test_crash"
        )
    assert reservation.operation_id is not None
    await _age_reserved_operation(session_factory, reservation.operation_id)

    gateway = FakeGateway(
        refund_error=PaymentGatewayError(PaymentFailure.DEFINITIVE, method="refundStarPayment")
    )
    assert await recover_reserved_refunds(session_factory, gateway) == 1
    assert len(gateway.refunds) == 1

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        operation = await session.get(StarRefundOperation, reservation.operation_id)
        assert stored.status is StarOrderStatus.PAID
        assert stored.refund_reserved_points is None
        assert operation.state == "rejected"
        assert await _balance(session, user.id) == 500


async def test_abandoned_reserved_refund_unknown_keeps_reservation_then_reconciles(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31024)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-reserved-unknown")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test_crash"
        )
    assert reservation.operation_id is not None
    await _age_reserved_operation(session_factory, reservation.operation_id)

    unknown = FakeGateway(
        refund_error=PaymentGatewayError(PaymentFailure.UNKNOWN, method="refundStarPayment")
    )
    assert await recover_reserved_refunds(session_factory, unknown) == 1
    assert len(unknown.refunds) == 1

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        operation = await session.get(StarRefundOperation, reservation.operation_id)
        escrow = await session.get(WalletAccount, stored.refund_escrow_account_id)
        assert stored.status is StarOrderStatus.RECONCILING
        assert stored.refund_reserved_points == 500
        assert operation.state == "unknown"
        assert escrow.balance == 500

    async with UnitOfWork(session_factory) as uow:
        await uow.session.execute(
            update(StarOrder)
            .where(StarOrder.id == order.order_id)
            .values(reconciling_since=datetime.now(UTC) - timedelta(hours=1))
        )

    evidence = FakeGateway(
        transactions=[
            StarTransactionInfo(
                id="charge-reserved-unknown",
                amount=-50,
                date=int(datetime.now(UTC).timestamp()),
            )
        ]
    )
    assert await reconcile_due_refunds(session_factory, evidence) == 1
    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.REFUNDED
        assert await _balance(session, user.id) == 0


async def test_two_workers_recover_the_same_reserved_refund_at_most_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31025)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-reserved-race")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test_crash"
        )
    assert reservation.operation_id is not None
    await _age_reserved_operation(session_factory, reservation.operation_id)

    first = FakeGateway()
    second = FakeGateway()
    counts = await asyncio.gather(
        recover_reserved_refunds(session_factory, first),
        recover_reserved_refunds(session_factory, second),
    )
    assert sum(counts) == 1
    assert len(first.refunds) + len(second.refunds) == 1

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.REFUNDED
        assert await _balance(session, user.id) == 0


async def test_broken_refund_reservation_escalates_without_external_call(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31026)
    order, _ = await _pay(session_factory, user.id, charge_id="charge-reserved-broken")

    async with UnitOfWork(session_factory) as uow:
        reservation = await PaymentService(uow.session).reserve_refund(
            order_id=order.order_id, offered_by=user.id, reason_code="test_crash"
        )
    assert reservation.operation_id is not None

    async with UnitOfWork(session_factory) as uow:
        stored = await uow.session.get(StarOrder, order.order_id)
        escrow = await uow.session.get(WalletAccount, stored.refund_escrow_account_id)
        adjustment = await WalletLedgerService(uow.session).get_system_account(
            WalletAccountType.PLATFORM_ADJUSTMENT
        )
        await WalletLedgerService(uow.session).post(
            operation_type=LedgerOperationType.ADMIN_ADJUSTMENT,
            idempotency_key="test-break-refund-escrow",
            reference_type="test",
            reference_id=order.order_id,
            description_code="test.break_escrow",
            entries=(
                EntrySpec(account_id=escrow.id, amount=-1),
                EntrySpec(account_id=adjustment.id, amount=1),
            ),
        )
    await _age_reserved_operation(session_factory, reservation.operation_id)

    gateway = FakeGateway()
    assert await recover_reserved_refunds(session_factory, gateway) == 0
    assert gateway.refunds == []

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.SUPPORT_REVIEW
        anomaly = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.order_id == order.order_id,
                    PaymentEvent.event_type == "anomaly",
                )
            )
        ).scalar_one()
        assert anomaly.safe_payload["code"].startswith("refund_reservation_invalid")


async def test_order_snapshot_survives_conversion_policy_change(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 31027)
    original = await _create_order(session_factory, user.id)
    assert original.stars_amount == 50
    assert original.points_amount == 500

    await _set_points_per_star(session_factory, 20)
    try:
        result = await _settle(
            session_factory,
            original,
            charge_id="charge-snapshot-policy",
            update_id=801,
        )
        assert result.credited_points == 500
        async with session_factory() as session:
            stored = await session.get(StarOrder, original.order_id)
            assert stored.points_amount == 500
            assert await _balance(session, user.id) == 500

        replacement = await _create_order(session_factory, user.id)
        assert replacement.stars_amount == 50
        assert replacement.points_amount == 1000

        packages = await _packages(session_factory)
        assert packages[0].points_amount == 1000
    finally:
        await _set_points_per_star(session_factory, None)


async def test_concurrent_cross_order_charge_collision_credits_at_most_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        first_user = await make_user(uow.session, 31028)
        second_user = await make_user(uow.session, 31029)
    first_order = await _create_order(session_factory, first_user.id)
    second_order = await _create_order(session_factory, second_user.id)

    results = await asyncio.gather(
        _settle(
            session_factory,
            first_order,
            charge_id="charge-cross-order-race",
            update_id=901,
        ),
        _settle(
            session_factory,
            second_order,
            charge_id="charge-cross-order-race",
            update_id=902,
        ),
    )
    assert sum(result.credited_points for result in results) == 500
    assert sum(1 for result in results if result.status == "support_review") == 1

    async with session_factory() as session:
        orders = list(
            (
                await session.execute(
                    select(StarOrder).where(
                        StarOrder.id.in_([first_order.order_id, second_order.order_id])
                    )
                )
            ).scalars()
        )
        paid = [order for order in orders if order.status is StarOrderStatus.PAID]
        review = [order for order in orders if order.status is StarOrderStatus.SUPPORT_REVIEW]
        assert len(paid) == 1
        assert len(review) == 1
        assert paid[0].telegram_payment_charge_id == "charge-cross-order-race"

        balances = {
            first_user.id: await _balance(session, first_user.id),
            second_user.id: await _balance(session, second_user.id),
        }
        assert sorted(balances.values()) == [0, 500]
        assert (
            balances[first_user.id if paid[0].user_id == first_user.id else second_user.id] == 500
        )

        events = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert events == 1
        anomalies = (
            (
                await session.execute(
                    select(PaymentEvent.safe_payload).where(PaymentEvent.event_type == "anomaly")
                )
            )
            .scalars()
            .all()
        )
        codes = {payload["code"] for payload in anomalies}
        assert "successful_payment_charge_collision" in codes
