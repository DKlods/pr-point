"""Advertiser screens, campaign wizard, list/detail, and lifecycle handlers."""

from __future__ import annotations

import secrets

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.campaigns import (
    CampaignDraft,
    CampaignError,
    CampaignService,
    parse_target,
)
from pr_point.application.earn import COUNTRY_CHOICES
from pr_point.bot.callbacks import (
    AdvertiseCallback,
    WizardCallback,
    is_valid_advertise,
    is_valid_wizard,
)
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.screens import (
    advertise_home_keyboard,
    campaign_detail_keyboard,
    campaign_list_keyboard,
    cancel_confirm_keyboard,
    preview_keyboard,
    render_advertise_home,
    render_campaign_detail,
    render_campaign_list,
    render_campaign_preview,
    render_cancel_confirm,
    render_task_type_selection,
    render_wizard_premium,
    render_wizard_text_prompt,
    task_type_keyboard,
    wizard_premium_keyboard,
    wizard_skip_keyboard,
    wizard_value_keyboard,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.domain.enums import TaskType
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

TEXT_STEPS = frozenset({"target", "instructions", "gross", "budget", "countries", "retention"})
STEP_ORDER: tuple[str, ...] = (
    "type",
    "target",
    "instructions",
    "gross",
    "budget",
    "premium",
    "countries",
    "retention",
    "preview",
)


class AdvertiseStates(StatesGroup):
    waiting_value = State()
    waiting_choice = State()


def _settings(settings: Settings | None) -> Settings:
    return settings or Settings(_env_file=None)


def _campaign_service(session: AsyncSession, settings: Settings | None = None) -> CampaignService:
    config = _settings(settings)
    return CampaignService(
        session,
        reaction_updates_enabled=config.reaction_updates_enabled,
        web_app_auto_enabled=(
            config.web_app_enabled
            and config.bot_token_value is not None
            and config.web_app_attestation_configured
        ),
    )


def _error_text(exc: CampaignError, locale: str) -> str:
    key = f"advertise.error.{exc.code}"
    text = translate(key, locale=locale)
    if text == key:
        return translate("advertise.error.unavailable", locale=locale)
    return text


def _next_step(step: str) -> str:
    index = STEP_ORDER.index(step)
    return STEP_ORDER[min(index + 1, len(STEP_ORDER) - 1)]


def _previous_step(step: str) -> str:
    index = STEP_ORDER.index(step)
    return STEP_ORDER[max(index - 1, 0)]


def _draft_from_data(data: dict, locale: str) -> CampaignDraft:
    return CampaignDraft(
        task_type=TaskType(data["task_type"]),
        target_raw=data["target_raw"],
        instructions=data["instructions"],
        content_locale=data.get("content_locale", locale),
        gross_cost_per_completion=int(data["gross"]),
        budget_total=int(data["budget"]),
        premium_only=bool(data.get("premium", False)),
        countries=tuple(data.get("countries", ())),
        retention_days=data.get("retention"),
    )


async def _render_step(
    step: str,
    data: dict,
    locale: str,
    settings: Settings | None = None,
) -> tuple[str, bool]:
    """Return ``(text, expects_text)`` for a wizard step."""
    task_type = data.get("task_type", "")
    if step == "type":
        return render_task_type_selection(locale), False
    if step == "premium":
        return render_wizard_premium(locale), False
    if step == "preview":
        preview = CampaignService(
            None,  # type: ignore[arg-type]
            reaction_updates_enabled=_settings(settings).reaction_updates_enabled,
            web_app_auto_enabled=_web_app_auto_enabled(settings),
        ).preview(_draft_from_data(data, locale))
        return render_campaign_preview(preview, locale), False
    if step in {"countries", "retention"}:
        return render_wizard_text_prompt(step, task_type, locale), True
    return render_wizard_text_prompt(step, task_type, locale), True


def _web_app_auto_enabled(settings: Settings | None) -> bool:
    config = _settings(settings)
    return (
        config.web_app_enabled
        and config.bot_token_value is not None
        and config.web_app_attestation_configured
    )


async def _send_step(
    message: Message,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
    settings: Settings | None = None,
) -> None:
    text, expects_text = await _render_step(step, data, locale, settings)
    keyboard = _step_keyboard(step, locale, message.from_user.id)
    await state.update_data(step=step)
    await state.set_state(
        AdvertiseStates.waiting_value if expects_text else AdvertiseStates.waiting_choice
    )
    await message.answer(text, reply_markup=keyboard)


def _step_keyboard(step: str, locale: str, telegram_id: int):
    if step == "type":
        return task_type_keyboard(locale, telegram_id)
    if step == "premium":
        return wizard_premium_keyboard(locale, telegram_id)
    if step == "preview":
        return preview_keyboard(locale, telegram_id)
    if step in {"countries", "retention"}:
        return wizard_skip_keyboard(locale, telegram_id)
    return wizard_value_keyboard(locale, telegram_id)


async def _edit_step(
    callback: CallbackQuery,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
    settings: Settings | None = None,
) -> None:
    text, expects_text = await _render_step(step, data, locale, settings)
    keyboard = _step_keyboard(step, locale, callback.from_user.id)
    await state.update_data(step=step)
    await state.set_state(
        AdvertiseStates.waiting_value if expects_text else AdvertiseStates.waiting_choice
    )
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=keyboard)


