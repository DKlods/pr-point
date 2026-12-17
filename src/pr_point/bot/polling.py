"""Custom polling runner with a PostgreSQL polling singleton.

Critical updates are never passed through aiogram's ``_process_update`` or
detached tasks. Each one is applied in a single PostgreSQL transaction whose
first statement is the durable ``(bot_id, update_id)`` inbox claim. The in-memory
offset advances only after that transaction commits, so a crash re-delivers the
update and the inbox suppresses duplicate effects.

A dedicated, non-pooled session-level advisory lock per bot token guarantees a
second process fails closed instead of polling concurrently. Losing the
lock-owning connection stops the runner; it never silently reconnects without
reacquiring the lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from pr_point.application.auto_sources import AutoSourceError
from pr_point.application.ingestion import (
    ChannelPostEvent,
    ChatSharedEvent,
    MembershipEvent,
    claim_inbox,
    ingest_channel_post,
    ingest_chat_shared,
    ingest_edited_channel_post,
    ingest_membership,
    mark_inbox_processed,
    update_type_of,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

logger = logging.getLogger(__name__)

POLL_ERROR_BACKOFF_SECONDS = 5.0


class PollingSingletonError(RuntimeError):
    """Another process owns the bot's polling lock."""


class PollingLockLostError(RuntimeError):
    """The lock-owning database connection was lost; polling must stop."""


def polling_lock_key(token: str) -> int:
    digest = hashlib.sha256(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+asyncpg://"):
        return dsn
    if dsn.startswith("postgresql://"):
        return dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    return dsn


async def acquire_polling_singleton(
    database_url: str, token: str
) -> tuple[AsyncEngine, AsyncConnection]:
    """Acquire the session-level advisory lock or fail closed."""
    engine = create_async_engine(_asyncpg_dsn(database_url), poolclass=NullPool)
    connection = await engine.connect()
    try:
        locked = (
            await connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": polling_lock_key(token)},
            )
        ).scalar_one()
    except Exception:
        await connection.close()
        await engine.dispose()
        raise
    if not locked:
        await connection.close()
        await engine.dispose()
        raise PollingSingletonError(
            "another bot process already owns the polling lock for this token"
        )
    logger.info("polling.singleton_acquired key=%s", polling_lock_key(token))
    return engine, connection


async def _lock_is_alive(connection: AsyncConnection) -> bool:
    try:
        await connection.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


async def _process_critical_update(
    *,
    session_factory,
    bot_id: int,
    update: Any,
    update_type: str,
    settings,
) -> bool:
    payload = _payload_for_update(update)
    try:
        async with UnitOfWork(session_factory) as uow:
            session = uow.session
            claimed = await claim_inbox(
                session,
                bot_id=bot_id,
                update_id=int(update.update_id),
                update_type=update_type,
                payload=payload,
            )
            if not claimed:
                # At-least-once delivery; the effects were already committed.
                return True
            moment = datetime.now(UTC)
            if update_type in {"channel_post", "edited_channel_post"}:
                post = getattr(update, update_type)
                event = ChannelPostEvent(
                    chat_id=int(post.chat.id),
                    message_id=int(post.message_id),
                    chat_username=post.chat.username,
                    chat_title=post.chat.title,
                    occurred_at=post.date,
                    update_id=int(update.update_id),
                )
                if update_type == "channel_post":
                    await ingest_channel_post(
                        session,
                        event=event,
                        max_queue_rows=settings.auto_queue_max_rows,
                    )
                else:
                    await ingest_edited_channel_post(session, event=event)
            elif update_type == "chat_shared":
                message = update.message
                shared = message.chat_shared
                user_id = message.from_user.id if message.from_user is not None else 0
                try:
                    await ingest_chat_shared(
                        session,
                        bot_id=bot_id,
                        event=ChatSharedEvent(
                            telegram_user_id=int(user_id),
                            request_id=int(shared.request_id),
                            chat_id=int(shared.chat_id),
                            username=shared.username,
                            title=shared.title,
                            update_id=int(update.update_id),
                        ),
                    )
                except AutoSourceError as exc:
                    # Rejected selections (expired, reused, stale, not public)
                    # are expected outcomes. Consume the update instead of
                    # blocking the offset forever with a rolled-back inbox row.
                    logger.warning(
                        "polling.chat_shared_rejected update_id=%s code=%s",
                        int(update.update_id),
                        exc.code,
                    )
            else:
                event = update.my_chat_member
                await ingest_membership(
                    session,
                    event=MembershipEvent(
                        chat_id=int(event.chat.id),
                        chat_type=str(event.chat.type),
                        chat_title=event.chat.title,
                        member_status=str(event.new_chat_member.status),
                        update_id=int(update.update_id),
                        occurred_at=event.date or moment,
                    ),
                )
            await mark_inbox_processed(session, bot_id=bot_id, update_id=int(update.update_id))
        return True
    except Exception:
        logger.exception(
            "polling.critical_update_failed update_id=%s type=%s",
            getattr(update, "update_id", None),
            update_type,
        )
        return False


