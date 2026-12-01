"""Outbox delivery over aiogram.

The worker only sends rows that were committed by a business transaction. A
send failure updates retry metadata; it never touches money or task state.

Evidence-based review is fail-closed: an Approve/Reject keyboard is attached
only to a successfully delivered photo/document. If the media cannot be sent,
the notification fails and stays in the existing outbox retry/dead-letter path
instead of degrading into a text-only prompt that could be approved blindly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from pr_point.core.i18n import translate
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox

logger = logging.getLogger(__name__)

SUBMISSION_REVIEW_KIND = "submission_review"
MEDIA_TYPES = frozenset({"photo", "document"})

MarkupBuilder = Callable[[NotificationOutbox], object | None]


class NotificationDeliveryError(RuntimeError):
    """A notification cannot be delivered and should be retried or dead-lettered."""


class BotNotificationSender:
    def __init__(
        self,
        bot: Bot,
        *,
        markup_builder: MarkupBuilder | None = None,
    ) -> None:
        self._bot = bot
        self._markup_builder = markup_builder

    async def send(self, notification: NotificationOutbox) -> None:
        if notification.telegram_chat_id is None:
            raise NotificationDeliveryError("notification has no telegram_chat_id")
        params = notification.params or {}
        text = translate(
            notification.template_key,
            locale=notification.locale,
            **params,
        )
        if text == notification.template_key:
            raise NotificationDeliveryError(
                f"missing notification template: {notification.template_key}"
            )

        is_review = params.get("notification_kind") == SUBMISSION_REVIEW_KIND
        media_type = params.get("media_type")

        if media_type is None:
            if is_review:
                # Review requires the evidence itself. Never fall back to a
                # text prompt with decision controls.
                raise NotificationDeliveryError(
                    "submission review notification requires media evidence"
                )
            await self._send_text(notification, text)
            return

        if not isinstance(media_type, str) or media_type not in MEDIA_TYPES:
            raise NotificationDeliveryError(f"unsupported notification media type: {media_type!r}")

        file_id = params.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            # Do not log the reference. A missing reference is a permanent
            # delivery failure, so the row is retried/dead-lettered rather than
            # presented for approval without evidence.
            logger.warning("notification.media_reference_missing id=%s", notification.id)
            raise NotificationDeliveryError("notification media reference is missing")

        reply_markup = None
        if is_review:
            if self._markup_builder is None:
                raise NotificationDeliveryError("submission review markup is not configured")
            try:
                reply_markup = self._markup_builder(notification)
            except Exception as exc:
                raise NotificationDeliveryError("submission review markup failed") from exc
            if reply_markup is None:
                raise NotificationDeliveryError("submission review markup is missing")

        try:
            if media_type == "photo":
                await self._bot.send_photo(
                    chat_id=notification.telegram_chat_id,
                    photo=file_id,
                    caption=text,
                    reply_markup=reply_markup,
                )
            else:
                await self._bot.send_document(
                    chat_id=notification.telegram_chat_id,
                    document=file_id,
                    caption=text,
                    reply_markup=reply_markup,
                )
        except Exception as exc:
            # Never log the file reference. Re-raising keeps the original row in
            # the outbox retry path; it is never marked SENT without the media.
            logger.warning(
                "notification.media_delivery_failed id=%s media_type=%s error=%s",
                notification.id,
                media_type,
                type(exc).__name__,
            )
            raise NotificationDeliveryError("notification media delivery failed") from exc

    async def _send_text(self, notification: NotificationOutbox, text: str) -> None:
        try:
            await self._bot.send_message(
                chat_id=notification.telegram_chat_id,
                text=text,
                disable_web_page_preview=True,
            )
        except TelegramAPIError as exc:
            raise NotificationDeliveryError(str(exc)) from exc


__all__ = [
    "SUBMISSION_REVIEW_KIND",
    "BotNotificationSender",
    "NotificationDeliveryError",
]
