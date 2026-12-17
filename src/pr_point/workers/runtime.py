"""Worker process: heartbeat loop, attempt expiry, outbox delivery, shutdown."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pr_point.application.auto_campaigns import expire_auto_campaigns
from pr_point.application.auto_worker import (
    expire_deferred_work,
    process_due_auto_work,
    sweep_auto_work,
)
from pr_point.application.campaigns import finalize_pending_cancellations
from pr_point.application.cheques import expire_due_cheques
from pr_point.application.outbox import process_due_notifications
from pr_point.application.payments import (
    expire_due_star_orders,
    reconcile_due_refunds,
    recover_reserved_refunds,
)
from pr_point.application.settlement import expire_due_attempts
from pr_point.bot.app import build_bot
from pr_point.bot.screens import submission_review_keyboard_from_params
from pr_point.core.config import ConfigurationError
from pr_point.core.shutdown import install_stop_handlers
from pr_point.infrastructure.db import Database
from pr_point.infrastructure.notifications import BotNotificationSender
from pr_point.infrastructure.payments import AiogramPaymentGateway
from pr_point.infrastructure.redis import RedisClient

if TYPE_CHECKING:
    from pr_point.core.config import Settings

logger = logging.getLogger(__name__)

HEARTBEAT_KEY = "pr_point:worker:heartbeat"


class WorkerDependencyError(RuntimeError):
    """PostgreSQL or Redis was not reachable at startup."""


async def _heartbeat(redis_client: RedisClient, ttl: int) -> None:
    await redis_client.client.set(HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=ttl)
    logger.info("worker.heartbeat key=%s ttl=%s", HEARTBEAT_KEY, ttl)


async def _run(settings: Settings, stop_event: asyncio.Event) -> None:
    database = Database(settings)
    redis_client = RedisClient(settings)
    bot = None
    sender = None
    try:
        try:
            await database.ping()
            await redis_client.ping()
        except Exception as exc:
            raise WorkerDependencyError(
                "PostgreSQL or Redis is unreachable. Start the Compose services "
                "and check DATABASE_URL/REDIS_URL."
            ) from exc

        try:
            bot = build_bot(settings, settings.require_bot_token())
            sender = BotNotificationSender(
                bot,
                markup_builder=lambda notification: submission_review_keyboard_from_params(
                    notification.params or {}, notification.locale
                ),
            )
        except ConfigurationError:
            logger.warning("worker.notifications_disabled reason=bot_token_missing")

        logger.info("worker.started")
        while not stop_event.is_set():
            await _heartbeat(redis_client, settings.worker_heartbeat_ttl_seconds)
            try:
                expired = await expire_due_attempts(database.session_factory)
                if expired:
                    logger.info("worker.attempts_expired count=%s", expired)
                finalized = await finalize_pending_cancellations(database.session_factory)
                if finalized:
                    logger.info("worker.campaigns_cancelled count=%s", finalized)
                auto_expired = await expire_auto_campaigns(database.session_factory)
                if auto_expired:
                    logger.info("worker.auto_campaigns_expired count=%s", auto_expired)
                auto_created = await process_due_auto_work(
                    database.session_factory,
                    max_deferral_hours=settings.auto_deferral_max_age_hours,
                    lease_seconds=settings.auto_work_lease_seconds,
                )
                if auto_created:
                    logger.info("worker.auto_tasks_created count=%s", auto_created)
                deferred_expired = await expire_deferred_work(
                    database.session_factory,
                    max_deferral_hours=settings.auto_deferral_max_age_hours,
                )
                if deferred_expired:
                    logger.info("worker.auto_deferred_expired count=%s", deferred_expired)
                auto_swept = await sweep_auto_work(database.session_factory)
                if auto_swept:
                    logger.info("worker.auto_work_swept count=%s", auto_swept)
                cheques_expired = await expire_due_cheques(database.session_factory)
                if cheques_expired:
                    logger.info("worker.cheques_expired count=%s", cheques_expired)
                star_orders_expired = await expire_due_star_orders(database.session_factory)
                if star_orders_expired:
                    logger.info("worker.star_orders_expired count=%s", star_orders_expired)
                if bot is not None:
                    refunds_recovered = await recover_reserved_refunds(
                        database.session_factory, AiogramPaymentGateway(bot)
                    )
                    if refunds_recovered:
                        logger.info("worker.refunds_recovered count=%s", refunds_recovered)
                    refunds_resolved = await reconcile_due_refunds(
                        database.session_factory, AiogramPaymentGateway(bot)
                    )
                    if refunds_resolved:
                        logger.info("worker.refunds_reconciled count=%s", refunds_resolved)
                if sender is not None:
                    delivered = await process_due_notifications(database.session_factory, sender)
                    if delivered:
                        logger.info("worker.notifications_delivered count=%s", delivered)
            except Exception:
                # A job failure must not stop the loop or lose the heartbeat.
                logger.exception("worker.job_failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.worker_heartbeat_seconds,
                )
            except TimeoutError:
                continue
    finally:
        if bot is not None:
            await bot.session.close()
        await database.close()
        await redis_client.close()
        logger.info("worker.stopped")


async def run_worker(settings: Settings) -> None:
    stop_event = asyncio.Event()
    restore_handlers = install_stop_handlers(stop_event)
    try:
        await _run(settings, stop_event)
    finally:
        restore_handlers()
