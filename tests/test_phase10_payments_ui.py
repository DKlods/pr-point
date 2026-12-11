"""Phase 10 UI/adapter tests without any network calls."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import LabeledPrice
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from db_helpers import make_user
from pr_point.application.payments import PaymentService
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    PayCallback,
    is_valid_pay,
    pay_callback,
)
from pr_point.bot.handlers.payments import (
    handle_pay_callback,
    handle_paysupport_command,
    handle_pre_checkout_query,
    handle_successful_payment,
    send_topup_home,
)
from pr_point.bot.screens import (
    order_reference,
    render_paysupport,
    render_topup,
    topup_keyboard,
)
from pr_point.core.i18n import translate
from pr_point.domain.enums import StarOrderStatus, WalletAccountType, WalletOwnerType
from pr_point.infrastructure.db.models.payment import PaymentEvent, StarOrder, StarPackage
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.payments import (
    AiogramPaymentGateway,
    PaymentFailure,
    PaymentGatewayError,
    StarTransactionInfo,
)

LOCALE_EN = "en"
LOCALE_RU = "ru"


class FakeTelegramUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id
        self.telegram_id = telegram_id


class FakeUser:
    def __init__(self, user_id: int, telegram_id: int, locale: str = LOCALE_EN) -> None:
        self.id = user_id
        self.telegram_id = telegram_id
        self.locale = locale


class FakeMessage:
    def __init__(self, from_user=None, successful_payment=None) -> None:
        self.from_user = from_user
        self.successful_payment = successful_payment
        self.answers: list[tuple[str, object]] = []
        self.edited: list[tuple[str, object]] = []

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.answers.append((text, reply_markup))

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))


class FakeCallback:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeTelegramUser(telegram_id)
        self.message = FakeMessage(from_user=self.from_user)
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answers.append((text, show_alert))


class FakePreCheckoutQuery:
    def __init__(
        self,
        *,
        query_id: str,
        payload: str,
        currency: str = "XTR",
        total_amount: int = 50,
        telegram_id: int = 9001,
        language_code: str = "en",
    ) -> None:
        self.id = query_id
        self.invoice_payload = payload
        self.currency = currency
        self.total_amount = total_amount
        self.from_user = FakeTelegramUser(telegram_id)
        self.from_user.language_code = language_code


class FakeSuccessfulPayment:
    def __init__(
        self,
        *,
        payload: str,
        charge_id: str,
        amount: int = 50,
        currency: str = "XTR",
    ) -> None:
        self.invoice_payload = payload
        self.currency = currency
        self.total_amount = amount
        self.telegram_payment_charge_id = charge_id
        self.provider_payment_charge_id = "provider-1"


class FakeUpdate:
    def __init__(self, update_id: int) -> None:
        self.update_id = update_id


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


async def _available_balance(session, user_id: int) -> int:
    balance = (
        await session.execute(
            select(WalletAccount.balance).where(
                WalletAccount.owner_type == WalletOwnerType.USER,
                WalletAccount.owner_id == user_id,
                WalletAccount.account_type == WalletAccountType.USER_AVAILABLE,
            )
        )
    ).scalar_one_or_none()
    return balance or 0


class RecordingGateway:
    """FakeBot-backed adapter input; never touches the network."""

    def __init__(
        self,
        *,
        send_error: Exception | None = None,
        send_error_after_accept: Exception | None = None,
        refund_error: Exception | None = None,
        transactions: list[StarTransactionInfo] | None = None,
    ) -> None:
        self.send_error = send_error
        self.send_error_after_accept = send_error_after_accept
        self.refund_error = refund_error
        self.transactions = transactions or []
        self.invoices: list[dict[str, object]] = []
        self.answers: list[tuple[str, bool, str | None]] = []
        self.refunds: list[tuple[int, str]] = []

    async def send_invoice(self, *, chat_id, title, description, payload, stars_amount) -> int:
        if self.send_error is not None:
            raise self.send_error
        self.invoices.append(
            {
                "chat_id": chat_id,
                "title": title,
                "description": description,
                "payload": payload,
                "stars_amount": stars_amount,
            }
        )
        if self.send_error_after_accept is not None:
            # Telegram accepted the invoice but the client never saw the
            # response. The fake still counts the delivery as attempted.
            raise self.send_error_after_accept
        return 808

    async def answer_pre_checkout(self, query_id, *, ok, error_message=None) -> None:
        self.answers.append((query_id, ok, error_message))

    async def refund_star_payment(self, *, user_id, charge_id) -> bool:
        if self.refund_error is not None:
            raise self.refund_error
        self.refunds.append((user_id, charge_id))
        return True

    async def get_star_transactions(self, *, offset=0, limit=100):
        return self.transactions[offset : offset + limit]


class RacingGateway(RecordingGateway):
    """Delivers the invoice, then lets the user act before the send commits."""

    def __init__(self, *, before_return, **kwargs) -> None:
        super().__init__(**kwargs)
        self.before_return = before_return

    async def send_invoice(self, *, chat_id, title, description, payload, stars_amount) -> int:
        message_id = await super().send_invoice(
            chat_id=chat_id,
            title=title,
            description=description,
            payload=payload,
            stars_amount=stars_amount,
        )
        await self.before_return(self, payload)
        return message_id


class FakeBot:
    def __init__(self) -> None:
        self.invoices: list[dict[str, object]] = []
        self.answers: list[dict[str, object]] = []
        self.refunds: list[dict[str, object]] = []
        self.transactions: list[object] = []
        self.error: Exception | None = None

    async def send_invoice(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.invoices.append(kwargs)

        class Sent:
            message_id = 1234

        return Sent()

    async def answer_pre_checkout_query(self, **kwargs) -> None:
        if self.error is not None:
            raise self.error
        self.answers.append(kwargs)

    async def refund_star_payment(self, **kwargs) -> bool:
        if self.error is not None:
            raise self.error
        self.refunds.append(kwargs)
        return True

    async def get_star_transactions(self, **kwargs):
        class Transactions:
            def __init__(self, items):
                self.transactions = items

        return Transactions(self.transactions)


def test_pay_callback_validates_owner_freshness_and_package() -> None:
    now = int(time.time())
    buy = pay_callback("buy", 7001, package_id=3)
    assert is_valid_pay(buy, 7001)
    assert not is_valid_pay(buy, 7002)
    stale = pay_callback("buy", 7001, package_id=3, issued=now - STALE_CALLBACK_SECONDS - 1)
    assert not is_valid_pay(stale, 7001)
    assert not is_valid_pay(PayCallback(action="buy", package_id=0, owner=7001, issued=now), 7001)
    assert not is_valid_pay(
        PayCallback(action="unknown", package_id=3, owner=7001, issued=now), 7001
    )
    assert not is_valid_pay(
        PayCallback(action="buy", package_id=3, owner=7001, issued=now, request=""), 7001
    )
    assert re.fullmatch(r"[0-9a-f]{8}", buy.request)
    assert is_valid_pay(pay_callback("home", 7001), 7001)
    with pytest.raises(ValueError):
        pay_callback("buy", 7001, package_id=0)
    with pytest.raises(ValueError):
        pay_callback("nonsense", 7001)


def test_topup_screen_and_keyboard_are_localized_and_safe() -> None:
    package = SimpleNamespace(id=4, code="stars_100", stars_amount=100, points_amount=1000)
    english = render_topup([package], LOCALE_EN, points_per_star=10)
    russian = render_topup([package], LOCALE_RU, points_per_star=10)
    assert "100" in english and "1000" in english
    assert "100" in russian and "1000" in russian
    assert english != russian

    markup = topup_keyboard([package], 7001, LOCALE_EN)
    buy_button = markup.inline_keyboard[0][0]
    decoded = PayCallback.unpack(buy_button.callback_data)
    assert decoded.action == "buy"
    assert decoded.package_id == 4
    assert decoded.owner == 7001
    assert "payload" not in buy_button.callback_data.lower()


def test_paysupport_screen_uses_safe_order_reference() -> None:
    assert order_reference(42) == "PS-42"
    order = SimpleNamespace(
        order_id=42,
        stars_amount=50,
        points_amount=500,
        status="paid",
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        paid_at=None,
    )
    text = render_paysupport([order], LOCALE_EN)
    assert "PS-42" in text
    assert "50" in text and "500" in text
    assert "charge" not in text.lower()
    assert "payload" not in text.lower()


async def test_pay_callback_creates_order_sends_invoice_and_marks_sent(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32001)
    telegram_id = 32001
    package_id = await _first_package_id(session_factory)
    gateway = RecordingGateway()
    callback = FakeCallback(telegram_id)

    await handle_pay_callback(
        callback,
        pay_callback("buy", telegram_id, package_id=package_id),
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )

    assert len(gateway.invoices) == 1
    invoice = gateway.invoices[0]
    assert invoice["chat_id"] == telegram_id
    assert invoice["stars_amount"] == 50
    assert 1 <= len(invoice["title"]) <= 32
    assert 1 <= len(invoice["description"]) <= 255
    assert 1 <= len(str(invoice["payload"]).encode()) <= 128
    assert callback.message.edited, "the screen must switch to the invoice-sent state"
    assert callback.answers[-1] == (None, False)

    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.payload == invoice["payload"]))
        ).scalar_one()
        assert order.status is StarOrderStatus.INVOICE_SENT
        assert order.invoice_message_id == 808


async def test_pay_callback_rejects_foreign_or_stale_owner(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32002)
    gateway = RecordingGateway()
    callback = FakeCallback(9999)
    package_id = await _first_package_id(session_factory)

    await handle_pay_callback(
        callback,
        pay_callback("buy", 32002, package_id=package_id),
        user=FakeUser(user.id, 32002),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )
    assert gateway.invoices == []
    assert callback.answers[-1][1] is True
    assert callback.message.answers, "the persistent menu must be refreshed"


async def test_pay_callback_reports_definitive_invoice_rejection_and_closes_order(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32003)
    gateway = RecordingGateway(
        send_error=PaymentGatewayError(PaymentFailure.DEFINITIVE, method="sendInvoice")
    )
    callback = FakeCallback(32003)
    package_id = await _first_package_id(session_factory)

    await handle_pay_callback(
        callback,
        pay_callback("buy", 32003, package_id=package_id),
        user=FakeUser(user.id, 32003),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )
    assert callback.answers[-1] == (translate("topup.error.invoice", locale=LOCALE_EN), True)
    assert gateway.invoices == []
    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.user_id == user.id))
        ).scalar_one()
        assert order.status is StarOrderStatus.FAILED
        assert order.invoice_message_id is None
        anomaly = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.order_id == order.id,
                    PaymentEvent.event_type == "anomaly",
                )
            )
        ).scalar_one()
        assert anomaly.safe_payload["code"] == "invoice_send_failed"
        assert anomaly.safe_payload["detail"] == PaymentFailure.DEFINITIVE.value


async def test_ambiguous_invoice_delivery_stays_payable_and_credits_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32013)
    package_id = await _first_package_id(session_factory)
    gateway = RecordingGateway(
        send_error_after_accept=PaymentGatewayError(PaymentFailure.TEMPORARY, method="sendInvoice")
    )
    callback_data = pay_callback("buy", user.telegram_id, package_id=package_id, request="aaaaaaaa")

    await handle_pay_callback(
        FakeCallback(user.telegram_id),
        callback_data,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )

    # Telegram accepted the invoice but the response was lost. Exactly one
    # invoice was attempted and the order stays payable.
    assert len(gateway.invoices) == 1
    invoice_payload = gateway.invoices[0]["payload"]
    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.payload == invoice_payload))
        ).scalar_one()
        order_id = order.id
        order_stars = order.stars_amount
        assert order.status is StarOrderStatus.INVOICE_SENT
        assert order.invoice_message_id is None
        anomalies = list(
            (
                await session.execute(
                    select(PaymentEvent).where(
                        PaymentEvent.order_id == order_id,
                        PaymentEvent.event_type == "anomaly",
                    )
                )
            ).scalars()
        )
        assert [event.safe_payload["code"] for event in anomalies] == ["invoice_delivery_unknown"]
        assert anomalies[0].safe_payload["reason_code"] == PaymentFailure.TEMPORARY.value

    # A repeated delivery of the same rendered action must not send again.
    repeated_callback = FakeCallback(user.telegram_id)
    await handle_pay_callback(
        repeated_callback,
        callback_data,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )
    assert len(gateway.invoices) == 1
    assert repeated_callback.answers[-1] == (
        translate("topup.invoice_pending", locale=LOCALE_EN),
        True,
    )

    # The delivered-but-unconfirmed invoice is still legitimate.
    query = FakePreCheckoutQuery(
        query_id="ambiguous-query",
        payload=str(invoice_payload),
        total_amount=order_stars,
        telegram_id=user.telegram_id,
    )
    await handle_pre_checkout_query(
        query,
        session_factory=session_factory,
        payment_gateway=gateway,
        event_update=FakeUpdate(801),
    )
    assert gateway.answers[-1] == ("ambiguous-query", True, None)
    async with session_factory() as session:
        stored = await session.get(StarOrder, order_id)
        assert stored.status is StarOrderStatus.PRE_CHECKOUT_PASSED

    payment = FakeSuccessfulPayment(payload=str(invoice_payload), charge_id="charge-ambiguous-1")
    message = FakeMessage(from_user=FakeTelegramUser(user.telegram_id), successful_payment=payment)
    await handle_successful_payment(
        message,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        event_update=FakeUpdate(802),
    )
    assert message.answers and "500" in message.answers[0][0]

    async with session_factory() as session:
        stored = await session.get(StarOrder, order_id)
        assert stored.status is StarOrderStatus.PAID
        assert stored.invoice_message_id is None
        assert stored.telegram_payment_charge_id == "charge-ambiguous-1"
        assert await _available_balance(session, user.id) == 500
        credited = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert credited == 1

    # A duplicate successful payment never credits twice.
    duplicate_message = FakeMessage(
        from_user=FakeTelegramUser(user.telegram_id), successful_payment=payment
    )
    await handle_successful_payment(
        duplicate_message,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        event_update=FakeUpdate(803),
    )
    assert duplicate_message.answers == []
    async with session_factory() as session:
        assert await _available_balance(session, user.id) == 500
        credited = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert credited == 1


async def test_handler_persists_message_id_after_pre_checkout_race(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32015)
    package_id = await _first_package_id(session_factory)
    telegram_id = user.telegram_id

    async def before_return(racing, payload) -> None:
        query = FakePreCheckoutQuery(
            query_id="race-precheckout",
            payload=str(payload),
            total_amount=50,
            telegram_id=telegram_id,
        )
        await handle_pre_checkout_query(
            query,
            session_factory=session_factory,
            payment_gateway=racing,
            event_update=FakeUpdate(901),
        )
        assert racing.answers[-1] == ("race-precheckout", True, None)

    gateway = RacingGateway(before_return=before_return)
    callback = FakeCallback(telegram_id)
    await handle_pay_callback(
        callback,
        pay_callback("buy", telegram_id, package_id=package_id, request="cccccccc"),
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )

    assert len(gateway.invoices) == 1
    assert callback.message.edited
    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.user_id == user.id))
        ).scalar_one()
        assert order.status is StarOrderStatus.PRE_CHECKOUT_PASSED
        assert order.invoice_message_id == 808


async def test_handler_persists_message_id_after_successful_payment_race(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32016)
    package_id = await _first_package_id(session_factory)
    telegram_id = user.telegram_id
    payment = FakeSuccessfulPayment(payload="pending", charge_id="charge-handler-race")

    async def before_return(racing, payload) -> None:
        payment.invoice_payload = str(payload)
        message = FakeMessage(from_user=FakeTelegramUser(telegram_id), successful_payment=payment)
        await handle_successful_payment(
            message,
            user=FakeUser(user.id, telegram_id),
            session_factory=session_factory,
            locale=LOCALE_EN,
            event_update=FakeUpdate(902),
        )
        assert message.answers and "500" in message.answers[0][0]

    gateway = RacingGateway(before_return=before_return)
    callback = FakeCallback(telegram_id)
    await handle_pay_callback(
        callback,
        pay_callback("buy", telegram_id, package_id=package_id, request="dddddddd"),
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )

    assert len(gateway.invoices) == 1
    assert callback.message.edited
    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.user_id == user.id))
        ).scalar_one()
        assert order.status is StarOrderStatus.PAID
        assert order.invoice_message_id == 808
        assert order.telegram_payment_charge_id == "charge-handler-race"
        assert await _available_balance(session, user.id) == 500
        credited = (
            await session.execute(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "successful_payment")
            )
        ).scalar_one()
        assert credited == 1

    duplicate_message = FakeMessage(
        from_user=FakeTelegramUser(telegram_id), successful_payment=payment
    )
    await handle_successful_payment(
        duplicate_message,
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        event_update=FakeUpdate(903),
    )
    assert duplicate_message.answers == []
    async with session_factory() as session:
        assert await _available_balance(session, user.id) == 500


async def test_unexpected_invoice_error_keeps_order_claim_alive(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32014)
    package_id = await _first_package_id(session_factory)
    gateway = RecordingGateway(send_error_after_accept=RuntimeError("adapter crashed"))

    callback = FakeCallback(user.telegram_id)
    await handle_pay_callback(
        callback,
        pay_callback("buy", user.telegram_id, package_id=package_id, request="bbbbbbbb"),
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )

    assert len(gateway.invoices) == 1
    assert callback.answers[-1] == (
        translate("topup.invoice.unconfirmed", locale=LOCALE_EN),
        True,
    )
    async with session_factory() as session:
        order = (
            await session.execute(select(StarOrder).where(StarOrder.user_id == user.id))
        ).scalar_one()
        assert order.status is StarOrderStatus.INVOICE_SENT
        assert order.invoice_message_id is None
        anomalies = list(
            (
                await session.execute(
                    select(PaymentEvent).where(
                        PaymentEvent.order_id == order.id,
                        PaymentEvent.event_type == "anomaly",
                    )
                )
            ).scalars()
        )
        assert [event.safe_payload["code"] for event in anomalies] == ["invoice_delivery_unknown"]
        assert anomalies[0].safe_payload["reason_code"] == "unexpected"


async def test_pre_checkout_handler_accepts_then_rejects_mismatch(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32004)
    async with UnitOfWork(session_factory) as uow:
        order = await PaymentService(uow.session).create_order(
            user.id, await _first_package_id(session_factory)
        )

    gateway = RecordingGateway()
    query = FakePreCheckoutQuery(
        query_id="query-1",
        payload=order.payload,
        total_amount=order.stars_amount,
        telegram_id=user.telegram_id,
    )
    await handle_pre_checkout_query(
        query,
        session_factory=session_factory,
        payment_gateway=gateway,
        event_update=FakeUpdate(55),
    )
    assert gateway.answers == [("query-1", True, None)]

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PRE_CHECKOUT_PASSED

    second = FakePreCheckoutQuery(
        query_id="query-2",
        payload=order.payload,
        total_amount=order.stars_amount + 1,
        telegram_id=user.telegram_id,
    )
    await handle_pre_checkout_query(
        second,
        session_factory=session_factory,
        payment_gateway=gateway,
        event_update=FakeUpdate(56),
    )
    assert gateway.answers[-1][0] == "query-2"
    assert gateway.answers[-1][1] is False
    assert gateway.answers[-1][2]
    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PRE_CHECKOUT_PASSED
        anomaly = (
            await session.execute(
                select(PaymentEvent).where(
                    PaymentEvent.order_id == order.order_id,
                    PaymentEvent.event_type == "anomaly",
                )
            )
        ).scalar_one()
        assert anomaly.safe_payload["code"] == "pre_checkout_data_mismatch"


async def test_successful_payment_handler_credits_once(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32005)
    package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        order = await PaymentService(uow.session).create_order(user.id, package_id)

    payment = FakeSuccessfulPayment(payload=order.payload, charge_id="charge-ui-1")
    message = FakeMessage(from_user=FakeTelegramUser(user.telegram_id), successful_payment=payment)
    await handle_successful_payment(
        message,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        event_update=FakeUpdate(77),
    )
    assert message.answers
    assert "500" in message.answers[0][0]

    first_count = len(message.answers)
    await handle_successful_payment(
        message,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        event_update=FakeUpdate(78),
    )
    assert len(message.answers) == first_count, "duplicate updates stay silent"

    async with session_factory() as session:
        stored = await session.get(StarOrder, order.order_id)
        assert stored.status is StarOrderStatus.PAID


async def test_paysupport_command_lists_recent_orders_without_secrets(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32006)
    package_id = await _first_package_id(session_factory)
    async with UnitOfWork(session_factory) as uow:
        service = PaymentService(uow.session)
        order = await service.create_order(user.id, package_id)
        await service.mark_invoice_sent(order.order_id, 42)

    message = FakeMessage(from_user=FakeTelegramUser(user.telegram_id))
    await handle_paysupport_command(
        message,
        user=FakeUser(user.id, user.telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
    )
    assert message.answers
    text = message.answers[0][0]
    assert f"PS-{order.order_id}" in text
    assert order.payload not in text
    assert "charge" not in text.lower()


async def test_topup_home_renders_seeded_packages(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32007)
    message = FakeMessage(from_user=FakeTelegramUser(user.telegram_id))
    await send_topup_home(message, FakeUser(user.id, user.telegram_id), session_factory, LOCALE_RU)
    text = message.answers[0][0]
    assert "50" in text and "500" in text
    assert "1000" in text


async def test_repeated_topup_callback_is_idempotent_and_allows_new_purchase(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32011)
    async with session_factory() as session:
        package_ids = list(
            (
                await session.execute(
                    select(StarPackage.id)
                    .where(StarPackage.is_active.is_(True))
                    .order_by(StarPackage.sort_order, StarPackage.id)
                    .limit(2)
                )
            ).scalars()
        )
    gateway = RecordingGateway()
    telegram_id = user.telegram_id
    callback_data = pay_callback("buy", telegram_id, package_id=package_ids[0], request="aaaaaaaa")
    callback = FakeCallback(telegram_id)

    for _ in range(3):
        await handle_pay_callback(
            callback,
            callback_data,
            user=FakeUser(user.id, telegram_id),
            session_factory=session_factory,
            locale=LOCALE_EN,
            payment_gateway=gateway,
        )
    assert len(gateway.invoices) == 1

    async with session_factory() as session:
        orders = list(
            (await session.execute(select(StarOrder).where(StarOrder.user_id == user.id))).scalars()
        )
        assert len(orders) == 1
        first = orders[0]

    async with UnitOfWork(session_factory) as uow:
        await PaymentService(uow.session).settle_payment(
            payload=first.payload,
            currency="XTR",
            total_amount=first.stars_amount,
            telegram_charge_id="charge-ui-repeat",
            provider_charge_id="provider-ui",
            telegram_user_id=telegram_id,
            update_id=9001,
        )

    # Opening the top-up screen again mints a new request token, so an
    # intentional second purchase still works.
    second_callback_data = pay_callback(
        "buy", telegram_id, package_id=package_ids[0], request="bbbbbbbb"
    )
    await handle_pay_callback(
        FakeCallback(telegram_id),
        second_callback_data,
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )
    assert len(gateway.invoices) == 2

    # A different package selection remains a different order.
    other_package_data = pay_callback(
        "buy", telegram_id, package_id=package_ids[1], request="cccccccc"
    )
    await handle_pay_callback(
        FakeCallback(telegram_id),
        other_package_data,
        user=FakeUser(user.id, telegram_id),
        session_factory=session_factory,
        locale=LOCALE_EN,
        payment_gateway=gateway,
    )
    assert len(gateway.invoices) == 3
    async with session_factory() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(StarOrder).where(StarOrder.user_id == user.id)
            )
        ).scalar_one()
        assert count == 3


async def test_concurrent_duplicate_topup_callback_sends_one_invoice(
    clean_db: None, session_factory: async_sessionmaker
) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 32012)
    package_id = await _first_package_id(session_factory)
    gateway = RecordingGateway()
    callback_data = pay_callback("buy", user.telegram_id, package_id=package_id, request="deadbeef")

    await asyncio.gather(
        handle_pay_callback(
            FakeCallback(user.telegram_id),
            callback_data,
            user=FakeUser(user.id, user.telegram_id),
            session_factory=session_factory,
            locale=LOCALE_EN,
            payment_gateway=gateway,
        ),
        handle_pay_callback(
            FakeCallback(user.telegram_id),
            callback_data,
            user=FakeUser(user.id, user.telegram_id),
            session_factory=session_factory,
            locale=LOCALE_EN,
            payment_gateway=gateway,
        ),
    )
    assert len(gateway.invoices) == 1
    async with session_factory() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(StarOrder).where(StarOrder.user_id == user.id)
            )
        ).scalar_one()
        assert count == 1


async def test_adapter_builds_xtr_invoice_without_provider_token() -> None:
    bot = FakeBot()
    gateway = AiogramPaymentGateway(bot)
    message_id = await gateway.send_invoice(
        chat_id=9001,
        title="Top up",
        description="50 Stars = 500 Points",
        payload="pts_abc",
        stars_amount=50,
    )
    assert message_id == 1234
    sent = bot.invoices[0]
    assert sent["currency"] == "XTR"
    assert sent["prices"] == [LabeledPrice(label="Top up", amount=50)]
    assert "provider_token" not in sent
    assert len(sent["prices"]) == 1
    # A non-empty deep-link parameter removes the reusable Pay button from
    # forwarded copies of a single-user invoice.
    start_parameter = sent["start_parameter"]
    assert start_parameter == "pts_abc"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", start_parameter)


async def test_adapter_validates_invoice_limits() -> None:
    gateway = AiogramPaymentGateway(FakeBot())
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1, title="", description="d", payload="p", stars_amount=1
        )
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1, title="t" * 33, description="d", payload="p", stars_amount=1
        )
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1, title="t", description="d" * 256, payload="p", stars_amount=1
        )
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1, title="t", description="d", payload="p" * 129, stars_amount=1
        )
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1, title="t", description="d", payload="p", stars_amount=0
        )
    with pytest.raises(ValueError):
        await gateway.send_invoice(
            chat_id=1,
            title="t",
            description="d",
            payload="p",
            stars_amount=1,
            start_parameter="bad parameter",
        )


@pytest.mark.parametrize(
    ("error", "failure"),
    [
        (TelegramRetryAfter("sendInvoice", "slow down", 5), PaymentFailure.TEMPORARY),
        (TelegramNetworkError("sendInvoice", "offline"), PaymentFailure.TEMPORARY),
        (TelegramBadRequest("sendInvoice", "bad"), PaymentFailure.DEFINITIVE),
        (TelegramForbiddenError("sendInvoice", "blocked"), PaymentFailure.DEFINITIVE),
        (RuntimeError("boom"), PaymentFailure.UNKNOWN),
    ],
)
def test_adapter_classifies_failures(error, failure) -> None:
    from pr_point.infrastructure.payments import _classify

    classified = _classify(error, method="sendInvoice")
    assert classified.failure is failure


async def test_adapter_maps_star_transactions_and_refund_result() -> None:
    bot = FakeBot()

    class Source:
        user = type("User", (), {"id": 8080})()

    class Item:
        id = "tx-1"
        amount = -50
        date = 1000
        source = Source()

    bot.transactions = [Item()]
    gateway = AiogramPaymentGateway(bot)
    transactions = await gateway.get_star_transactions(offset=0, limit=10)
    assert transactions == [
        StarTransactionInfo(id="tx-1", amount=-50, date=1000, source_user_id=8080)
    ]
    assert await gateway.refund_star_payment(user_id=8080, charge_id="tx-1") is True
    assert bot.refunds == [{"user_id": 8080, "telegram_payment_charge_id": "tx-1"}]
