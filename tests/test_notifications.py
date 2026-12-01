"""Notification sender tests: localized outbox rendering and retry-safe errors."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pr_point.bot.screens import submission_review_keyboard_from_params
from pr_point.domain.enums import OutboxStatus
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox
from pr_point.infrastructure.notifications import (
    BotNotificationSender,
    NotificationDeliveryError,
)


class FakeBot:
    def __init__(self, *, fail_media: bool = False, fail_text: bool = False) -> None:
        self.fail_media = fail_media
        self.fail_text = fail_text
        self.messages: list[tuple[int, str]] = []
        self.photos: list[dict[str, object]] = []
        self.documents: list[dict[str, object]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        if self.fail_text:
            raise RuntimeError("text rejected")
        self.messages.append((chat_id, text))

    async def send_photo(self, chat_id: int, photo: str, **kwargs) -> None:
        if self.fail_media:
            raise RuntimeError("photo rejected")
        self.photos.append({"chat_id": chat_id, "photo": photo, **kwargs})

    async def send_document(self, chat_id: int, document: str, **kwargs) -> None:
        if self.fail_media:
            raise RuntimeError("document rejected")
        self.documents.append({"chat_id": chat_id, "document": document, **kwargs})


def notification(
    *,
    locale: str = "ru",
    template_key: str = "notify.task.settled",
    event_type: str = "task.settled",
    params: dict[str, object] | None = None,
):
    return NotificationOutbox(
        event_type=event_type,
        telegram_chat_id=7001,
        locale=locale,
        template_key=template_key,
        params=params or {"task_id": 5, "reward": 90, "fee": 10},
        idempotency_key="notification-test",
        status=OutboxStatus.PENDING,
        attempts=0,
        next_attempt_at=datetime.now(UTC),
    )


def review_notification(*, media_type: str = "photo") -> NotificationOutbox:
    return notification(
        event_type="submission.pending_review",
        template_key="review.submission.new",
        locale="en",
        params={
            "notification_kind": "submission_review",
            "submission_id": 9,
            "task_id": 5,
            "performer": "@worker",
            "media_type": media_type,
            "file_id": "secret-file-reference",
            "reviewer_telegram_id": 7001,
        },
    )


def review_sender(bot: FakeBot) -> BotNotificationSender:
    return BotNotificationSender(
        bot,
        markup_builder=lambda row: submission_review_keyboard_from_params(
            row.params or {}, row.locale
        ),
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


async def test_sender_delivers_media_with_review_controls() -> None:
    bot = FakeBot()
    await review_sender(bot).send(review_notification(media_type="photo"))
    assert len(bot.photos) == 1
    photo = bot.photos[0]
    assert photo["chat_id"] == 7001
    assert photo["photo"] == "secret-file-reference"
    assert "New submission #9" in str(photo["caption"])
    assert photo["reply_markup"].inline_keyboard[0]

    await review_sender(bot).send(review_notification(media_type="document"))
    assert len(bot.documents) == 1
    document = bot.documents[0]
    assert document["document"] == "secret-file-reference"
    assert document["reply_markup"].inline_keyboard[0]


async def test_media_failure_falls_back_to_review_text_without_leaking_reference() -> None:
    bot = FakeBot(fail_media=True)
    await review_sender(bot).send(review_notification())
    assert not bot.photos
    assert len(bot.messages) == 1
    chat_id, text = bot.messages[0]
    assert chat_id == 7001
    assert "New submission #9" in text
    assert "secret-file-reference" not in text


async def test_review_media_requires_a_markup_builder() -> None:
    with pytest.raises(NotificationDeliveryError):
        await BotNotificationSender(FakeBot()).send(review_notification())
