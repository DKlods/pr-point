"""Cheque creation wizard, creator management, and claim confirmation.

The handlers are intentionally thin: every financial rule lives in
:class:`pr_point.application.cheques.ChequeService`. Here we only parse input,
render screens, and translate stable error codes.
"""

from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.cheques import (
    ChequeClaimOutcome,
    ChequeDraft,
    ChequeError,
    ChequePreview,
    ChequeService,
    ChequeView,
)
from pr_point.bot.callbacks import (
    ChequeCallback,
    ChequeClaimCallback,
    ChequeWizardCallback,
    is_valid_cheque,
    is_valid_cheque_claim,
    is_valid_cheque_wizard,
    issued_now,
)
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.screens import (
    cheque_cancel_confirm_keyboard,
    cheque_claim_keyboard,
    cheque_created_keyboard,
    cheque_detail_keyboard,
    cheque_list_keyboard,
    cheque_preview_keyboard,
    cheque_result_keyboard,
    cheque_wizard_text_keyboard,
    cheques_home_keyboard,
    render_cheque_cancel_confirm,
    render_cheque_claim_already,
    render_cheque_claim_expired,
    render_cheque_claim_preview,
    render_cheque_claim_self,
    render_cheque_claim_success,
    render_cheque_created,
    render_cheque_detail,
    render_cheque_list,
    render_cheque_preview,
    render_cheque_wizard_activations,
    render_cheque_wizard_amount,
    render_cheques_home,
)
from pr_point.core.cheque_tokens import (
    ChequeTokenCodec,
    ChequeTokenError,
    generate_cheque_code,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.domain.policies import (
    MAX_CHEQUE_ACTIVATIONS,
    MAX_CHEQUE_TOTAL_POINTS,
    MIN_CHEQUE_POINTS,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import DisabledRateLimiter, RateLimitResult

TEXT_STEPS = frozenset({"amount", "activations"})


class ChequeStates(StatesGroup):
    waiting_value = State()
    waiting_choice = State()


def _settings(settings: Settings | None) -> Settings:
    return settings or Settings(_env_file=None)


def _codec(settings: Settings | None) -> ChequeTokenCodec | None:
    config = _settings(settings)
    material = config.cheque_key_material()
    if not material:
        return None
    try:
        return ChequeTokenCodec(
            keys=material,
            active_version=config.cheque_active_key_version,
        )
    except ChequeTokenError:
        return None


def _service(session: AsyncSession, settings: Settings | None) -> ChequeService:
    return ChequeService(session, codec=_codec(settings))


def _deep_link(bot_username: str | None, code: str | None, key_version: int = 0) -> str | None:
    if not bot_username or not code:
        return None
    # Version 0 keeps the original link format exactly. Newer versions add a
    # non-secret hint so a missing historical key is reported explicitly.
    payload = f"cheque_{code}" if key_version == 0 else f"cheque_{key_version}_{code}"
    return f"https://t.me/{bot_username}?start={payload}"


def _error_text(exc: ChequeError, locale: str) -> str:
    key = f"cheque.error.{exc.code.removeprefix('cheque_')}"
    text = translate(key, locale=locale)
    if text == key:
        return translate("cheque.error.unavailable", locale=locale)
    return text


def _limiter(rate_limiter):
    return rate_limiter if rate_limiter is not None else DisabledRateLimiter()


def _rate_text(result: RateLimitResult, locale: str, window: int) -> str:
    if result.unavailable:
        return translate("rate.unavailable", locale=locale)
    return translate("rate.limited", locale=locale, seconds=result.retry_after or window)


async def _guard_callback(
    callback: CallbackQuery,
    rate_limiter,
    *,
    scope: str,
    subject: int,
    limit: int,
    window: int,
    locale: str,
) -> bool:
    result = await _limiter(rate_limiter).check(
        scope=scope, subject=subject, limit=limit, window_seconds=window
    )
    if result.allowed:
        return True
    await callback.answer(_rate_text(result, locale, window), show_alert=True)
    return False


# ------------------------------------------------------------------- screens


async def send_cheques_home(
    message: Message,
    user,
    locale: str,
    state: FSMContext | None = None,
) -> None:
    if state is not None:
        await state.clear()
    await message.answer(
        render_cheques_home(locale),
        reply_markup=cheques_home_keyboard(locale, user.telegram_id),
    )


async def edit_cheques_home(
    callback: CallbackQuery, locale: str, state: FSMContext | None = None
) -> None:
    if state is not None:
        await state.clear()
    if callback.message is not None:
        await callback.message.edit_text(
            render_cheques_home(locale),
            reply_markup=cheques_home_keyboard(locale, callback.from_user.id),
        )


async def _preview_draft(
    session_factory: async_sessionmaker[AsyncSession],
    draft: ChequeDraft,
    settings: Settings | None,
) -> ChequePreview:
    async with session_factory() as session:
        return await _service(session, settings).preview(draft)


async def _render_wizard_step(
    step: str,
    data: dict,
    locale: str,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings | None,
) -> tuple[str, object, bool]:
    """Return ``(text, keyboard, expects_text)`` for one wizard step."""
    if step == "amount":
        return (
            render_cheque_wizard_amount(locale),
            cheque_wizard_text_keyboard(locale, data["telegram_id"]),
            True,
        )
    if step == "activations":
        return (
            render_cheque_wizard_activations(int(data["amount_total"]), locale),
            cheque_wizard_text_keyboard(locale, data["telegram_id"]),
            True,
        )
    draft = ChequeDraft(
        amount_total=int(data["amount_total"]),
        activation_limit=int(data["activation_limit"]),
    )
    preview = await _preview_draft(session_factory, draft, settings)
    return (
        render_cheque_preview(preview, draft.amount_total, draft.activation_limit, locale),
        cheque_preview_keyboard(locale, data["telegram_id"]),
        False,
    )


async def _send_wizard_step(
    message: Message,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings | None,
) -> None:
    text, keyboard, expects_text = await _render_wizard_step(
        step, data, locale, session_factory, settings
    )
    await state.update_data(step=step)
    await state.set_state(
        ChequeStates.waiting_value if expects_text else ChequeStates.waiting_choice
    )
    await message.answer(text, reply_markup=keyboard)


async def _edit_wizard_step(
    callback: CallbackQuery,
    state: FSMContext,
    step: str,
    data: dict,
    locale: str,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings | None,
) -> None:
    text, keyboard, expects_text = await _render_wizard_step(
        step, data, locale, session_factory, settings
    )
    await state.update_data(step=step)
    await state.set_state(
        ChequeStates.waiting_value if expects_text else ChequeStates.waiting_choice
    )
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=keyboard)


async def _load_view(
    user,
    session_factory: async_sessionmaker[AsyncSession],
    cheque_id: int,
    settings: Settings | None,
) -> ChequeView:
    async with session_factory() as session:
        return await _service(session, settings).get_creator_cheque(user.id, cheque_id)


async def _edit_list(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    page: int,
    settings: Settings | None,
) -> None:
    async with session_factory() as session:
        result = await _service(session, settings).list_creator_cheques_page(user.id, page=page)
    if callback.message is not None:
        await callback.message.edit_text(
            render_cheque_list(result, locale),
            reply_markup=cheque_list_keyboard(result, locale, callback.from_user.id),
        )


async def _edit_detail(
    callback: CallbackQuery,
    view: ChequeView,
    locale: str,
    *,
    page: int,
    bot_username: str | None = None,
    prefix: str | None = None,
) -> None:
    text = render_cheque_detail(
        view,
        deep_link=_deep_link(bot_username, view.code, view.key_version),
        locale=locale,
    )
    if prefix:
        text = prefix + "\n\n" + text
    if callback.message is not None:
        await callback.message.edit_text(
            text,
            reply_markup=cheque_detail_keyboard(view, locale, callback.from_user.id, page=page),
        )


# ------------------------------------------------------------------ creation


async def handle_cheque_callback(
    callback: CallbackQuery,
    callback_data: ChequeCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
    rate_limiter=None,
    bot_username: str | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_cheque(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    config = _settings(settings)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="callback",
        subject=callback.from_user.id,
        limit=config.rate_limit_callback_per_minute,
        window=60,
        locale=locale,
    ):
        return

    action = callback_data.action
    if action in {"home", "back"}:
        await edit_cheques_home(callback, locale, state)
    elif action == "new":
        if state is None:
            await reject_callback(callback, locale)
            return
        codec = _codec(settings)
        if codec is None:
            await callback.answer(
                translate("cheque.error.unavailable", locale=locale), show_alert=True
            )
            return
        await state.clear()
        # The code doubles as the creation idempotency key: a duplicate confirm
        # reuses the same digest and returns the already-funded cheque. FSM data
        # lives in Redis, so keep the bearer code sealed rather than plaintext.
        code = generate_cheque_code()
        await state.update_data(
            code_sealed=codec.seal_for_state(code),
            step="amount",
            telegram_id=callback.from_user.id,
        )
        await _edit_wizard_step(
            callback,
            state,
            "amount",
            await state.get_data(),
            locale,
            session_factory,
            settings,
        )
    elif action == "list":
        await _edit_list(callback, user, session_factory, locale, callback_data.page, settings)
    elif action == "open":
        try:
            view = await _load_view(user, session_factory, callback_data.cheque_id, settings)
        except ChequeError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await _edit_detail(
            callback, view, locale, page=callback_data.page, bot_username=bot_username
        )
    elif action == "cancel":
        try:
            view = await _load_view(user, session_factory, callback_data.cheque_id, settings)
        except ChequeError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        if callback.message is not None:
            await callback.message.edit_text(
                render_cheque_cancel_confirm(view, locale),
                reply_markup=cheque_cancel_confirm_keyboard(
                    view.cheque_id,
                    locale,
                    callback.from_user.id,
                    page=callback_data.page,
                ),
            )
    elif action == "cancel_confirm":
        try:
            async with UnitOfWork(session_factory) as uow:
                outcome = await _service(uow.session, settings).cancel(
                    user.id, callback_data.cheque_id
                )
        except ChequeError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        if outcome.duplicate:
            notice = translate("cheque.cancel.already", locale=locale)
        elif outcome.expired:
            notice = translate("cheque.cancel.expired", locale=locale, amount=outcome.refunded)
        else:
            notice = translate("cheque.cancel.done", locale=locale, amount=outcome.refunded)
        await callback.answer(notice)
        try:
            view = await _load_view(user, session_factory, callback_data.cheque_id, settings)
        except ChequeError as exc:
            await callback.message.edit_text(
                _error_text(exc, locale),
                reply_markup=cheque_result_keyboard(locale, callback.from_user.id),
            )
            return
        await _edit_detail(
            callback,
            view,
            locale,
            page=callback_data.page,
            bot_username=bot_username,
            prefix=notice,
        )
        return
    await callback.answer()


async def handle_cheque_wizard_callback(
    callback: CallbackQuery,
    callback_data: ChequeWizardCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    state: FSMContext | None = None,
    settings: Settings | None = None,
    rate_limiter=None,
    bot_username: str | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or state is None
        or not is_valid_cheque_wizard(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    config = _settings(settings)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="callback",
        subject=callback.from_user.id,
        limit=config.rate_limit_callback_per_minute,
        window=60,
        locale=locale,
    ):
        return

    data = await state.get_data()
    step = data.get("step")
    action = callback_data.action
    if action == "cancel":
        await edit_cheques_home(callback, locale, state)
        await callback.answer(translate("cheque.wizard.cancelled", locale=locale))
        return
    if not step:
        await callback.answer(translate("cheque.error.unavailable", locale=locale), show_alert=True)
        return
    if action == "back":
        if step == "amount":
            await edit_cheques_home(callback, locale, state)
        elif step == "activations":
            await state.update_data(step="amount")
            await _edit_wizard_step(
                callback,
                state,
                "amount",
                await state.get_data(),
                locale,
                session_factory,
                settings,
            )
        else:
            await state.update_data(step="activations")
            await _edit_wizard_step(
                callback,
                state,
                "activations",
                await state.get_data(),
                locale,
                session_factory,
                settings,
            )
        await callback.answer()
        return
    if action == "confirm":
        if step != "preview":
            await callback.answer()
            return
        codec = _codec(settings)
        if codec is None:
            await callback.answer(
                translate("cheque.error.unavailable", locale=locale), show_alert=True
            )
            return
        try:
            draft = ChequeDraft(
                amount_total=int(data["amount_total"]),
                activation_limit=int(data["activation_limit"]),
            )
            sealed = data.get("code_sealed")
            if not isinstance(sealed, str):
                raise ValueError("missing sealed cheque code")
            code_for_create, code_key_version = codec.unseal_state(sealed)
        except KeyError, TypeError, ValueError, ChequeTokenError:
            await callback.answer(
                translate("cheque.error.unavailable", locale=locale), show_alert=True
            )
            return
        try:
            async with UnitOfWork(session_factory) as uow:
                service = ChequeService(uow.session, codec=codec)
                created = await service.create_cheque(
                    user.id,
                    draft,
                    code=code_for_create,
                    key_version=code_key_version,
                )
                view = await service.get_creator_cheque(user.id, created.cheque.id)
                code = created.code
        except ChequeError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await state.clear()
        notice = translate("cheque.created.done", locale=locale)
        await callback.answer(notice)
        if callback.message is not None:
            await callback.message.edit_text(
                render_cheque_created(
                    view,
                    code=code,
                    deep_link=_deep_link(bot_username, code, view.key_version),
                    locale=locale,
                ),
                reply_markup=cheque_created_keyboard(view.cheque_id, locale, callback.from_user.id),
            )
        return
    await callback.answer()


async def handle_cheque_wizard_text(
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
        value = int(raw)
    except ValueError:
        await message.answer(
            translate("cheque.error.invalid_number", locale=locale),
            reply_markup=cheque_wizard_text_keyboard(locale, message.from_user.id),
        )
        return

    if step == "amount":
        if not MIN_CHEQUE_POINTS <= value <= MAX_CHEQUE_TOTAL_POINTS:
            await message.answer(
                translate("cheque.error.invalid_amount", locale=locale),
                reply_markup=cheque_wizard_text_keyboard(locale, message.from_user.id),
            )
            return
        await state.update_data(amount_total=value)
        next_step = "activations"
    else:
        amount_total = int(data.get("amount_total", 0))
        if not 1 <= value <= MAX_CHEQUE_ACTIVATIONS:
            await message.answer(
                translate("cheque.error.invalid_activations", locale=locale),
                reply_markup=cheque_wizard_text_keyboard(locale, message.from_user.id),
            )
            return
        if amount_total % value != 0:
            await message.answer(
                translate("cheque.error.amount_not_divisible", locale=locale),
                reply_markup=cheque_wizard_text_keyboard(locale, message.from_user.id),
            )
            return
        await state.update_data(activation_limit=value)
        next_step = "preview"

    await _send_wizard_step(
        message,
        state,
        next_step,
        await state.get_data(),
        locale,
        session_factory,
        settings,
    )


# --------------------------------------------------------------------- claim


async def send_claim_preview(
    message: Message,
    user,
    code: str,
    locale: str,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings | None,
    *,
    key_version: int | None = None,
) -> None:
    codec = _codec(settings)
    if codec is None:
        await message.answer(translate("cheque.error.unavailable", locale=locale))
        return
    try:
        async with session_factory() as session:
            view = await ChequeService(session, codec=codec).lookup_by_code(
                code, key_version=key_version
            )
    except ChequeError as exc:
        await message.answer(_error_text(exc, locale))
        return

    if user.id == view.creator_id:
        # Defensive: creator is also rejected by the service.
        await message.answer(
            render_cheque_claim_preview(view, locale) + "\n\n" + render_cheque_claim_self(locale)
        )
        return

    if view.status.value not in {"active", "partially_claimed"}:
        await message.answer(
            render_cheque_claim_preview(view, locale)
            + "\n\n"
            + translate(f"cheque.claim.status.{view.status.value}", locale=locale)
        )
        return

    issued = issued_now()
    token = codec.claim_token(cheque_id=view.cheque_id, user_id=user.id, issued=issued)
    await message.answer(
        render_cheque_claim_preview(view, locale),
        reply_markup=cheque_claim_keyboard(
            view.cheque_id, token, locale, message.from_user.id, issued=issued
        ),
    )


async def handle_cheque_claim(
    callback: CallbackQuery,
    callback_data: ChequeClaimCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    settings: Settings | None = None,
    rate_limiter=None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_cheque_claim(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    codec = _codec(settings)
    if codec is None:
        await callback.answer(translate("cheque.error.unavailable", locale=locale), show_alert=True)
        return
    if not codec.valid_claim_token(
        callback_data.token,
        cheque_id=callback_data.cheque_id,
        user_id=user.id,
        issued=callback_data.issued,
    ):
        await reject_callback(callback, locale)
        return
    config = _settings(settings)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="cheque_claim",
        subject=callback.from_user.id,
        limit=config.rate_limit_cheque_claim_per_minute,
        window=60,
        locale=locale,
    ):
        return

    try:
        async with UnitOfWork(session_factory) as uow:
            outcome: ChequeClaimOutcome = await ChequeService(uow.session, codec=codec).claim_by_id(
                callback_data.cheque_id, user_id=user.id
            )
    except ChequeError as exc:
        await callback.answer(_error_text(exc, locale), show_alert=True)
        return

    if outcome.expired:
        text = render_cheque_claim_expired(locale)
    elif outcome.already_claimed:
        text = render_cheque_claim_already(outcome, locale)
    else:
        text = render_cheque_claim_success(outcome, locale)
    if callback.message is not None:
        await callback.message.edit_text(
            text,
            reply_markup=cheque_result_keyboard(locale, callback.from_user.id),
        )
    await callback.answer()
