"""Owner UI for connecting public channels and creating auto campaigns."""

from __future__ import annotations

import secrets

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    KeyboardButton,
    KeyboardButtonRequestChat,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.auto_campaigns import (
    AutoCampaignDraft,
    AutoCampaignError,
    AutoCampaignService,
)
from pr_point.application.auto_sources import AutoSourceError, AutoSourceService
from pr_point.application.campaigns import CampaignError
from pr_point.bot.callbacks import AutoCallback, is_valid_auto
from pr_point.bot.handlers.advertise import _edit_campaign_detail
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.screens import (
    AutoSourceRow,
    auto_home_keyboard,
    auto_preview_keyboard,
    auto_wizard_keyboard,
    render_auto_connect,
    render_auto_home,
    render_auto_preview,
    render_auto_wizard_text,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

AUTO_TEXT_STEPS = frozenset({"title", "budget", "gross", "preview"})


class AutoStates(StatesGroup):
    waiting_value = State()


def _error_text(code: str, locale: str) -> str:
    key = f"advertise.auto.error.{code}"
    text = translate(key, locale=locale)
    if text == key:
        return translate("advertise.auto.error.unavailable", locale=locale)
    return text


async def _load_rows(session: AsyncSession, owner_id: int) -> list[AutoSourceRow]:
    sources = await AutoSourceService(session).list_sources(owner_id)
    campaigns = AutoCampaignService(session)
    rows: list[AutoSourceRow] = []
    for source in sources:
        active = await campaigns.active_for_source(owner_id, source.connection_id)
        rows.append(
            AutoSourceRow(
                connection_id=source.connection_id,
                username=source.username,
                title=source.title,
                status=source.status.value,
                ingestion_enabled=source.ingestion_enabled,
                bot_is_member=source.bot_is_member,
                campaign_id=active.campaign_id if active is not None else None,
                campaign_status=active.status.value if active is not None else None,
                campaign_active=bool(active is not None and active.is_active),
            )
        )
    return rows


async def _edit_auto_home(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    state: FSMContext | None = None,
    *,
    prefix: str | None = None,
) -> None:
    if state is not None:
        await state.clear()
    async with session_factory() as session:
        rows = await _load_rows(session, user.id)
    text = render_auto_home(rows, locale)
    if prefix:
        text = prefix + "\n\n" + text
    if callback.message is not None:
        await callback.message.edit_text(
            text, reply_markup=auto_home_keyboard(rows, locale, callback.from_user.id)
        )


async def handle_auto_callback(
    callback: CallbackQuery,
    callback_data: AutoCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
    bot=None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_auto(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    action = callback_data.action
    if action in {"home", "back"}:
        await _edit_auto_home(callback, user, session_factory, locale, state)
    elif action == "connect":
        bot_id = getattr(bot, "id", None)
        if bot_id is None:
            await callback.answer(
                translate("advertise.auto.error.unavailable", locale=locale),
                show_alert=True,
            )
            return
        try:
            async with UnitOfWork(session_factory) as uow:
                request = await AutoSourceService(uow.session).create_request(
                    owner_id=user.id,
                    telegram_user_id=callback.from_user.id,
                    bot_id=int(bot_id),
                )
                request_id = request.request_id
        except AutoSourceError as exc:
            await callback.answer(_error_text(exc.code, locale), show_alert=True)
            return
        request_button = KeyboardButton(
            text=translate("advertise.auto.connect_button", locale=locale),
            request_chat=KeyboardButtonRequestChat(
                request_id=request_id,
                chat_is_channel=True,
                chat_is_created=True,
                bot_is_member=True,
                request_title=True,
                request_username=True,
            ),
        )
        await callback.message.answer(
            render_auto_connect(locale),
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[request_button]],
                resize_keyboard=True,
                one_time_keyboard=True,
            ),
        )
        await callback.answer()
        return
    elif action == "create":
        if state is None:
            await reject_callback(callback, locale)
            return
        async with session_factory() as session:
            try:
                source = await AutoSourceService(session).get_source(
                    user.id, callback_data.source_id
                )
            except AutoSourceError as exc:
                await callback.answer(_error_text(exc.code, locale), show_alert=True)
                return
        await state.clear()
        await state.set_state(AutoStates.waiting_value)
        await state.update_data(
            step="title",
            source_id=callback_data.source_id,
            source_username=source.username,
            creation_key=secrets.token_hex(16),
            budget=0,
            gross=0,
            title="",
            content_locale=locale,
        )
        await callback.message.edit_text(
            render_auto_wizard_text("title", locale),
            reply_markup=auto_wizard_keyboard(locale, callback.from_user.id),
        )
        await callback.answer()
        return
    elif action == "open":
        try:
            await _edit_campaign_detail(
                callback,
                user,
                session_factory,
                locale,
                callback_data.source_id,
                settings,
            )
        except CampaignError as exc:
            await callback.answer(_error_text(exc.code, locale), show_alert=True)
            return
    elif action == "confirm":
        if state is None:
            await reject_callback(callback, locale)
            return
        data = await state.get_data()
        if data.get("step") != "preview":
            await callback.answer()
            return
        draft = AutoCampaignDraft(
            title=str(data.get("title") or ""),
            budget_total=int(data.get("budget") or 0),
            gross_cost_per_completion=int(data.get("gross") or 0),
            instructions=str(data.get("title") or ""),
            content_locale=str(data.get("content_locale") or locale),
        )
        try:
            async with UnitOfWork(session_factory) as uow:
                campaign = await AutoCampaignService(uow.session).create_and_fund(
                    user.id,
                    int(data["source_id"]),
                    draft,
                    creation_key=str(data["creation_key"]),
                )
                campaign_id = campaign.id
        except (AutoCampaignError, CampaignError) as exc:
            await callback.answer(_error_text(exc.code, locale), show_alert=True)
            return
        await state.clear()
        notice = translate("advertise.auto.created", locale=locale, campaign_id=campaign_id)
        await callback.answer(notice)
        await _edit_campaign_detail(
            callback,
            user,
            session_factory,
            locale,
            campaign_id,
            settings,
            prefix=notice,
        )
        return
    await callback.answer()


async def handle_auto_text(
    message: Message,
    state: FSMContext,
    user=None,
    locale: str = "ru",
) -> None:
    if message.text is None:
        return
    data = await state.get_data()
    step = data.get("step")
    if step not in AUTO_TEXT_STEPS or user is None:
        return
    value = message.text.strip()
    if step == "title":
        if not value or len(value) > 128:
            await message.answer(
                render_auto_wizard_text("title_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id),
            )
            return
        await state.update_data(title=value, step="budget")
        await message.answer(
            render_auto_wizard_text("budget", locale),
            reply_markup=auto_wizard_keyboard(locale, message.from_user.id),
        )
        return
    if step in {"budget", "gross"}:
        try:
            amount = int(value)
        except ValueError:
            amount = 0
        if amount <= 0:
            await message.answer(
                render_auto_wizard_text("amount_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id),
            )
            return
        if step == "budget":
            await state.update_data(budget=amount, step="gross")
            await message.answer(
                render_auto_wizard_text("gross", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id),
            )
            return
        gross = amount
        budget = int(data.get("budget") or 0)
        if gross > budget:
            await message.answer(
                render_auto_wizard_text("amount_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id),
            )
            return
        await state.update_data(gross=gross, step="preview")
        await message.answer(
            render_auto_preview(
                username=str(data.get("source_username") or ""),
                title=str(data.get("title") or ""),
                budget_total=budget,
                gross_cost_per_completion=gross,
                locale=locale,
            ),
            reply_markup=auto_preview_keyboard(locale, message.from_user.id),
        )