def _payload_for_update(update: Any) -> dict[str, Any]:
    """Store only a bounded routing summary, never a full permanent payload."""
    result: dict[str, Any] = {"update_id": int(update.update_id)}
    if getattr(update, "channel_post", None) is not None:
        post = update.channel_post
        result.update(
            {
                "chat_id": int(post.chat.id),
                "message_id": int(post.message_id),
            }
        )
    elif getattr(update, "edited_channel_post", None) is not None:
        post = update.edited_channel_post
        result.update(
            {
                "chat_id": int(post.chat.id),
                "message_id": int(post.message_id),
            }
        )
    return result


async def run_polling_runner(
    bot: Bot,
    dispatcher: Dispatcher,
    settings,
    *,
    token: str,
    session_factory,
    stop_event: asyncio.Event,
    lock_engine: AsyncEngine,
    lock_connection: AsyncConnection,
) -> None:
    """Poll until stopped; never advance the offset past a failed transaction."""
    bot_id = int(bot.id)
    offset: int | None = None
    try:
        while not stop_event.is_set():
            if not await _lock_is_alive(lock_connection):
                raise PollingLockLostError("polling singleton lock connection was lost")
            try:
                updates = await bot.get_updates(
                    offset=offset,
                    timeout=settings.polling_timeout_seconds,
                    allowed_updates=list(settings.allowed_updates_list),
                )
            except TelegramRetryAfter as exc:
                logger.warning("polling.retry_after seconds=%s", exc.retry_after)
                await _wait(stop_event, float(exc.retry_after))
                continue
            except Exception:
                logger.exception("polling.get_updates_failed")
                await _wait(stop_event, POLL_ERROR_BACKOFF_SECONDS)
                continue

            for update in updates:
                update_type = update_type_of(update)
                if update_type is not None:
                    committed = await _process_critical_update(
                        session_factory=session_factory,
                        bot_id=bot_id,
                        update=update,
                        update_type=update_type,
                        settings=settings,
                    )
                    if not committed:
                        # Do not advance past an uncommitted critical update and
                        # do not process later updates from this batch.
                        await _wait(stop_event, POLL_ERROR_BACKOFF_SECONDS)
                        break
                else:
                    # Best-effort path for unrelated updates. A handler failure
                    # is logged and never blocks or rewinds critical updates.
                    try:
                        await dispatcher.feed_update(bot, update)
                    except Exception:
                        logger.exception(
                            "polling.noncritical_update_failed update_id=%s",
                            getattr(update, "update_id", None),
                        )
                offset = int(update.update_id) + 1
    finally:
        with contextlib.suppress(Exception):
            await lock_connection.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": polling_lock_key(token)},
            )
        await lock_connection.close()
        await lock_engine.dispose()
        logger.info("polling.stopped bot_id=%s", bot_id)


async def _wait(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=max(0.1, seconds))
    except TimeoutError:
        return
