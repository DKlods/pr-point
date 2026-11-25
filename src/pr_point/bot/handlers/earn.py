"""Earn screens, explicit Start, membership checks, hide, and report handlers."""

from __future__ import annotations

import contextlib
import time
from datetime import UTC, datetime

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message, Update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_point.application.chat_access import BotAccessUpdate, handle_bot_access_change
from pr_point.application.clock import DatabaseClock
from pr_point.application.earn import (
    AlreadyActiveError,
    AttemptContext,
    EarnError,
    EarnService,
)
from pr_point.application.settlement import SettlementError, SettlementService
from pr_point.application.verification import (
    VerificationOutcome,
    VerificationStatus,
    verifier_for,
)
from pr_point.application.view_post import ViewNotReadyError, ViewPostService
from pr_point.bot.callbacks import (
    CountrySelectCallback,
    EarnPageCallback,
    ReportReasonCallback,
    ReportSkipCallback,
    TaskActionCallback,
    ViewConfirmCallback,
    is_valid_country,
    is_valid_earn_page,
    is_valid_report_reason,
    is_valid_report_skip,
    is_valid_task_action,
    is_valid_view_confirm,
)
from pr_point.bot.handlers.common import reject_callback
from pr_point.bot.menu import build_main_menu
from pr_point.bot.screens import (
    country_keyboard,
    earn_home_keyboard,
    earn_page_keyboard,
    render_country,
    render_earn_home,
    render_earn_page,
    render_report_comment,
    render_report_reasons,
    render_report_submitted,
    render_task_card,
    report_comment_keyboard,
    report_reasons_keyboard,
    task_keyboard,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.domain.enums import AttemptStatus
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.unit_of_work import UnitOfWork
from pr_point.infrastructure.rate_limit import DisabledRateLimiter, RateLimitResult
from pr_point.infrastructure.telegram import AiogramTelegramGateway, TelegramGateway


class EarnStates(StatesGroup):
    waiting_report_comment = State()


def _settings(settings: Settings | None) -> Settings:
    return settings or Settings(_env_file=None)


def _limiter(rate_limiter):
    return rate_limiter if rate_limiter is not None else DisabledRateLimiter()


def _gateway(gateway: TelegramGateway | None, bot) -> TelegramGateway | None:
    if gateway is not None:
        return gateway
    if bot is not None:
        return AiogramTelegramGateway(bot)
    return None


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


async def _guard_message(
    message: Message,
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
    await message.answer(_rate_text(result, locale, window))
    return False


def _error_text(exc: EarnError | SettlementError, locale: str) -> str:
    code = getattr(exc, "code", "unavailable")
    key = f"earn.error.{code}"
    text = translate(key, locale=locale)
    if text == key:
        return translate("earn.error.unavailable", locale=locale)
    return text


async def _load_home(
    session_factory: async_sessionmaker[AsyncSession],
    user_id: int,
    settings: Settings | None = None,
) -> tuple[int, int, int, str | None]:
    config = _settings(settings)
    async with session_factory() as session:
        counts = await EarnService(
            session,
            view_confirm_delay_seconds=config.view_post_confirm_delay_seconds,
            view_confirm_secret=config.view_confirm_secret_value,
        ).counts(user_id)
        user = await session.get(User, user_id)
        country = user.country_code if user is not None else None
    return counts.channel, counts.group, counts.view_post, country


async def send_earn_home(
    message: Message,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    settings: Settings | None = None,
) -> None:
    channel, group, view_post, country = await _load_home(session_factory, user.id, settings)
    await message.answer(
        render_earn_home(locale, channel, group, country, view_post),
        reply_markup=earn_home_keyboard(locale, user.telegram_id, channel, group, view_post),
    )


async def edit_earn_home(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    settings: Settings | None = None,
) -> None:
    channel, group, view_post, country = await _load_home(session_factory, user.id, settings)
    if callback.message is None:
        return
    await callback.message.edit_text(
        render_earn_home(locale, channel, group, country, view_post),
        reply_markup=earn_home_keyboard(locale, callback.from_user.id, channel, group, view_post),
    )


def _earn_service(session: AsyncSession, settings: Settings | None = None) -> EarnService:
    config = _settings(settings)
    return EarnService(
        session,
        view_confirm_delay_seconds=config.view_post_confirm_delay_seconds,
        view_confirm_secret=config.view_confirm_secret_value,
    )


async def _render_page(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    category: str,
    page: int,
    settings: Settings | None = None,
) -> None:
    async with session_factory() as session:
        result = await _earn_service(session, settings).list_page(user.id, category, page=page)
    if callback.message is None:
        return
    await callback.message.edit_text(
        render_earn_page(result, locale),
        reply_markup=earn_page_keyboard(result, locale, callback.from_user.id),
    )


async def _show_card(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    task_id: int,
    page: int,
    settings: Settings | None = None,
) -> None:
    async with session_factory() as session:
        card = await _earn_service(session, settings).get_card(user.id, task_id)
        # Issue callbacks from the same authoritative clock that later
        # validates them, so host-clock drift cannot shorten or widen the
        # freshness window.
        issued = int((await DatabaseClock().now(session)).timestamp())
    if callback.message is None:
        return
    await callback.message.edit_text(
        render_task_card(card, locale),
        reply_markup=task_keyboard(
            card,
            locale,
            callback.from_user.id,
            page=page,
            view_confirm_secret=_settings(settings).view_confirm_secret_value,
            issued=issued,
        ),
    )


def _temporary_text(outcome: VerificationOutcome, locale: str) -> str:
    if outcome.status is VerificationStatus.RATE_LIMITED:
        return translate(
            "earn.verify.rate_limited",
            locale=locale,
            seconds=outcome.retry_after or 60,
        )
    return translate("earn.verify.temporary", locale=locale)


async def _pause_target(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    context: AttemptContext,
    member_status: str,
) -> None:
    update = BotAccessUpdate(
        chat_id=context.chat_id,
        chat_type="group" if context.category == "group" else "channel",
        title=context.title,
        member_status=member_status,
        update_id=int(time.time()),
        occurred_at=datetime.now(UTC),
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, update)


async def _answer_access_problem(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
    context: AttemptContext,
    outcome: VerificationOutcome,
    locale: str,
) -> None:
    member_status = outcome.member_status or "member"
    if outcome.status is VerificationStatus.CHAT_NOT_FOUND:
        member_status = "left"
    elif outcome.status is VerificationStatus.BOT_REMOVED:
        member_status = "kicked"
    await _pause_target(session_factory, context=context, member_status=member_status)
    await callback.answer(translate("earn.verify.access_lost", locale=locale), show_alert=True)


async def handle_earn_page(
    callback: CallbackQuery,
    callback_data: EarnPageCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_earn_page(callback_data, callback.from_user.id)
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
    await _render_page(
        callback,
        user,
        session_factory,
        locale,
        callback_data.category,
        callback_data.page,
        config,
    )
    await callback.answer()


async def _start_attempt(
    callback: CallbackQuery,
    callback_data: TaskActionCallback,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    rate_limiter,
    settings: Settings,
    gateway: TelegramGateway | None,
    bot,
) -> None:
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="start",
        subject=callback.from_user.id,
        limit=settings.rate_limit_start_per_minute,
        window=60,
        locale=locale,
    ):
        return
    async with session_factory() as session:
        try:
            context = await _earn_service(session, settings).preflight(
                user.id, callback_data.task_id
            )
        except AlreadyActiveError:
            await _show_card(
                callback,
                user,
                session_factory,
                locale,
                callback_data.task_id,
                callback_data.page,
                settings,
            )
            await callback.answer(
                translate("earn.start.already_active", locale=locale), show_alert=True
            )
            return
        except EarnError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return

    preflight_member_status = None
    if context.category != "view_post":
        client = _gateway(gateway, bot)
        if client is None:
            await callback.answer(
                translate("earn.verify.temporary", locale=locale), show_alert=True
            )
            return
        if context.chat_id is None:
            await callback.answer(
                translate("earn.error.unavailable", locale=locale), show_alert=True
            )
            return
        verifier = verifier_for(context.task_type, client)
        _, target_outcome = await verifier.resolve_target(context.chat_id, context.category)
        if target_outcome.temporary:
            await callback.answer(_temporary_text(target_outcome, locale), show_alert=True)
            return
        if not target_outcome.passed:
            if target_outcome.access_problem:
                await _answer_access_problem(
                    callback, session_factory, context, target_outcome, locale
                )
            else:
                await callback.answer(
                    translate("earn.error.unavailable", locale=locale), show_alert=True
                )
            return
        access = await verifier.verify_bot_access(context.chat_id)
        if access.temporary:
            await callback.answer(_temporary_text(access, locale), show_alert=True)
            return
        if not access.passed:
            if access.access_problem:
                await _answer_access_problem(callback, session_factory, context, access, locale)
            else:
                await callback.answer(
                    translate("earn.error.unavailable", locale=locale), show_alert=True
                )
            return
        membership = await verifier.verify_membership(context.chat_id, user.telegram_id)
        if membership.passed:
            await callback.answer(
                translate("earn.error.already_subscribed", locale=locale), show_alert=True
            )
            return
        if membership.access_problem:
            await _answer_access_problem(callback, session_factory, context, membership, locale)
            return
        if membership.temporary:
            await callback.answer(_temporary_text(membership, locale), show_alert=True)
            return
        if membership.status in {
            VerificationStatus.INVALID_REQUEST,
            VerificationStatus.PERMANENT_FAILURE,
        }:
            await callback.answer(
                translate("earn.error.unavailable", locale=locale), show_alert=True
            )
            return
        preflight_member_status = membership.member_status

    try:
        async with UnitOfWork(session_factory) as uow:
            result = await _earn_service(uow.session, settings).create_attempt(
                user.id,
                callback_data.task_id,
                ttl_minutes=settings.task_attempt_ttl_minutes,
                preflight_member_status=preflight_member_status,
            )
    except EarnError as exc:
        await callback.answer(_error_text(exc, locale), show_alert=True)
        return
    await _show_card(
        callback,
        user,
        session_factory,
        locale,
        callback_data.task_id,
        callback_data.page,
        settings,
    )
    if result.already_active:
        text = translate("earn.start.already_active", locale=locale)
    elif context.category == "view_post":
        text = translate(
            "earn.start.created_view",
            locale=locale,
            seconds=max(0, context.view_delay_seconds or 0),
            minutes=settings.task_attempt_ttl_minutes,
        )
    else:
        text = translate(
            "earn.start.created",
            locale=locale,
            minutes=settings.task_attempt_ttl_minutes,
        )
    await callback.answer(text)


async def _check_attempt(
    callback: CallbackQuery,
    callback_data: TaskActionCallback,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
    rate_limiter,
    settings: Settings,
    gateway: TelegramGateway | None,
    bot,
) -> None:
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="verify",
        subject=callback.from_user.id,
        limit=settings.rate_limit_verify_per_minute,
        window=60,
        locale=locale,
    ):
        return
    async with session_factory() as session:
        try:
            context = await _earn_service(session, settings).load_attempt_context(
                user.id, callback_data.task_id
            )
            current = await DatabaseClock().now(session)
        except EarnError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return

    if context.expires_at <= current:
        try:
            async with UnitOfWork(session_factory) as uow:
                await SettlementService(uow.session).release_attempt(
                    context.attempt_id,
                    status=AttemptStatus.EXPIRED,
                    failure_code="expired",
                    user_id=user.id,
                )
        except SettlementError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await callback.answer(translate("earn.verify.expired", locale=locale), show_alert=True)
        await _show_card(
            callback,
            user,
            session_factory,
            locale,
            callback_data.task_id,
            callback_data.page,
            settings,
        )
        return

    if context.category == "view_post":
        # The dedicated confirmation button is the only way to finish a
        # view-post attempt. The check action never settles it implicitly.
        await callback.answer(
            translate("earn.view.use_confirm_button", locale=locale), show_alert=True
        )
        await _show_card(
            callback,
            user,
            session_factory,
            locale,
            callback_data.task_id,
            callback_data.page,
            settings,
        )
        return

    if context.chat_id is None:
        await callback.answer(translate("earn.error.unavailable", locale=locale), show_alert=True)
        return
    client = _gateway(gateway, bot)
    if client is None:
        await callback.answer(translate("earn.verify.temporary", locale=locale), show_alert=True)
        return
    verifier = verifier_for(context.task_type, client)
    outcome = await verifier.verify_membership(context.chat_id, user.telegram_id)

    if outcome.temporary:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).record_verification(
                context.attempt_id,
                result=outcome.status.value,
                member_status=outcome.member_status,
                detail=outcome.detail,
            )
        await callback.answer(_temporary_text(outcome, locale), show_alert=True)
        return
    if outcome.access_problem:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).record_verification(
                context.attempt_id,
                result=outcome.status.value,
                member_status=outcome.member_status,
                detail=outcome.detail,
            )
        await _answer_access_problem(callback, session_factory, context, outcome, locale)
        return
    if outcome.passed:
        try:
            async with UnitOfWork(session_factory) as uow:
                settlement = await SettlementService(uow.session).settle_attempt(
                    context.attempt_id,
                    user_id=user.id,
                    verifier_result=outcome.as_payload(),
                )
        except SettlementError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        if settlement.expired:
            text = translate("earn.verify.expired", locale=locale)
        elif settlement.released:
            text = translate("earn.verify.invalid", locale=locale)
        elif settlement.duplicate:
            text = translate("earn.verify.already_settled", locale=locale)
        else:
            text = translate(
                "earn.verify.success",
                locale=locale,
                reward=settlement.reward_points,
            )
        await callback.answer(text, show_alert=True)
        await _show_card(
            callback,
            user,
            session_factory,
            locale,
            callback_data.task_id,
            callback_data.page,
            settings,
        )
        return

    async with UnitOfWork(session_factory) as uow:
        await EarnService(uow.session).record_verification(
            context.attempt_id,
            result=outcome.status.value,
            member_status=outcome.member_status,
            detail=outcome.detail,
        )

    if outcome.status in {
        VerificationStatus.INVALID_REQUEST,
        VerificationStatus.PERMANENT_FAILURE,
    }:
        try:
            async with UnitOfWork(session_factory) as uow:
                await SettlementService(uow.session).release_attempt(
                    context.attempt_id,
                    status=AttemptStatus.FAILED,
                    failure_code=outcome.detail or "verification_failed",
                    user_id=user.id,
                )
        except SettlementError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await callback.answer(translate("earn.verify.invalid", locale=locale), show_alert=True)
        await _show_card(
            callback,
            user,
            session_factory,
            locale,
            callback_data.task_id,
            callback_data.page,
            settings,
        )
        return

    if outcome.status is VerificationStatus.PENDING_REQUEST:
        text = translate("earn.verify.pending_group", locale=locale)
    else:
        text = translate(
            f"earn.verify.not_member.{context.category}",
            locale=locale,
            target=context.title,
        )
    await callback.answer(text, show_alert=True)


