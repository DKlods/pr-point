"""Outbox delivery over aiogram.

The worker only sends rows that were committed by a business transaction. A
send failure updates retry metadata; it never touches money or task state.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from pr_point.core.i18n import translate
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox

logger = logging.getLogger(__name__)


class NotificationDeliveryError(RuntimeError):
    """A notification cannot be delivered and should be retried or dead-lettered."""


class BotNotificationSender:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send(self, notification: NotificationOutbox) -> None:
        if notification.telegram_chat_id is None:
            raise NotificationDeliveryError("notification has no telegram_chat_id")
        text = translate(
            notification.template_key,
            locale=notification.locale,
            **(notification.params or {}),
        )
        if text == notification.template_key:
            raise NotificationDeliveryError(
                f"missing notification template: {notification.template_key}"
            )
        try:
            await self._bot.send_message(
                chat_id=notification.telegram_chat_id,
                text=text,
                disable_web_page_preview=True,
            )
        except TelegramAPIError as exc:
            raise NotificationDeliveryError(str(exc)) from exc
