"""/start registration, deep-link parsing, and the first screen."""

from __future__ import annotations

import logging

from aiogram.filters import CommandObject
from aiogram.types import Message
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.users import (
    StartPayload,
    TelegramIdentity,
    UserService,
    parse_start_payload,
)
from pr_point.bot.menu import build_main_menu
from pr_point.bot.screens import render_main_menu
from pr_point.core.i18n import translate
from pr_point.domain.enums import UserRole
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.telegram import AiogramTelegramGateway, TelegramGateway

logger = logging.getLogger(__name__)


def _payload(command: CommandObject | None, text: str | None) -> StartPayload:
    if command is not None:
        return parse_start_payload(command.args)
    if text is None:
        return StartPayload(kind="none")
    parts = text.split(maxsplit=1)
    return parse_start_payload(parts[1] if len(parts) == 2 else None)


async def handle_start(
    message: Message,
    command: CommandObject | None = None,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    settings=None,
    telegram_gateway: TelegramGateway | None = None,
    bot=None,
) -> None:
    if session_factory is None or message.from_user is None:
        return

    telegram_user = message.from_user
    payload = _payload(command, message.text)
    identity = TelegramIdentity(
        telegram_id=telegram_user.id,
        username=telegram_user.username,
        first_name=telegram_user.first_name,
        last_name=telegram_user.last_name,
        language_code=telegram_user.language_code,
        is_premium=bool(getattr(telegram_user, "is_premium", False)),
    )

    try:
        async with UnitOfWork(session_factory) as uow:
            user = await UserService(uow.session).register(identity, payload=payload)
    except SQLAlchemyError:
        logger.exception("start.registration_failed telegram_id=%s", telegram_user.id)
        await message.answer(translate("health.unavailable", locale=locale))
        return

    if (
        settings is not None
        and settings.mandatory_global_config_id is not None
        and user.role is not UserRole.ADMIN
    ):
        from pr_point.bot.handlers.mandatory import send_global_gate

        gateway = telegram_gateway
        if gateway is None and bot is not None:
            gateway = AiogramTelegramGateway(bot)
        try:
            blocked = await send_global_gate(
                message, user, session_factory, settings, user.locale, gateway
            )
        except Exception:
            logger.exception("start.mandatory_gate_failed telegram_id=%s", telegram_user.id)
            await message.answer(translate("health.unavailable", locale=user.locale))
            return
        if blocked:
            return

    await message.answer(
        render_main_menu(user.locale, user.first_name),
        reply_markup=build_main_menu(user.locale),
    )
    if payload.kind == "cheque":
        from pr_point.bot.handlers.cheques import send_claim_preview

        await send_claim_preview(
            message,
            user,
            payload.value or "",
            user.locale,
            session_factory,
            settings,
            key_version=payload.key_version,
        )