async def handle_view_confirm(
    callback: CallbackQuery,
    callback_data: ViewConfirmCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    """Finish a timed view-post attempt exactly once."""
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_view_confirm(callback_data)
    ):
        await reject_callback(callback, locale)
        return
    config = _settings(settings)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="confirm",
        subject=callback.from_user.id,
        limit=config.rate_limit_confirm_per_minute,
        window=60,
        locale=locale,
    ):
        return

    task_id: int | None = None
    try:
        async with UnitOfWork(session_factory) as uow:
            result = await ViewPostService(
                uow.session,
                confirm_secret=config.view_confirm_secret_value,
            ).confirm(
                user_id=user.id,
                attempt_id=callback_data.attempt_id,
                token=callback_data.token,
                issued=callback_data.issued,
            )
    except ViewNotReadyError as exc:
        task_id = exc.task_id
        await callback.answer(
            translate(
                "earn.view.not_ready",
                locale=locale,
                seconds=exc.remaining_seconds,
            ),
            show_alert=True,
        )
    except (EarnError, SettlementError) as exc:
        await callback.answer(_error_text(exc, locale), show_alert=True)
    else:
        task_id = result.task_id
        settlement = result.settlement
        if settlement.duplicate:
            text = translate("earn.verify.already_settled", locale=locale)
        elif settlement.expired:
            text = translate("earn.verify.expired", locale=locale)
        elif settlement.released:
            text = translate("earn.verify.invalid", locale=locale)
        else:
            text = translate(
                "earn.verify.success",
                locale=locale,
                reward=settlement.reward_points,
            )
        await callback.answer(text, show_alert=True)

    if task_id is not None:
        # The alert above already explained the result; a vanished task only
        # prevents the card refresh.
        with contextlib.suppress(EarnError):
            await _show_card(
                callback,
                user,
                session_factory,
                locale,
                task_id,
                callback_data.page,
                config,
            )


