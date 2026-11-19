"""Notification outbox enqueue and retry processing.

Settlement and permission-loss transactions only insert rows. Delivery happens
after commit, so a Telegram failure can never roll back money or state.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import OutboxStatus
from pr_point.infrastructure.db.models.platform_tables import NotificationOutbox
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

logger = logging.getLogger(__name__)


async def enqueue_notification(
    session: AsyncSession,
    *,
    event_type: str,
    template_key: str,
    idempotency_key: str,
    locale: str = "ru",
    recipient_user_id: int | None = None,
    telegram_chat_id: int | None = None,
    params: dict[str, Any] | None = None,
) -> None:
    """Insert one outbox row; a duplicate key is a safe no-op."""
    await session.execute(
        pg_insert(NotificationOutbox)
        .values(
            event_type=event_type,
            recipient_user_id=recipient_user_id,
            telegram_chat_id=telegram_chat_id,
            locale=locale,
            template_key=template_key,
            params=params or {},
            idempotency_key=idempotency_key,
            status=OutboxStatus.PENDING,
            attempts=0,
            next_attempt_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
    )
    await session.flush()


class NotificationSender(Protocol):
    async def send(self, notification: NotificationOutbox) -> None: ...


async def process_due_notifications(
    session_factory,
    sender: NotificationSender,
    *,
    now: datetime | None = None,
    limit: int = 20,
    max_attempts: int = 5,
    retry_seconds: int = 60,
    lock_seconds: int = 300,
) -> int:
    """Deliver due rows one at a time and update retry state.

    A row is claimed with ``FOR UPDATE SKIP LOCKED`` before the network call so
    two workers cannot deliver it simultaneously. A crashed worker's claim is
    reclaimed after ``lock_seconds``. Failures are retried with a bounded
    attempt count and then become ``dead``.
    """
    current = now or datetime.now(UTC)
    delivered = 0
    for _ in range(limit):
        async with UnitOfWork(session_factory) as uow:
            row = (
                await uow.session.execute(
                    select(NotificationOutbox)
                    .where(
                        or_(
                            NotificationOutbox.status.in_(
                                [OutboxStatus.PENDING, OutboxStatus.FAILED]
                            ),
                            (
                                (NotificationOutbox.status == OutboxStatus.SENDING)
                                & (NotificationOutbox.locked_until < current)
                            ),
                        ),
                        NotificationOutbox.next_attempt_at <= current,
                    )
                    .order_by(NotificationOutbox.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if row is None:
                return delivered
            row.status = OutboxStatus.SENDING
            row.locked_until = current + timedelta(seconds=lock_seconds)
            row.attempts += 1
            row_id = row.id

        try:
            async with session_factory() as session:
                fresh = await session.get(NotificationOutbox, row_id)
                assert fresh is not None
                await sender.send(fresh)
        except Exception as exc:
            logger.warning("outbox.delivery_failed id=%s", row_id, exc_info=True)
            async with UnitOfWork(session_factory) as uow:
                failed = (
                    await uow.session.execute(
                        select(NotificationOutbox)
                        .where(NotificationOutbox.id == row_id)
                        .with_for_update()
                    )
                ).scalar_one()
                failed.last_error_code = type(exc).__name__[:80]
                if failed.attempts >= max_attempts:
                    failed.status = OutboxStatus.DEAD
                else:
                    failed.status = OutboxStatus.FAILED
                    failed.next_attempt_at = current + timedelta(seconds=retry_seconds)
                failed.locked_until = None
        else:
            async with UnitOfWork(session_factory) as uow:
                sent = (
                    await uow.session.execute(
                        select(NotificationOutbox)
                        .where(NotificationOutbox.id == row_id)
                        .with_for_update()
                    )
                ).scalar_one()
                sent.status = OutboxStatus.SENT
                sent.sent_at = current
                sent.locked_until = None
                sent.last_error_code = None
            delivered += 1
    return delivered