async def send_advertise_home(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    state: FSMContext | None = None,
    settings: Settings | None = None,
) -> None:
    if state is not None:
        await state.clear()
    await message.answer(
        render_advertise_home(locale),
        reply_markup=advertise_home_keyboard(locale, user.telegram_id),
    )


async def edit_advertise_home(
    callback: CallbackQuery,
    locale: str,
    state: FSMContext | None = None,
) -> None:
    if state is not None:
        await state.clear()
    if callback.message is not None:
        await callback.message.edit_text(
            render_advertise_home(locale),
            reply_markup=advertise_home_keyboard(locale, callback.from_user.id),
        )


async def _edit_campaign_list(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    page: int,
    settings: Settings | None = None,
) -> None:
    async with session_factory() as session:
        result = await _campaign_service(session, settings).list_campaigns(user.id, page=page)
    if callback.message is not None:
        await callback.message.edit_text(
            render_campaign_list(result, locale),
            reply_markup=campaign_list_keyboard(result, locale, callback.from_user.id),
        )


async def edit_campaign_list_screen(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    state: FSMContext | None = None,
    settings: Settings | None = None,
) -> None:
    if state is not None:
        await state.clear()
    await _edit_campaign_list(callback, user, session_factory, locale, 1, settings)


async def _load_detail(
    user,
    session_factory: async_sessionmaker[AsyncSession],
    campaign_id: int,
    settings: Settings | None = None,
):
    async with session_factory() as session:
        return await _campaign_service(session, settings).get_campaign(user.id, campaign_id)


async def _edit_campaign_detail(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    campaign_id: int,
    settings: Settings | None = None,
    *,
    prefix: str | None = None,
) -> None:
    detail = await _load_detail(user, session_factory, campaign_id, settings)
    text = render_campaign_detail(detail, locale)
    if prefix:
        text = prefix + "\n\n" + text
    if callback.message is not None:
        await callback.message.edit_text(
            text,
            reply_markup=campaign_detail_keyboard(detail, locale, callback.from_user.id),
        )


