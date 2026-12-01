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
        self.messages: list[dict[str, object]] = []
        self.photos: list[dict[str, object]] = []
        self.documents: list[dict[str, object]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        if self.fail_text:
            raise RuntimeError("text rejected")
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})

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
) -> NotificationOutbox:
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


def review_notification(
    *,
    media_type: str = "photo",
    file_id: object = "secret-file-reference",
) -> NotificationOutbox:
    params: dict[str, object] = {
        "notification_kind": "submission_review",
        "submission_id": 9,
        "task_id": 5,
        "performer": "@worker",
        "media_type": media_type,
        "reviewer_telegram_id": 7001,
    }
    if file_id is not None:
        params["file_id"] = file_id
    return notification(
        event_type="submission.pending_review",
        template_key="review.submission.new",
        locale="en",
        params=params,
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
    assert [(m["chat_id"], m["text"]) for m in bot.messages] == [
        (7001, "Задание #5 засчитано. Начислено 90 баллов, комиссия 10.")
    ]

    await BotNotificationSender(bot).send(notification(locale="en"))
    assert (bot.messages[-1]["chat_id"], bot.messages[-1]["text"]) == (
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
    assert not bot.messages

    await review_sender(bot).send(review_notification(media_type="document"))
    assert len(bot.documents) == 1
    document = bot.documents[0]
    assert document["document"] == "secret-file-reference"
    assert document["reply_markup"].inline_keyboard[0]


async def test_media_failure_never_falls_back_to_text_review() -> None:
    bot = FakeBot(fail_media=True)
    with pytest.raises(NotificationDeliveryError):
        await review_sender(bot).send(review_notification())
    assert not bot.photos
    assert not bot.documents
    assert not bot.messages


async def test_missing_media_reference_fails_closed() -> None:
    for file_id in (None, "", 42):
        bot = FakeBot()
        with pytest.raises(NotificationDeliveryError):
            await review_sender(bot).send(review_notification(file_id=file_id))
        assert not bot.photos
        assert not bot.documents
        assert not bot.messages


async def test_review_without_media_type_fails_closed() -> None:
    bot = FakeBot()
    with pytest.raises(NotificationDeliveryError):
        await review_sender(bot).send(review_notification(media_type=None))
    assert not bot.messages


async def test_review_media_requires_a_markup_builder() -> None:
    with pytest.raises(NotificationDeliveryError):
        await BotNotificationSender(FakeBot()).send(review_notification())
