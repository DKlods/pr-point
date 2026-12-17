"""Phase 3 unit tests: payloads, menu registry, callbacks, screens, and handlers."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest
from aiogram.filters import CommandObject
from aiogram.types import User as TelegramUser

from pr_point.application.history import HistoryEntry, HistoryPage
from pr_point.application.levels import LevelsView, LevelView
from pr_point.application.users import ProfileView, parse_start_payload
from pr_point.bot.app import build_dispatcher
from pr_point.bot.callbacks import (
    LocaleCallback,
    NavCallback,
    history_callback,
    is_valid_history,
    is_valid_locale,
    is_valid_nav,
    issued_now,
    locale_callback,
    nav_callback,
)
from pr_point.bot.handlers.menu import handle_locale, handle_menu_text, handle_nav
from pr_point.bot.handlers.start import handle_start
from pr_point.bot.menu import (
    MENU_ACTIONS,
    action_for_label,
    build_main_menu,
    menu_label,
)
from pr_point.bot.screens import (
    account_keyboard,
    history_keyboard,
    language_keyboard,
    levels_keyboard,
    render_account,
    render_history,
    render_language,
    render_levels,
    render_referral,
)
from pr_point.core.config import Settings
from pr_point.core.i18n import translate
from pr_point.core.locales import SUPPORTED_LOCALES


class FakeMessage:
    def __init__(self, text: str | None = None, from_user=None) -> None:
        self.text = text
        self.from_user = from_user
        self.answers: list[tuple[str, object]] = []
        self.edited: tuple[str, object] | None = None

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.answers.append((text, reply_markup))

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited = (text, reply_markup)


class FakeCallback:
    def __init__(self, data: str, from_user, message: FakeMessage) -> None:
        self.data = data
        self.from_user = from_user
        self.message = message
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answers.append((text, show_alert))


def telegram_user(
    telegram_id: int = 7001,
    *,
    language_code: str = "en",
    username: str = "alice",
) -> TelegramUser:
    return TelegramUser(
        id=telegram_id,
        is_bot=False,
        first_name="Alice",
        last_name="Example",
        username=username,
        language_code=language_code,
    )


def profile(**overrides) -> ProfileView:
    values = {
        "user_id": 12,
        "telegram_id": 7002,
        "username": "bob",
        "first_name": "Bob",
        "last_name": None,
        "locale": "en",
        "country_code": "RU",
        "is_premium": False,
        "balance": 120,
        "reserved_points": 30,
        "completed_tasks_count": 10,
        "campaigns_created": 2,
        "level_code": "bronze",
        "level_name_key": "level.bronze.name",
        "level_threshold": 10,
        "next_level_code": "silver",
        "next_level_name_key": "level.silver.name",
        "next_level_threshold": 50,
        "referral_code": "abc123",
        "referral_count": 3,
        "referral_paid_points": 40,
        "referral_accrued_points": 5,
    }
    values.update(overrides)
    return ProfileView(**values)


@pytest.mark.parametrize(
    ("raw", "kind", "value"),
    [
        (None, "none", None),
        ("", "none", None),
        ("ref_abc123", "referral", "abc123"),
        ("cheque_xyz-9", "cheque", "xyz-9"),
        ("promo_abc", "invalid", None),
        ("ref_", "invalid", None),
        ("ref_bad!.code", "invalid", None),
        ("x" * 65, "invalid", None),
    ],
)
def test_parse_start_payload(raw: str | None, kind: str, value: str | None) -> None:
    payload = parse_start_payload(raw)
    assert payload.kind == kind
    assert payload.value == value


def test_parse_versioned_cheque_payload_keeps_legacy_format() -> None:
    legacy = parse_start_payload("cheque_" + "a" * 32)
    assert legacy.kind == "cheque"
    assert legacy.value == "a" * 32
    assert legacy.key_version is None

    versioned = parse_start_payload("cheque_2_" + "a" * 32)
    assert versioned.kind == "cheque"
    assert versioned.value == "a" * 32
    assert versioned.key_version == 2

    for raw in (
        "cheque_0_" + "a" * 32,
        "cheque_65536_" + "a" * 32,
        "cheque_2_",
        "cheque_x_" + "a" * 32,
    ):
        assert parse_start_payload(raw).kind == "invalid"


def test_menu_registry_maps_every_localized_label_to_action() -> None:
    for action in MENU_ACTIONS:
        for locale in SUPPORTED_LOCALES:
            assert action_for_label(menu_label(action, locale)) == action


def test_menu_labels_are_unique_per_locale() -> None:
    for locale in SUPPORTED_LOCALES:
        labels = [menu_label(action, locale) for action in MENU_ACTIONS]
        assert len(labels) == len(set(labels))


def test_menu_keyboard_contains_approved_actions() -> None:
    keyboard = build_main_menu("ru")
    labels = [button.text for row in keyboard.keyboard for button in row]
    assert labels == [menu_label(action, "ru") for action in MENU_ACTIONS]
    assert keyboard.is_persistent is True
    assert action_for_label("not a menu label") is None


def test_nav_callback_roundtrip_and_ownership() -> None:
    packed = nav_callback("account", 7001).pack()
    unpacked = NavCallback.unpack(packed)
    assert unpacked.screen == "account"
    assert is_valid_nav(unpacked, 7001)
    assert not is_valid_nav(unpacked, 9999)


def test_nav_callback_staleness_and_future_skew() -> None:
    now = int(time.time())
    stale = nav_callback("account", 7001, issued=now - 901)
    fresh = nav_callback("account", 7001, issued=now - 900)
    future = nav_callback("account", 7001, issued=now + 61)
    tolerated = nav_callback("account", 7001, issued=now + 30)

    assert not is_valid_nav(stale, 7001, now=now)
    assert is_valid_nav(fresh, 7001, now=now)
    assert not is_valid_nav(future, 7001, now=now)
    assert is_valid_nav(tolerated, 7001, now=now)


def test_locale_callback_validation() -> None:
    valid = locale_callback("en", 7001)
    assert is_valid_locale(valid, 7001)
    assert not is_valid_locale(valid, 7002)

    forged = LocaleCallback(locale="de", owner=7001, issued=issued_now())
    assert not is_valid_locale(forged, 7001)


def test_account_render_uses_profile_and_locale() -> None:
    english = render_account(profile(), "en")
    russian = render_account(profile(locale="ru"), "ru")

    assert "Internal ID: 12" in english
    assert "Telegram: @bob" in english
    assert "Country: Russia" in english
    assert "Available Points: 120" in english
    assert "Reserved Points: 30" in english
    assert "Level: Bronze (10 tasks completed)" in english
    assert "Next level: Silver at 50 completed tasks" in english
    assert "Campaigns created: 2" in english
    assert "Invited users: 3" in english
    assert "Referral code: abc123" in english
    assert "Внутренний ID: 12" in russian
    assert "Уровень: Бронзовый (заданий: 10)" in russian

    with_link = render_account(profile(), "en", bot_username="pr_point_bot")
    assert "Referral link: https://t.me/pr_point_bot?start=ref_abc123" in with_link


def test_account_and_language_keyboards_have_back_and_cancel() -> None:
    account = account_keyboard(7002, "en")
    labels = [button.text for row in account.inline_keyboard for button in row]
    assert labels == [
        "⭐ Top up",
        "🌐 Language",
        "📜 Transaction History",
        "👥 Referrals",
        "🏅 Levels & Benefits",
        "Back",
        "Cancel",
    ]

    language = language_keyboard("en", 7002)
    labels = [button.text for row in language.inline_keyboard for button in row]
    assert labels == ["Russian", "✅ English", "Back", "Cancel"]
    assert "🌐 Interface Language" in render_language("en")


def test_referral_screen_shows_link_and_totals() -> None:
    text = render_referral(profile(), "en", bot_username="pr_point_bot")
    assert "Your link: https://t.me/pr_point_bot?start=ref_abc123" in text
    assert "Invited users: 3" in text
    assert "Points paid: 40" in text
    assert "Pending accrual: 5" in text
    assert "Your code: abc123" in render_referral(profile(), "en")


def test_levels_screen_renders_dynamic_levels_and_progress() -> None:
    view = LevelsView(
        levels=[
            LevelView(
                code="starter",
                name_key="level.starter.name",
                description_key="level.starter.description",
                threshold=0,
                sort_order=0,
                benefits={},
                is_current=False,
                is_next=False,
            ),
            LevelView(
                code="vip",
                name_key="level.custom.name",
                description_key="level.custom.description",
                threshold=10,
                sort_order=1,
                benefits={"priority": True, "limit": 5},
                is_current=True,
                is_next=False,
            ),
            LevelView(
                code="legend",
                name_key="level.bronze.name",
                description_key="level.bronze.description",
                threshold=50,
                sort_order=2,
                benefits={},
                is_current=False,
                is_next=True,
            ),
        ],
        current_code="vip",
        current_name_key="level.custom.name",
        next_code="legend",
        next_name_key="level.bronze.name",
        next_threshold=50,
        completed_tasks=20,
        remaining_to_next=30,
        progress_percent=25,
        is_max=False,
    )
    english = render_levels(view, "en")
    # A custom code without a translation key falls back to the code itself,
    # proving there is no hardcoded level whitelist.
    assert "Current level: vip" in english
    assert "Completed tasks: 20" in english
    assert "Next level: Bronze at 50 completed tasks (30 to go)" in english
    assert "Progress: 25%" in english
    assert "Bronze — 50+ tasks" in english
    assert "priority: Yes" in english
    assert "limit: 5" in english
    assert "display-only" in english

    russian = render_levels(view, "ru")
    assert "Текущий уровень: vip" in russian
    assert "Следующий уровень: Бронзовый" in russian
    assert "льготы" in russian.lower() or "Льготы" in russian


def test_levels_screen_handles_max_state_and_back_navigation() -> None:
    view = LevelsView(
        levels=[
            LevelView(
                code="only",
                name_key="level.gold.name",
                description_key="level.gold.description",
                threshold=0,
                sort_order=0,
                benefits={},
                is_current=True,
                is_next=False,
            )
        ],
        current_code="only",
        current_name_key="level.gold.name",
        next_code=None,
        next_name_key=None,
        next_threshold=None,
        completed_tasks=3,
        remaining_to_next=None,
        progress_percent=100,
        is_max=True,
    )
    text = render_levels(view, "en")
    assert "Current level: Gold" in text
    assert "You have reached the highest level." in text
    assert "← current" in text

    labels = [button.text for row in levels_keyboard(7002, "en").inline_keyboard for button in row]
    assert labels == ["Back"]


def test_history_screen_localizes_and_paginates() -> None:
    page = HistoryPage(
        items=[
            HistoryEntry(
                transaction_id=2,
                operation_type="attempt_settle",
                amount=90,
                status="posted",
                reference_type="task_attempt",
                reference_id=5,
                posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
                reference_kind="task",
                reference_value="Channel task",
            ),
            HistoryEntry(
                transaction_id=1,
                operation_type="cheque_create",
                amount=-10,
                status="posted",
                reference_type="cheque",
                reference_id=4,
                posted_at=datetime(2026, 11, 30, 9, 30, tzinfo=UTC),
            ),
        ],
        page=1,
        pages=2,
        total=7,
        page_size=5,
    )
    text = render_history(page, "en")
    assert "Task reward: +90" in text
    assert "Cheque created: -10" in text
    assert "· Posted" in text
    assert "↳ Task: Channel task" in text
    assert "Page 1 of 2" in text

    first = history_keyboard(page, 7002, "en")
    labels = [button.text for row in first.inline_keyboard for button in row]
    assert labels == ["Next ▶️", "Back"]

    last = HistoryPage(
        items=[],
        page=2,
        pages=2,
        total=7,
        page_size=5,
    )
    last_keyboard = history_keyboard(last, 7002, "en")
    last_labels = [button.text for row in last_keyboard.inline_keyboard for button in row]
    assert last_labels == ["◀️ Previous", "Back"]


def test_history_callback_validation() -> None:
    callback = history_callback(2, 7001)
    assert is_valid_history(callback, 7001)
    assert not is_valid_history(callback, 7002)


def test_translate_formats_placeholders() -> None:
    assert translate("account.points", locale="ru", points=7) == "Доступные баллы: 7"
    assert translate("does.not.exist", locale="ru") == "does.not.exist"


def test_dispatcher_registers_phase3_wiring() -> None:
    settings = Settings(_env_file=None)
    assert build_dispatcher(settings)["settings"] is settings
    configured = build_dispatcher(settings, session_factory=object())
    names = [router.name for router in configured.sub_routers]
    assert names == [
        "start",
        "earn",
        "advertise",
        "auto_channels",
        "cheques",
        "payments",
        "mandatory",
        "menu",
    ]


async def test_start_handler_replies_with_localized_menu(clean_db, session_factory) -> None:
    message = FakeMessage("/start", telegram_user(language_code="en"))

    await handle_start(
        message,
        command=CommandObject(command="start"),
        user=None,
        session_factory=session_factory,
        locale="en",
    )

    assert message.answers
    text, markup = message.answers[0]
    assert text == "Hi, Alice! Choose a section."
    assert markup is not None
    labels = [button.text for row in markup.keyboard for button in row]
    assert "👤 My Account" in labels


async def test_start_handler_acknowledges_unknown_cheque_payload(clean_db, session_factory) -> None:
    message = FakeMessage("/start cheque_abc", telegram_user(language_code="ru"))

    await handle_start(
        message,
        command=CommandObject(command="start", args="cheque_abc"),
        user=None,
        session_factory=session_factory,
        locale="ru",
        settings=Settings(_env_file=None, cheque_secret="x" * 32),
    )

    assert len(message.answers) == 2
    assert message.answers[1][0] == "Чек не найден. Проверьте ссылку."


async def test_menu_requires_registration(clean_db, session_factory) -> None:
    message = FakeMessage(menu_label("menu.account", "en"), telegram_user())

    await handle_menu_text(
        message,
        user=None,
        session_factory=session_factory,
        locale="en",
    )

    assert message.answers[0][0] == "Send /start first to create your account."


async def test_unavailable_menu_action_is_explicit(clean_db, session_factory) -> None:
    message = FakeMessage(menu_label("menu.statistics", "en"), telegram_user())

    await handle_menu_text(
        message,
        user=None,
        session_factory=session_factory,
        locale="en",
    )

    assert "not available in this build" in message.answers[0][0]


async def test_unknown_text_returns_menu_hint(clean_db, session_factory) -> None:
    message = FakeMessage("hello", telegram_user())

    await handle_menu_text(
        message,
        user=None,
        session_factory=session_factory,
        locale="en",
    )

    assert message.answers[0][0] == "Please use the menu below to choose a section."


async def test_stale_nav_callback_is_rejected_and_menu_refreshed(clean_db, session_factory) -> None:
    user = telegram_user()
    message = FakeMessage(from_user=user)
    callback = FakeCallback("nav", user, message)
    payload = nav_callback("account", user.id, issued=issued_now() - 901)

    await handle_nav(
        callback,
        payload,
        user=object(),
        session_factory=session_factory,
        locale="en",
    )

    assert callback.answers[0][0] == "This screen has expired. The menu was refreshed."
    assert message.answers
    assert "Hi," in message.answers[0][0]


async def test_levels_nav_opens_data_driven_screen(clean_db, session_factory) -> None:
    from pr_point.application.users import TelegramIdentity, UserService
    from pr_point.infrastructure.db.unit_of_work import UnitOfWork

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(
            TelegramIdentity(telegram_id=7151, language_code="en", first_name="Alice")
        )

    message = FakeMessage(from_user=telegram_user(7151))
    callback = FakeCallback("nav", telegram_user(7151), message)
    payload = nav_callback("levels", 7151)

    await handle_nav(
        callback,
        payload,
        user=user,
        session_factory=session_factory,
        locale="en",
    )

    assert message.edited is not None
    text, markup = message.edited
    assert "🏅 Levels & Benefits" in text
    assert "Current level: Starter" in text
    assert "Next level: Bronze" in text
    assert "All levels:" in text
    labels = [button.text for row in markup.inline_keyboard for button in row]
    assert labels == ["Back"]
    assert callback.answers


async def test_locale_callback_updates_database_and_renders_new_locale(
    clean_db, session_factory
) -> None:
    from pr_point.application.users import TelegramIdentity, UserService
    from pr_point.infrastructure.db.unit_of_work import UnitOfWork

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(
            TelegramIdentity(telegram_id=7101, language_code="en", first_name="Alice")
        )
        user_id = user.id

    message = FakeMessage(from_user=telegram_user(7101))
    callback = FakeCallback("loc", telegram_user(7101), message)
    payload = locale_callback("ru", 7101)

    await handle_locale(
        callback,
        payload,
        user=user,
        session_factory=session_factory,
        locale="en",
    )

    assert message.edited is not None
    assert message.edited[0] == render_language("ru")
    assert callback.answers[0][0] == "Язык сохранён."

    async with session_factory() as session:
        stored = await session.get(type(user), user_id)
    assert stored is not None
    assert stored.locale == "ru"


async def test_forged_owner_callback_cannot_open_another_profile(clean_db, session_factory) -> None:
    from pr_point.application.users import TelegramIdentity, UserService
    from pr_point.infrastructure.db.unit_of_work import UnitOfWork

    async with UnitOfWork(session_factory) as uow:
        user = await UserService(uow.session).register(
            TelegramIdentity(telegram_id=7201, language_code="en", first_name="Alice")
        )

    message = FakeMessage(from_user=telegram_user(7201))
    callback = FakeCallback("nav", telegram_user(7201), message)
    payload = nav_callback("account", 9999)

    await handle_nav(
        callback,
        payload,
        user=user,
        session_factory=session_factory,
        locale="en",
    )

    assert message.edited is None
    assert callback.answers[0][0] == "This screen has expired. The menu was refreshed."
