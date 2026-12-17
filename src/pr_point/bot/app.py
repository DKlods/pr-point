"""Bot process assembly: bot, dispatcher, i18n middleware, startup, shutdown."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import TelegramObject
from aiogram.utils.i18n.middleware import I18nMiddleware

from pr_point.bot.handlers import setup_routers
from pr_point.bot.middlewares import UserContextMiddleware, UserLocaleI18nMiddleware
from pr_point.bot.polling import (
    PollingLockLostError,
    PollingSingletonError,
    acquire_polling_singleton,
    run_polling_runner,
)
from pr_point.core.health import HealthServer
from pr_point.core.i18n import i18n
from pr_point.core.locales import LocaleResolver, TelegramLocaleResolver
from pr_point.core.shutdown import install_stop_handlers
from pr_point.infrastructure.db import Database
from pr_point.infrastructure.payments import AiogramPaymentGateway, PaymentGateway
from pr_point.infrastructure.rate_limit import RateLimiter
from pr_point.infrastructure.redis import RedisClient
from pr_point.infrastructure.telegram import TelegramGateway

if TYPE_CHECKING:
    from pr_point.core.config import Settings

logger = logging.getLogger(__name__)


class BotAuthenticationError(RuntimeError):
    """Telegram rejected the bot token."""


class StartupDependencyError(RuntimeError):
    """PostgreSQL or Redis was not reachable at startup."""


class ResolverI18nMiddleware(I18nMiddleware):
    """Bind the locale chosen by a ``LocaleResolver`` for every update."""

    def __init__(self, resolver: LocaleResolver) -> None:
        super().__init__(i18n=i18n)
        self._resolver = resolver

    async def get_locale(
        self,
        event: TelegramObject,
        data: dict[str, object],
    ) -> str | None:
        return await self._resolver.resolve(event, data)


def build_bot(settings: Settings, token: str) -> Bot:
    """Create the bot with HTML parsing disabled for author content safety.

    Handlers must explicitly opt into HTML where the product allows it. Leaving
    the default parse mode unset prevents advertiser text from being treated
    as markup.
    """
    return Bot(
        token=token,
        default=DefaultBotProperties(parse_mode=None),
    )


def build_dispatcher(
    settings: Settings,
    *,
    session_factory=None,
    rate_limiter=None,
    telegram_gateway: TelegramGateway | None = None,
    payment_gateway: PaymentGateway | None = None,
) -> Dispatcher:
    """Create a dispatcher with storage, user resolution, localization, and routers.

    ``session_factory`` is optional so ``--check`` can validate imports and the
    localization wiring without touching PostgreSQL.
    """
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher["settings"] = settings
    dispatcher["rate_limiter"] = rate_limiter
    dispatcher["telegram_gateway"] = telegram_gateway
    dispatcher["payment_gateway"] = payment_gateway

    if session_factory is not None:
        dispatcher["session_factory"] = session_factory
        user_middleware = UserContextMiddleware(session_factory)
        dispatcher.message.outer_middleware(user_middleware)
        dispatcher.callback_query.outer_middleware(user_middleware)
        UserLocaleI18nMiddleware().setup(dispatcher)
    else:
        resolver = TelegramLocaleResolver(settings.default_locale)
        ResolverI18nMiddleware(resolver).setup(dispatcher)

    setup_routers(dispatcher)
    return dispatcher


async def run_bot(settings: Settings, token: str) -> None:
    """Run polling and the health server until SIGINT/SIGTERM."""
    database = Database(settings)
    redis_client = RedisClient(settings)
    health = HealthServer(settings, database, redis_client)
    bot = build_bot(settings, token)
    dispatcher = build_dispatcher(
        settings,
        session_factory=database.session_factory,
        rate_limiter=RateLimiter(redis_client.client),
        payment_gateway=AiogramPaymentGateway(bot),
    )
    stop_event = asyncio.Event()
    restore_handlers = install_stop_handlers(stop_event)
    polling: asyncio.Task[None] | None = None
    stopper: asyncio.Task[bool] | None = None
    lock_engine = None
    lock_connection = None

    try:
        try:
            await database.ping()
            await redis_client.ping()
        except Exception as exc:
            raise StartupDependencyError(
                "PostgreSQL or Redis is unreachable. Start the Compose services "
                "and check DATABASE_URL/REDIS_URL."
            ) from exc

        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError as exc:
            raise BotAuthenticationError(
                "Telegram rejected BOT_TOKEN. Verify the token from @BotFather."
            ) from exc
        except Exception as exc:
            raise StartupDependencyError(
                "Could not reach the Telegram Bot API. Check network access to api.telegram.org."
            ) from exc
        logger.info("bot.authenticated bot_id=%s username=%s", me.id, me.username)
        dispatcher["bot_username"] = me.username
        await redis_client.client.set(
            "pr_point:bot:identity",
            f"{me.id}",
            ex=settings.worker_heartbeat_ttl_seconds,
        )

        await health.start()
        try:
            lock_engine, lock_connection = await acquire_polling_singleton(
                settings.database_url.get_secret_value(), token
            )
        except PollingSingletonError as exc:
            raise StartupDependencyError(
                "Another bot process already polls this token. Refusing to start "
                "a second polling instance."
            ) from exc
        polling = asyncio.create_task(
            run_polling_runner(
                bot,
                dispatcher,
                settings,
                token=token,
                session_factory=database.session_factory,
                stop_event=stop_event,
                lock_engine=lock_engine,
                lock_connection=lock_connection,
            ),
            name="bot-polling",
        )
        stopper = asyncio.create_task(stop_event.wait(), name="bot-stop-signal")

        done, _ = await asyncio.wait(
            {polling, stopper},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stopper in done and not polling.done():
            logger.info("bot.shutdown_requested")
            stop_event.set()

        stopper.cancel()
        await asyncio.gather(stopper, return_exceptions=True)
        try:
            await polling
        except PollingLockLostError:
            logger.error("bot.polling_lock_lost stopping_without_reconnect")
            raise
    finally:
        restore_handlers()
        await health.stop()
        await bot.session.close()
        await database.close()
        await redis_client.close()
        logger.info("bot.stopped")