async def handle_task_action(
    callback: CallbackQuery,
    callback_data: TaskActionCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
    telegram_gateway: TelegramGateway | None = None,
    bot=None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_task_action(callback_data, callback.from_user.id)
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
    if action == "view":
        await _show_card(
            callback,
            user,
            session_factory,
            locale,
            callback_data.task_id,
            callback_data.page,
            config,
        )
        await callback.answer()
    elif action == "start":
        await _start_attempt(
            callback,
            callback_data,
            user,
            session_factory,
            locale,
            rate_limiter,
            config,
            telegram_gateway,
            bot,
        )
    elif action == "check":
        await _check_attempt(
            callback,
            callback_data,
            user,
            session_factory,
            locale,
            rate_limiter,
            config,
            telegram_gateway,
            bot,
        )
    elif action == "hide":
        if not await _guard_callback(
            callback,
            rate_limiter,
            scope="hide",
            subject=callback.from_user.id,
            limit=config.rate_limit_hide_per_minute,
            window=60,
            locale=locale,
        ):
            return
        try:
            async with UnitOfWork(session_factory) as uow:
                await EarnService(uow.session).hide_task(user.id, callback_data.task_id)
        except EarnError as exc:
            await callback.answer(_error_text(exc, locale), show_alert=True)
            return
        await callback.answer(translate("earn.hide.done", locale=locale))
        await _render_page(
            callback,
            user,
            session_factory,
            locale,
            callback_data.category,
            callback_data.page,
            config,
        )
    elif action == "report":
        await callback.message.edit_text(
            render_report_reasons(locale),
            reply_markup=report_reasons_keyboard(
                callback_data.task_id,
                callback_data.category,
                callback_data.page,
                locale,
                callback.from_user.id,
            ),
        )
        await callback.answer()
    elif action == "back":
        await _render_page(
            callback,
            user,
            session_factory,
            locale,
            callback_data.category,
            callback_data.page,
            config,
        )
        await callback.answer()


async def handle_country_select(
    callback: CallbackQuery,
    callback_data: CountrySelectCallback,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_country(callback_data, callback.from_user.id)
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
    try:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).set_country(user.id, callback_data.code)
    except EarnError as exc:
        await callback.answer(_error_text(exc, locale), show_alert=True)
        return
    await edit_earn_home(callback, user, session_factory, locale)
    await callback.answer(translate("earn.country.saved", locale=locale))


async def show_country_screen(
    callback: CallbackQuery,
    user,
    session_factory: async_sessionmaker[AsyncSession],
    locale: str,
) -> None:
    async with session_factory() as session:
        stored = await session.get(User, user.id)
        current = stored.country_code if stored is not None else None
    if callback.message is not None:
        await callback.message.edit_text(
            render_country(locale, current),
            reply_markup=country_keyboard(locale, callback.from_user.id, current),
        )


async def handle_report_reason(
    callback: CallbackQuery,
    callback_data: ReportReasonCallback,
    state: FSMContext,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_report_reason(callback_data, callback.from_user.id)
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
    await state.set_state(EarnStates.waiting_report_comment)
    await state.update_data(
        task_id=callback_data.task_id,
        reason=callback_data.reason,
        category=callback_data.category,
        page=callback_data.page,
    )
    await callback.message.edit_text(
        render_report_comment(locale, config.report_comment_max_length),
        reply_markup=report_comment_keyboard(locale, callback.from_user.id),
    )
    await callback.answer()


async def _submit_report(
    user,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    task_id: int,
    reason: str,
    comment: str | None,
    settings: Settings,
) -> str | None:
    try:
        async with UnitOfWork(session_factory) as uow:
            await EarnService(uow.session).report_task(
                user.id,
                task_id,
                reason_code=reason,
                comment=comment,
                max_comment_length=settings.report_comment_max_length,
                duplicate_window_minutes=settings.report_duplicate_window_minutes,
            )
    except EarnError as exc:
        return exc.code
    return None


async def handle_report_comment(
    message: Message,
    state: FSMContext,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    if user is None or session_factory is None:
        await message.answer(translate("start.registration_required", locale=locale))
        return
    config = _settings(settings)
    data = await state.get_data()
    task_id = data.get("task_id")
    reason = data.get("reason")
    if not task_id or not reason:
        await state.clear()
        await message.answer(translate("nav.expired", locale=locale))
        return
    if not await _guard_message(
        message,
        rate_limiter,
        scope="report",
        subject=user.telegram_id,
        limit=config.rate_limit_report_per_hour,
        window=3600,
        locale=locale,
    ):
        return
    if message.text is None:
        await message.answer(
            render_report_comment(locale, config.report_comment_max_length),
            reply_markup=report_comment_keyboard(locale, message.from_user.id),
        )
        return
    comment = message.text.strip()
    if not comment:
        await message.answer(
            render_report_comment(locale, config.report_comment_max_length),
            reply_markup=report_comment_keyboard(locale, message.from_user.id),
        )
        return
    if len(comment) > config.report_comment_max_length:
        await message.answer(
            translate(
                "earn.report.too_long",
                locale=locale,
                max_length=config.report_comment_max_length,
            )
        )
        return
    error = await _submit_report(
        user,
        session_factory,
        task_id=int(task_id),
        reason=str(reason),
        comment=comment,
        settings=config,
    )
    await state.clear()
    text = (
        render_report_submitted(locale)
        if error is None
        else translate(f"earn.error.{error}", locale=locale)
    )
    if text.startswith("earn.error."):
        text = translate("earn.error.unavailable", locale=locale)
    await message.answer(text, reply_markup=build_main_menu(locale))


async def handle_report_skip(
    callback: CallbackQuery,
    callback_data: ReportSkipCallback,
    state: FSMContext,
    user=None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    locale: str = "ru",
    rate_limiter=None,
    settings: Settings | None = None,
) -> None:
    if (
        user is None
        or session_factory is None
        or callback.message is None
        or not is_valid_report_skip(callback_data, callback.from_user.id)
    ):
        await reject_callback(callback, locale)
        return
    config = _settings(settings)
    if not await _guard_callback(
        callback,
        rate_limiter,
        scope="report",
        subject=callback.from_user.id,
        limit=config.rate_limit_report_per_hour,
        window=3600,
        locale=locale,
    ):
        return
    data = await state.get_data()
    task_id = data.get("task_id")
    reason = data.get("reason")
    if not task_id or not reason:
        await state.clear()
        await reject_callback(callback, locale)
        return
    error = await _submit_report(
        user,
        session_factory,
        task_id=int(task_id),
        reason=str(reason),
        comment=None,
        settings=config,
    )
    await state.clear()
    text = (
        render_report_submitted(locale)
        if error is None
        else translate(f"earn.error.{error}", locale=locale)
    )
    if text.startswith("earn.error."):
        text = translate("earn.error.unavailable", locale=locale)
    await callback.message.edit_text(text, reply_markup=build_main_menu(locale))
    await callback.answer()


async def handle_my_chat_member(
    event: ChatMemberUpdated,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    event_update: Update | None = None,
) -> None:
    """Pause affected campaigns when the bot loses target access."""
    if session_factory is None:
        return
    update_id = event_update.update_id if event_update is not None else int(event.date.timestamp())
    update = BotAccessUpdate(
        chat_id=int(event.chat.id),
        chat_type=str(event.chat.type),
        title=event.chat.title,
        member_status=str(event.new_chat_member.status),
        update_id=update_id,
        occurred_at=event.date,
    )
    async with UnitOfWork(session_factory) as uow:
        await handle_bot_access_change(uow.session, update)