async def handle_advertise_callback(
    callback: CallbackQuery,
    callback_data: AdvertiseCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_advertise(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    action = callback_data.action
    if action == "home" or action == "back":
        await edit_advertise_home(callback, locale, state)
    elif action == "new":
        if state is None:
            await reject_callback(callback, locale)
            return
        await state.clear()
        await state.set_state(AdvertiseStates.waiting_choice)
        await state.update_data(
            step="type",
            creation_key=secrets.token_hex(16),
            content_locale=locale,
        )
        await _edit_step(
            callback,
            state,
            "type",
            await state.get_data(),
            locale,
            settings,
        )
    elif action == "list":
        await _edit_campaign_list(
            callback, user, session_factory, locale, callback_data.page, settings
        )
    elif action == "open":
        try:
            await _edit_campaign_detail(
                callback,
                user,
                session_factory,
                locale,
                callback_data.campaign_id,
                settings,
            )
        except CampaignError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
    elif action in {"pause", "resume"}:
        try:
            async with UnitOfWork(session_factory) as uow:
                service = _campaign_service(uow.session, settings)
                if action == "pause":
                    result = await service.pause(user.id, callback_data.campaign_id)
                else:
                    result = await service.resume(user.id, callback_data.campaign_id)
        except CampaignError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        notice = translate(
            f"advertise.{action}.done" if result.changed else f"advertise.{action}.unchanged",
            locale=locale,
        )
        await callback.answer(notice)
        await _edit_campaign_detail(
            callback,
            user,
            session_factory,
            locale,
            callback_data.campaign_id,
            settings,
            prefix=notice,
        )
        return
    elif action == "cancel":
        try:
            detail = await _load_detail(user, session_factory, callback_data.campaign_id, settings)
        except CampaignError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await callback.message.edit_text(
            render_cancel_confirm(detail, locale),
            reply_markup=cancel_confirm_keyboard(
                detail.summary.campaign_id, locale, callback.from_user.id
            ),
        )
    elif action == "cancel_confirm":
        try:
            async with UnitOfWork(session_factory) as uow:
                result = await _campaign_service(uow.session, settings).cancel(
                    user.id, callback_data.campaign_id
                )
        except CampaignError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        if result.pending:
            notice = translate("advertise.cancel.pending", locale=locale)
        else:
            notice = translate("advertise.cancel.done", locale=locale, amount=result.refunded)
        await callback.answer(notice)
        await _edit_campaign_detail(
            callback,
            user,
            session_factory,
            locale,
            callback_data.campaign_id,
            settings,
            prefix=notice,
        )
        return
    await callback.answer()


async def handle_wizard_callback(
    callback: CallbackQuery,
    callback_data: WizardCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or state is None
        or not is_valid_wizard(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    data = await state.get_data()
    step = data.get("step")
    if not step:
        await callback.answer(
            translate("advertise.error.unavailable", locale=locale), show_alert=True
        )
        return
    action = callback_data.action
    if action == "cancel":
        await edit_advertise_home(callback, locale, state)
        await callback.answer(translate("advertise.wizard.cancelled", locale=locale))
        return
    if action == "type":
        if step != "type":
            await callback.answer()
            return
        await state.update_data(task_type=callback_data.value, step="target")
        await _edit_step(callback, state, "target", await state.get_data(), locale, settings)
        await callback.answer()
        return
    if action == "premium":
        if step != "premium":
            await callback.answer()
            return
        await state.update_data(premium=callback_data.value == "yes")
        await _edit_step(callback, state, "countries", await state.get_data(), locale, settings)
        await callback.answer()
        return
    if action == "skip":
        if step == "countries":
            await state.update_data(countries=())
            await _edit_step(callback, state, "retention", await state.get_data(), locale, settings)
        elif step == "retention":
            await state.update_data(retention=None)
            await _edit_step(callback, state, "preview", await state.get_data(), locale, settings)
        await callback.answer()
        return
    if action == "back":
        if step == "type":
            await edit_advertise_home(callback, locale, state)
        else:
            previous = _previous_step(step)
            await _edit_step(callback, state, previous, data, locale, settings)
        await callback.answer()
        return
    if action == "confirm":
        if step != "preview":
            await callback.answer()
            return
        try:
            draft = _draft_from_data(data, locale)
            async with UnitOfWork(session_factory) as uow:
                campaign = await _campaign_service(uow.session, settings).create_and_fund(
                    user.id, draft, creation_key=data["creation_key"]
                )
                campaign_id = campaign.id
        except CampaignError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        except KeyError, ValueError:
            await callback.answer(
                translate("advertise.error.unavailable", locale=locale), show_alert=True
            )
            return
        await state.clear()
        await callback.answer(translate("advertise.created", locale=locale))
        await _edit_campaign_detail(
            callback,
            user,
            session_factory,
            locale,
            campaign_id,
            settings,
            prefix=translate("advertise.created", locale=locale),
        )
        return
    await callback.answer()


async def handle_wizard_text(
    message: Message,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
) -> None:
    if user is None or session_factory is None or state is None:
        return
    data = await state.get_data()
    step = data.get("step")
    if step not in TEXT_STEPS:
        return
    raw = (message.text or "").strip()
    try:
        if step == "target":
            parse_target(TaskType(data["task_type"]), raw)
            await state.update_data(target_raw=raw)
        elif step == "instructions":
            if not raw or len(raw) > 1000:
                raise CampaignError("invalid_instructions")
            await state.update_data(instructions=raw)
        elif step == "gross":
            value = int(raw)
            if not 1 <= value <= 1000:
                raise CampaignError("invalid_gross")
            await state.update_data(gross=value)
        elif step == "budget":
            value = int(raw)
            gross = int(data.get("gross", 0))
            if value < gross or value > 1_000_000 or gross <= 0 or value % gross != 0:
                raise CampaignError("invalid_budget")
            await state.update_data(budget=value)
        elif step == "countries":
            if raw.lower() in {"", "skip", "-"}:
                countries: tuple[str, ...] = ()
            else:
                parts = [part.strip().upper() for part in raw.replace(",", " ").split()]
                countries = tuple(dict.fromkeys(part for part in parts if part))
                if not countries or len(countries) > 20:
                    raise CampaignError("countries_invalid")
                if any(code not in COUNTRY_CHOICES for code in countries):
                    raise CampaignError("countries_invalid")
            await state.update_data(countries=countries)
        elif step == "retention":
            if raw.lower() in {"", "skip", "-"}:
                retention = None
            else:
                retention = int(raw)
                if not 1 <= retention <= 30:
                    raise CampaignError("retention_invalid")
            await state.update_data(retention=retention)
    except (CampaignError, ValueError) as exc:
        code = exc.code if isinstance(exc, CampaignError) else "invalid_number"
        await message.answer(_error_text(CampaignError(code), locale))
        return

    next_step = _next_step(step)
    await _send_step(message, state, next_step, await state.get_data(), locale, settings)
