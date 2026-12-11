"""Telegram Stars top-up screens, pre-checkout validation, and settlement.

Handlers stay thin: every financial decision and ledger posting lives in
:class:`pr_point.application.payments.PaymentService`. The Telegram invoice call
happens after the order is committed and outside any database transaction.
"""

from __future__ import annotations

import logging

from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.payments import (
    PaymentError,
    PaymentService,
    PreCheckoutDecision,
)
from pr_point.bot.callbacks import PayCallback, is_valid_pay
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.screens import (
    paysupport_keyboard,
    render_paysupport,
    render_topup,
    render_topup_invoice_sent,
    topup_keyboard,
)
from pr_point.core.i18n import translate
from pr_point.core.locales import normalize_locale
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.payments import (
    AiogramPaymentGateway,
    PaymentGateway,
    PaymentGatewayError,
)

logger = logging.getLogger(__name__)


def _gateway(payment_gateway: PaymentGateway | None, bot) -> PaymentGateway | None:
    if payment_gateway is not None:
        return payment_gateway
    if bot is not None:
        return AiogramPaymentGateway(bot)
    return None


async def _topup_packages(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session:
        service = PaymentService(session)
        return await service.list_packages(), await service.policy()


async def send_topup_home(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    state: FSMContext | None = None,
) -> None:
    if state is not None:
        await state.clear()
    packages, policy = await _topup_packages(session_factory)
    await message.answer(
        render_topup(packages, locale, points_per_star=policy.points_per_star),
        reply_markup=topup_keyboard(packages, message.from_user.id, locale),
    )


async def edit_topup_home(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
) -> None:
    packages, policy = await _topup_packages(session_factory)
    await callback.message.edit_text(
        render_topup(packages, locale, points_per_star=policy.points_per_star),
        reply_markup=topup_keyboard(packages, callback.from_user.id, locale),
    )


async def send_paysupport(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    state: FSMContext | None = None,
) -> None:
    if state is not None:
        await state.clear()
    if user is None:
        await message.answer(translate("start.registration_required", locale=locale))
        return
    async with session_factory() as session:
        orders = await PaymentService(session).list_recent_orders(user.id)
    await message.answer(
        render_paysupport(orders, locale),
        reply_markup=paysupport_keyboard(message.from_user.id, locale),
    )


async def handle_topup_command(
    message: Message,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
) -> None:
    if user is None or session_factory is None:
        await message.answer(translate("start.registration_required", locale=locale))
        return
    await send_topup_home(message, user, session_factory, locale, state)


async def handle_paysupport_command(
    message: Message,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
) -> None:
    if session_factory is None:
        return
    await send_paysupport(message, user, session_factory, locale, state)


async def handle_pay_callback(
    callback: CallbackQuery,
    callback_data: PayCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    payment_gateway: PaymentGateway | None = None,
    bot=None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_pay(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return

    if state is not None:
        await state.clear()

    if callback_data.action == "home":
        await edit_topup_home(callback, user, session_factory, locale)
        await callback.answer()
        return

    gateway = _gateway(payment_gateway, bot)
    if gateway is None:
        await callback.answer(translate("topup.error.unavailable", locale=locale), show_alert=True)
        return

    try:
        async with UnitOfWork(session_factory) as uow:
            order = await PaymentService(uow.session).create_order(
                user.id,
                callback_data.package_id,
                request_key=callback_data.request,
            )
    except PaymentError as exc:
        key = f"topup.error.{exc.code}"
        text = translate(key, locale=locale)
        if text == key:
            text = translate("topup.error.unavailable", locale=locale)
        await callback.answer(text, show_alert=True)
        return

    # Claim the single invoice send before the network call. A duplicate
    # delivery of the same rendered action resolves to the same order and sees
    # the claim, so it cannot send a second independent invoice.
    try:
        async with UnitOfWork(session_factory) as uow:
            claimed = await PaymentService(uow.session).claim_invoice_dispatch(order.order_id)
    except PaymentError:
        await callback.answer(translate("topup.invoice_pending", locale=locale), show_alert=True)
        return
    if not claimed:
        text = translate("topup.invoice_pending", locale=locale)
        await callback.answer(text, show_alert=True)
        return

    title = translate("topup.invoice.title", locale=locale)
    description = translate(
        "topup.invoice.description",
        locale=locale,
        stars=order.stars_amount,
        points=order.points_amount,
    )
    try:
        message_id = await gateway.send_invoice(
            chat_id=order.telegram_id,
            title=title,
            description=description,
            payload=order.payload,
            stars_amount=order.stars_amount,
        )
    except PaymentGatewayError as exc:
        logger.warning(
            "payment.invoice_failed order_id=%s failure=%s",
            order.order_id,
            exc.failure.value,
        )
        async with UnitOfWork(session_factory) as uow:
            service = PaymentService(uow.session)
            if exc.definitive:
                # Telegram definitely rejected the invoice: no delivery exists.
                await service.mark_invoice_failed(order.order_id, exc.failure.value)
            else:
                # A timeout or server error does not prove rejection. Keep the
                # claimed invoice_sent state so a delivered invoice can still be
                # paid; never resend automatically.
                await service.mark_invoice_delivery_unknown(order.order_id, exc.failure.value)
        if exc.definitive:
            await callback.answer(translate("topup.error.invoice", locale=locale), show_alert=True)
        else:
            await callback.answer(
                translate("topup.invoice.unconfirmed", locale=locale), show_alert=True
            )
        return
    except Exception:
        logger.exception("payment.invoice_unexpected order_id=%s", order.order_id)
        async with UnitOfWork(session_factory) as uow:
            # An unexpected adapter error is also an uncertain delivery result.
            await PaymentService(uow.session).mark_invoice_delivery_unknown(
                order.order_id, "unexpected"
            )
        await callback.answer(
            translate("topup.invoice.unconfirmed", locale=locale), show_alert=True
        )
        return

    async with UnitOfWork(session_factory) as uow:
        await PaymentService(uow.session).mark_invoice_sent(order.order_id, message_id)

    await callback.message.edit_text(
        render_topup_invoice_sent(order.stars_amount, order.points_amount, locale),
        reply_markup=topup_keyboard([], callback.from_user.id, locale),
    )
    await callback.answer()


async def handle_pre_checkout_query(
    query: PreCheckoutQuery,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    payment_gateway: PaymentGateway | None = None,
    bot=None,
    event_update=None,
    locale: str | None = None,
) -> None:
    """Validate and answer a pre-checkout query. Never credit Points here."""
    update_id = int(getattr(event_update, "update_id", 0) or 0)
    fallback_locale = locale or normalize_locale(
        query.from_user.language_code if query.from_user is not None else None
    )
    decision = PreCheckoutDecision(
        ok=False, order_id=None, reason="unavailable", locale=fallback_locale
    )
    if session_factory is not None:
        try:
            async with UnitOfWork(session_factory) as uow:
                decision = await PaymentService(uow.session).prepare_pre_checkout(
                    payload=query.invoice_payload,
                    currency=query.currency,
                    total_amount=query.total_amount,
                    telegram_user_id=query.from_user.id if query.from_user else 0,
                    update_id=update_id,
                )
        except Exception:
            logger.exception("payment.pre_checkout_failed")
            decision = PreCheckoutDecision(
                ok=False, order_id=None, reason="unavailable", locale=fallback_locale
            )

    gateway = _gateway(payment_gateway, bot)
    if gateway is None:
        logger.error("payment.pre_checkout_gateway_missing")
        return

    error_message = None
    if not decision.ok:
        key = f"topup.precheckout.{decision.reason}"
        error_message = translate(key, locale=decision.locale)
        if error_message == key:
            error_message = translate("topup.precheckout.unavailable", locale=decision.locale)
    try:
        await gateway.answer_pre_checkout(query.id, ok=decision.ok, error_message=error_message)
    except PaymentGatewayError:
        # Telegram expires an unanswered query; never retry into a duplicate
        # checkout or issue a second answer for the same query id.
        logger.exception("payment.pre_checkout_answer_failed")


async def handle_successful_payment(
    message: Message,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    event_update=None,
) -> None:
    payment = message.successful_payment
    if payment is None or session_factory is None or message.from_user is None:
        return

    update_id = int(getattr(event_update, "update_id", 0) or 0)
    try:
        async with UnitOfWork(session_factory) as uow:
            result = await PaymentService(uow.session).settle_payment(
                payload=payment.invoice_payload,
                currency=payment.currency,
                total_amount=payment.total_amount,
                telegram_charge_id=payment.telegram_payment_charge_id,
                provider_charge_id=payment.provider_payment_charge_id,
                telegram_user_id=message.from_user.id,
                update_id=update_id,
            )
    except Exception:
        logger.exception("payment.settlement_failed")
        await message.answer(translate("topup.payment_review", locale=locale))
        return

    if result.duplicate:
        return
    if result.credited_points > 0:
        await message.answer(
            translate(
                "topup.paid",
                locale=locale,
                stars=payment.total_amount,
                points=result.credited_points,
            )
        )
        return
    if result.status == "support_review":
        await message.answer(translate("topup.payment_review", locale=locale))


__all__ = [
    "edit_topup_home",
    "handle_pay_callback",
    "handle_paysupport_command",
    "handle_pre_checkout_query",
    "handle_successful_payment",
    "handle_topup_command",
    "send_paysupport",
    "send_topup_home",
]
