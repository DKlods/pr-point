"""Notification sender tests: localized outbox rendering and retry-safe errors."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pr_point.domain.enums import OutboxStatus
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox
from pr_point.infrastructure.notifications import (
    BotNotificationSender,
    NotificationDeliveryError,
)


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.messages.append((chat_id, text))


def notification(*, locale: str = "ru", template_key: str = "notify.task.settled"):
    return NotificationOutbox(
        event_type="task.settled",
        telegram_chat_id=7001,
        locale=locale,
        template_key=template_key,
        params={"task_id": 5, "reward": 90, "fee": 10},
        idempotency_key="notification-test",
        status=OutboxStatus.PENDING,
        attempts=0,
        next_attempt_at=datetime.now(UTC),
    )


async def test_sender_renders_localized_template() -> None:
    bot = FakeBot()
    await BotNotificationSender(bot).send(notification(locale="ru"))
    assert bot.messages == [(7001, "Задание #5 засчитано. Начислено 90 баллов, комиссия 10.")]

    await BotNotificationSender(bot).send(notification(locale="en"))
    assert bot.messages[-1] == (
        7001,
        "Task #5 credited. 90 Points paid, fee 10.",
    )


async def test_sender_rejects_missing_chat_or_template() -> None:
    sender = BotNotificationSender(FakeBot())
    missing_chat = notification()
    missing_chat.telegram_chat_id = None
    with pytest.raises(NotificationDeliveryError):
        await sender.send(missing_chat)

    with pytest.raises(NotificationDeliveryError):
        await sender.send(notification(template_key="notify.missing"))
