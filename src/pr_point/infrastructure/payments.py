"""Telegram Stars payment adapter.

The application service never imports aiogram. This module translates the small
Bot API surface Phase 10 needs and classifies failures so an ambiguous refund is
never retried blindly.

Stars invoices use ``currency="XTR"`` and exactly one :class:`LabeledPrice`;
``provider_token`` must be omitted. The adapter also enforces Telegram's length
limits as a final guard, independent of the service that builds the strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import LabeledPrice

STARS_CURRENCY = "XTR"
INVOICE_TITLE_MAX = 32
INVOICE_DESCRIPTION_MAX = 255
INVOICE_PAYLOAD_MAX_BYTES = 128
START_PARAMETER_MAX = 64
_START_PARAMETER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class PaymentFailure(StrEnum):
    """How safe it is to repeat an external payment call."""

    TEMPORARY = "temporary"
    DEFINITIVE = "definitive"
    UNKNOWN = "unknown"


class PaymentGatewayError(RuntimeError):
    """A classified Telegram payment failure."""

    def __init__(self, failure: PaymentFailure, *, method: str) -> None:
        super().__init__(f"telegram {method} failed: {failure.value}")
        self.failure = failure
        self.method = method

    @property
    def temporary(self) -> bool:
        return self.failure is PaymentFailure.TEMPORARY

    @property
    def definitive(self) -> bool:
        return self.failure is PaymentFailure.DEFINITIVE


@dataclass(frozen=True, slots=True)
class StarTransactionInfo:
    """One entry from ``getStarTransactions`` without partner details."""

    id: str
    amount: int
    date: int
    source_user_id: int | None = None


class PaymentGateway(Protocol):
    async def send_invoice(
        self,
        *,
        chat_id: int,
        title: str,
        description: str,
        payload: str,
        stars_amount: int,
    ) -> int: ...

    async def answer_pre_checkout(
        self,
        query_id: str,
        *,
        ok: bool,
        error_message: str | None = None,
    ) -> None: ...

    async def refund_star_payment(self, *, user_id: int, charge_id: str) -> bool: ...

    async def get_star_transactions(
        self, *, offset: int = 0, limit: int = 100
    ) -> list[StarTransactionInfo]: ...


def _classify(exc: Exception, *, method: str) -> PaymentGatewayError:
    if isinstance(exc, TelegramRetryAfter):
        return PaymentGatewayError(PaymentFailure.TEMPORARY, method=method)
    if isinstance(exc, (TelegramNetworkError, TelegramServerError)):
        return PaymentGatewayError(PaymentFailure.TEMPORARY, method=method)
    if isinstance(
        exc,
        (
            TelegramBadRequest,
            TelegramForbiddenError,
            TelegramNotFound,
            TelegramUnauthorizedError,
        ),
    ):
        return PaymentGatewayError(PaymentFailure.DEFINITIVE, method=method)
    return PaymentGatewayError(PaymentFailure.UNKNOWN, method=method)


def _validate_invoice(
    *,
    title: str,
    description: str,
    payload: str,
    stars_amount: int,
    start_parameter: str,
) -> None:
    if not 1 <= len(title) <= INVOICE_TITLE_MAX:
        raise ValueError(f"invoice title must contain 1..{INVOICE_TITLE_MAX} characters")
    if not 1 <= len(description) <= INVOICE_DESCRIPTION_MAX:
        raise ValueError(
            f"invoice description must contain 1..{INVOICE_DESCRIPTION_MAX} characters"
        )
    if not 1 <= len(payload.encode("utf-8")) <= INVOICE_PAYLOAD_MAX_BYTES:
        raise ValueError(f"invoice payload must contain 1..{INVOICE_PAYLOAD_MAX_BYTES} bytes")
    if stars_amount <= 0:
        raise ValueError("invoice Stars amount must be positive")
    if not _START_PARAMETER_RE.match(start_parameter):
        raise ValueError("invoice start parameter must contain 1..64 URL-safe characters")


def _transaction_info(transaction: Any) -> StarTransactionInfo:
    source = getattr(transaction, "source", None)
    partner_user = getattr(source, "user", None)
    return StarTransactionInfo(
        id=str(transaction.id),
        amount=int(transaction.amount),
        date=int(transaction.date),
        source_user_id=int(partner_user.id) if partner_user is not None else None,
    )


class AiogramPaymentGateway:
    """Production adapter over an aiogram ``Bot``."""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_invoice(
        self,
        *,
        chat_id: int,
        title: str,
        description: str,
        payload: str,
        stars_amount: int,
        start_parameter: str | None = None,
    ) -> int:
        # A non-empty start parameter prevents forwarded copies from keeping an
        # active Pay button. The opaque order payload is safe to reuse: it holds
        # no user data or secret and pre-checkout still verifies ownership.
        start_parameter = start_parameter or payload
        _validate_invoice(
            title=title,
            description=description,
            payload=payload,
            stars_amount=stars_amount,
            start_parameter=start_parameter,
        )
        try:
            message = await self._bot.send_invoice(
                chat_id=chat_id,
                title=title,
                description=description,
                payload=payload,
                currency=STARS_CURRENCY,
                prices=[LabeledPrice(label=title, amount=stars_amount)],
                start_parameter=start_parameter,
            )
        except Exception as exc:
            raise _classify(exc, method="sendInvoice") from exc
        return int(message.message_id)

    async def answer_pre_checkout(
        self,
        query_id: str,
        *,
        ok: bool,
        error_message: str | None = None,
    ) -> None:
        try:
            await self._bot.answer_pre_checkout_query(
                pre_checkout_query_id=query_id,
                ok=ok,
                error_message=None if ok else error_message,
            )
        except Exception as exc:
            raise _classify(exc, method="answerPreCheckoutQuery") from exc

    async def refund_star_payment(self, *, user_id: int, charge_id: str) -> bool:
        try:
            result = await self._bot.refund_star_payment(
                user_id=user_id,
                telegram_payment_charge_id=charge_id,
            )
        except Exception as exc:
            raise _classify(exc, method="refundStarPayment") from exc
        if result is not True:
            raise PaymentGatewayError(PaymentFailure.UNKNOWN, method="refundStarPayment")
        return True

    async def get_star_transactions(
        self, *, offset: int = 0, limit: int = 100
    ) -> list[StarTransactionInfo]:
        try:
            result = await self._bot.get_star_transactions(offset=offset, limit=limit)
        except Exception as exc:
            raise _classify(exc, method="getStarTransactions") from exc
        return [_transaction_info(item) for item in result.transactions]


__all__ = [
    "INVOICE_DESCRIPTION_MAX",
    "INVOICE_PAYLOAD_MAX_BYTES",
    "INVOICE_TITLE_MAX",
    "STARS_CURRENCY",
    "START_PARAMETER_MAX",
    "AiogramPaymentGateway",
    "PaymentFailure",
    "PaymentGateway",
    "PaymentGatewayError",
    "StarTransactionInfo",
]
