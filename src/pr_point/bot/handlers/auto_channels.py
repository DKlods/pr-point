"""Owner UI for connecting public channels and creating auto campaigns."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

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
from pr_point.application.auto_sources import (
    AutoSourceError,
    AutoSourceService,
    source_view_username_is_safe,
)
from pr_point.application.campaigns import CampaignError
from pr_point.application.earn import COUNTRY_CHOICES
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
    render_auto_premium_prompt,
    render_auto_preview,
    render_auto_wizard_text,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.domain.enums import AutoSourceStatus
from pr_point.domain.policies import MAX_CAMPAIGN_COUNTRIES
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

AUTO_STEP_ORDER: tuple[str, ...] = (
    "title",
    "budget",
    "gross",
    "expiry",
    "premium",
    "countries",
    "preview",
)
AUTO_TEXT_STEPS = frozenset({"title", "budget", "gross", "expiry", "countries"})
AUTO_MAX_EXPIRY_DAYS = 365


class AutoStates(StatesGroup):
    waiting_value = State()


def _next_auto_step(step: str) -> str:
    index = AUTO_STEP_ORDER.index(step)
    return AUTO_STEP_ORDER[min(index + 1, len(AUTO_STEP_ORDER) - 1)]


def _previous_auto_step(step: str) -> str | None:
    index = AUTO_STEP_ORDER.index(step)
    return AUTO_STEP_ORDER[index - 1] if index > 0 else None


def _error_text(code: str, locale: str) -> str:
    base = code.split(":", 1)[0]
    key = f"advertise.auto.error.{base}"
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
                username_safe=source_view_username_is_safe(source),
                username_stale=source.username_stale,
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


def _render_step(
    step: str,
    data: dict,
    locale: str,
    telegram_id: int,
):
    if step == "preview":
        return (
            render_auto_preview(
                username=str(data.get("source_username") or ""),
                title=str(data.get("title") or ""),
                budget_total=int(data.get("budget") or 0),
                gross_cost_per_completion=int(data.get("gross") or 0),
                locale=locale,
                expiry_days=data.get("expiry_days"),
                countries=tuple(data.get("countries") or ()),
                premium_only=bool(data.get("premium_only", False)),
            ),
            auto_preview_keyboard(locale, telegram_id),
        )
    if step == "premium":
        return (
            render_auto_premium_prompt(locale),
            auto_wizard_keyboard(locale, telegram_id, step="premium"),
        )
    return (
        render_auto_wizard_text(step, locale),
        auto_wizard_keyboard(locale, telegram_id, step=step),
    )


async def _send_step(
    message: Message,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
) -> None:
    text, keyboard = _render_step(step, data, locale, message.from_user.id)
    await state.update_data(step=step)
    await message.answer(text, reply_markup=keyboard)


async def _edit_step(
    callback: CallbackQuery,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
) -> None:
    text, keyboard = _render_step(step, data, locale, callback.from_user.id)
    await state.update_data(step=step)
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=keyboard)


def _parse_countries(value: str) -> tuple[str, ...]:
    raw = value.strip()
    if raw.lower() in {"", "skip", "-"}:
        return ()
    parts = [part.strip().upper() for part in raw.replace(",", " ").split()]
    countries = tuple(dict.fromkeys(part for part in parts if part))
    if not countries or len(countries) > MAX_CAMPAIGN_COUNTRIES:
        raise ValueError("countries_invalid")
    if any(code not in COUNTRY_CHOICES for code in countries):
        raise ValueError("countries_invalid")
    return countries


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
        if source.username_stale or not source_view_username_is_safe(source):
            await callback.answer(_error_text("source_username_stale", locale), show_alert=True)
            return
        if source.status is not AutoSourceStatus.ACTIVE:
            await callback.answer(_error_text("source_not_active", locale), show_alert=True)
            return
        if not source.ingestion_enabled or not source.bot_is_member:
            await callback.answer(_error_text("source_unavailable", locale), show_alert=True)
            return
        data = {
            "step": "title",
            "source_id": callback_data.source_id,
            "source_username": source.username,
            "creation_key": secrets.token_hex(16),
            "budget": 0,
            "gross": 0,
            "title": "",
            "expiry_days": None,
            "premium_only": False,
            "countries": (),
            "content_locale": locale,
        }
        await state.clear()
        await state.set_state(AutoStates.waiting_value)
        await state.update_data(**data)
        await _edit_step(callback, state, "title", data, locale)
        await callback.answer()
        return
    elif action == "premium":
        if state is None:
            await reject_callback(callback, locale)
            return
        data = await state.get_data()
        if data.get("step") != "premium":
            await callback.answer()
            return
        if callback_data.value not in {"yes", "no"}:
            await reject_callback(callback, locale)
            return
        data["premium_only"] = callback_data.value == "yes"
        await state.update_data(premium_only=data["premium_only"])
        next_step = _next_auto_step("premium")
        await _edit_step(callback, state, next_step, data, locale)
        await callback.answer()
        return
    elif action == "skip":
        if state is None:
            await reject_callback(callback, locale)
            return
        data = await state.get_data()
        step = data.get("step")
        if step == "expiry":
            data["expiry_days"] = None
            await state.update_data(expiry_days=None)
            next_step = _next_auto_step("expiry")
            await _edit_step(callback, state, next_step, data, locale)
        elif step == "countries":
            data["countries"] = ()
            await state.update_data(countries=())
            next_step = _next_auto_step("countries")
            await _edit_step(callback, state, next_step, data, locale)
        await callback.answer()
        return
    elif action == "wizard_back":
        if state is None:
            await reject_callback(callback, locale)
            return
        data = await state.get_data()
        step = data.get("step")
        if not step:
            await callback.answer()
            return
        previous = _previous_auto_step(step)
        if previous is None:
            await callback.answer()
            return
        await _edit_step(callback, state, previous, data, locale)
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
        expiry_days = data.get("expiry_days")
        expires_at = (
            datetime.now(UTC) + timedelta(days=int(expiry_days))
            if expiry_days is not None
            else None
        )
        draft = AutoCampaignDraft(
            title=str(data.get("title") or ""),
            budget_total=int(data.get("budget") or 0),
            gross_cost_per_completion=int(data.get("gross") or 0),
            instructions=str(data.get("title") or ""),
            content_locale=str(data.get("content_locale") or locale),
            premium_only=bool(data.get("premium_only", False)),
            countries=tuple(data.get("countries") or ()),
            expires_at=expires_at,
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
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id, step=step),
            )
            return
        data["title"] = value
        await state.update_data(title=value)
        await _send_step(message, state, "budget", data, locale)
        return
    if step == "budget":
        try:
            amount = int(value)
        except ValueError:
            amount = 0
        if amount <= 0:
            await message.answer(
                render_auto_wizard_text("amount_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id, step=step),
            )
            return
        data["budget"] = amount
        await state.update_data(budget=amount)
        await _send_step(message, state, "gross", data, locale)
        return
    if step == "gross":
        try:
            amount = int(value)
        except ValueError:
            amount = 0
        budget = int(data.get("budget") or 0)
        if amount <= 0 or amount > budget:
            await message.answer(
                render_auto_wizard_text("amount_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id, step=step),
            )
            return
        data["gross"] = amount
        await state.update_data(gross=amount)
        await _send_step(message, state, "expiry", data, locale)
        return
    if step == "expiry":
        if value.lower() in {"", "skip", "-"}:
            expiry_days = None
        else:
            try:
                expiry_days = int(value)
            except ValueError:
                expiry_days = 0
            if not 1 <= expiry_days <= AUTO_MAX_EXPIRY_DAYS:
                await message.answer(
                    render_auto_wizard_text("expiry_invalid", locale),
                    reply_markup=auto_wizard_keyboard(locale, message.from_user.id, step=step),
                )
                return
        data["expiry_days"] = expiry_days
        await state.update_data(expiry_days=expiry_days)
        await _send_step(message, state, "premium", data, locale)
        return
    if step == "countries":
        try:
            countries = _parse_countries(value)
        except ValueError:
            await message.answer(
                render_auto_wizard_text("countries_invalid", locale),
                reply_markup=auto_wizard_keyboard(locale, message.from_user.id, step=step),
            )
            return
        data["countries"] = countries
        await state.update_data(countries=countries)
        await _send_step(message, state, "preview", data, locale)
        return
