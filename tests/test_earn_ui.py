"""Earn UI tests: localized screens, callbacks, ownership, staleness, spam guard."""

from __future__ import annotations

import time

from pr_point.application.earn import (
    EarnPage,
    EarnTaskCard,
    safe_target_url,
)
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    ReportReasonCallback,
    country_callback,
    earn_page_callback,
    is_valid_country,
    is_valid_earn_page,
    is_valid_report_reason,
    is_valid_task_action,
    task_action_callback,
)
from pr_point.bot.handlers.earn import handle_task_action
from pr_point.bot.screens import (
    country_keyboard,
    earn_home_keyboard,
    render_country,
    render_earn_home,
    render_earn_page,
    render_task_card,
    report_comment_keyboard,
    report_reasons_keyboard,
    task_keyboard,
)
from pr_point.infrastructure.rate_limit import RateLimitResult


def card(
    *,
    task_id: int = 5,
    category: str = "channel",
    existing_attempt_id: int | None = None,
    can_start: bool = True,
) -> EarnTaskCard:
    return EarnTaskCard(
        task_id=task_id,
        campaign_id=9,
        category=category,
        title="Example channel",
        instructions="Join and stay.",
        reward_points=90,
        gross_points=100,
        fee_rate_bps=1000,
        retention_days=3,
        premium_only=False,
        countries=("RU",),
        target_url="https://t.me/example",
        task_status="active",
        campaign_status="active",
        existing_attempt_id=existing_attempt_id,
        can_start=can_start,
    )


def page(*cards: EarnTaskCard, category: str = "channel", page_number: int = 1) -> EarnPage:
    return EarnPage(
        category=category,
        page=page_number,
        page_size=5,
        total=len(cards),
        items=tuple(cards),
    )


class FakeMessage:
    def __init__(self) -> None:
        self.edited: list[tuple[str, object]] = []
        self.answers: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.answers.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str, telegram_id: int = 7001) -> None:
        self.data = data
        self.from_user = type("U", (), {"id": telegram_id})()
        self.message = FakeMessage()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answers.append((text, show_alert))


class BlockingLimiter:
    async def check(self, **kwargs) -> RateLimitResult:
        return RateLimitResult(allowed=False, retry_after=42)


def test_public_urls_only_and_invite_links_are_hidden() -> None:
    assert safe_target_url("https://t.me/example") == "https://t.me/example"
    assert safe_target_url("https://t.me/+AbCdEf") is None
    assert safe_target_url("https://t.me/joinchat/AbCdEf") is None
    assert safe_target_url("https://example.com/invite?invite=1") is None
    assert safe_target_url("tg://resolve?domain=example") is None
    assert safe_target_url("javascript:alert(1)") is None
    assert safe_target_url("https://example.com/a b") is None
    assert safe_target_url(None) is None


def test_earn_screens_are_localized_and_show_real_counts() -> None:
    ru = render_earn_home("ru", 3, 2, "RU", 4)
    en = render_earn_home("en", 3, 2, "RU", 4)
    assert "каналы — 3, группы — 2, посты — 4" in ru
    assert "channels — 3, groups — 2, posts — 4" in en
    assert "Россия" in ru and "Russia" in en
    assert "не выбрана" in render_earn_home("ru", 0, 0, None)
    assert "No country selected" in render_earn_home("en", 0, 0, None)

    markup = earn_home_keyboard("en", 7001, 3, 2, 4)
    labels = [button.text for row in markup.inline_keyboard for button in row]
    assert "📣 Channels (3)" in labels
    assert "👥 Groups (2)" in labels
    assert "🖼 View posts (4)" in labels


def test_page_rendering_uses_pages_not_total_and_category_empty_states() -> None:
    items = tuple(card(task_id=index) for index in range(1, 6))
    long_page = EarnPage(category="channel", page=2, page_size=5, total=25, items=items)
    ru = render_earn_page(long_page, "ru")
    en = render_earn_page(long_page, "en")
    assert "Страница 2 из 5 · заданий: 25" in ru
    assert "Page 2 of 5 · tasks: 25" in en
    assert "6. Example channel" in en

    assert "по каналам" in render_earn_page(page(category="channel"), "ru")
    assert "по группам" in render_earn_page(page(category="group"), "ru")
    assert "channel tasks" in render_earn_page(page(category="channel"), "en")
    assert "group tasks" in render_earn_page(page(category="group"), "en")


def test_card_shows_start_or_check_and_all_task_details() -> None:
    fresh = render_task_card(card(), "en")
    assert "Reward: 90 Points" in fresh
    assert "Advertiser-requested retention: 3 days." in fresh
    assert "not enforced by the bot" in fresh
    assert "Available to: Russia" in fresh
    assert "Press “Start task”" in fresh

    active = render_task_card(card(existing_attempt_id=12, can_start=False), "ru")
    assert "Задание уже начато" in active
    assert "Начать задание" not in active

    labels = [
        button.text
        for row in task_keyboard(card(), "en", 7001, page=1).inline_keyboard
        for button in row
    ]
    assert "Start task" in labels and "Hide" in labels and "Report" in labels
    check_labels = [
        button.text
        for row in task_keyboard(
            card(existing_attempt_id=12, can_start=False), "ru", 7001, page=1
        ).inline_keyboard
        for button in row
    ]
    assert "Проверить подписку" in check_labels
    group_check_labels = [
        button.text
        for row in task_keyboard(
            card(category="group", existing_attempt_id=12, can_start=False),
            "en",
            7001,
            page=1,
        ).inline_keyboard
        for button in row
    ]
    assert "Check membership" in group_check_labels


def test_country_and_report_screens_are_complete_in_both_locales() -> None:
    assert "Текущая страна: Россия" in render_country("ru", "RU")
    assert "Current country: Russia" in render_country("en", "RU")
    assert "Страна пока не выбрана" in render_country("ru", None)
    ru_countries = [
        button.text for row in country_keyboard("ru", 7001, "RU").inline_keyboard for button in row
    ]
    assert "✅ Россия" in ru_countries
    assert any("Главное меню" in label for label in ru_countries)

    reasons = [
        button.text
        for row in report_reasons_keyboard(5, "channel", 1, "en", 7001).inline_keyboard
        for button in row
    ]
    assert {"Spam", "Misleading", "Prohibited content", "Broken link or target", "Other"} <= set(
        reasons
    )
    skip = [
        button.text for row in report_comment_keyboard("ru", 7001).inline_keyboard for button in row
    ]
    assert "Пропустить комментарий" in skip
    assert "Отмена" in skip


def test_callbacks_are_fresh_owned_and_typed() -> None:
    now = int(time.time())
    fresh = task_action_callback("start", 5, "channel", 1, 7001, issued=now)
    assert is_valid_task_action(fresh, 7001, now)
    assert not is_valid_task_action(fresh, 7002, now)
    stale = task_action_callback(
        "start", 5, "channel", 1, 7001, issued=now - STALE_CALLBACK_SECONDS - 1
    )
    assert not is_valid_task_action(stale, 7001, now)
    future = task_action_callback("start", 5, "channel", 1, 7001, issued=now + 61)
    assert not is_valid_task_action(future, 7001, now)
    small_skew = task_action_callback("start", 5, "channel", 1, 7001, issued=now + 30)
    assert is_valid_task_action(small_skew, 7001, now)

    assert is_valid_earn_page(earn_page_callback("group", 2, 7001, issued=now), 7001, now)
    assert not is_valid_earn_page(earn_page_callback("group", 1, 7001, issued=now), 7002, now)
    invalid_reason = ReportReasonCallback(
        task_id=5,
        reason="not-a-reason",
        category="channel",
        page=1,
        owner=7001,
        issued=now,
    )
    assert not is_valid_report_reason(invalid_reason, 7001, now)

    assert is_valid_country(country_callback("RU", 7001, issued=now), 7001, now)
    assert not is_valid_country(country_callback("RU", 7001, issued=now), 7002, now)


async def test_stale_callback_is_rejected_without_service_calls() -> None:
    now = int(time.time())
    callback_data = task_action_callback(
        "start", 5, "channel", 1, 7001, issued=now - STALE_CALLBACK_SECONDS - 5
    )
    callback = FakeCallback(callback_data.pack())

    await handle_task_action(
        callback,
        callback_data,
        user=type("U", (), {"id": 1, "telegram_id": 7001})(),
        session_factory=object(),
        locale="en",
    )

    assert callback.answers
    assert callback.answers[0][1] is True
    assert callback.message.answers, "expired callback refreshes the menu"
    assert callback.message.edited == []


async def test_foreign_owner_callback_is_rejected() -> None:
    callback_data = task_action_callback("view", 5, "channel", 1, 7002)
    callback = FakeCallback(callback_data.pack(), telegram_id=7001)

    await handle_task_action(
        callback,
        callback_data,
        user=type("U", (), {"id": 1, "telegram_id": 7001})(),
        session_factory=object(),
        locale="ru",
    )

    assert callback.answers and callback.answers[0][1] is True
    assert callback.message.edited == []


async def test_callback_spam_is_rate_limited() -> None:
    callback_data = task_action_callback("view", 5, "channel", 1, 7001)
    callback = FakeCallback(callback_data.pack())

    await handle_task_action(
        callback,
        callback_data,
        user=type("U", (), {"id": 1, "telegram_id": 7001})(),
        session_factory=object(),
        locale="en",
        rate_limiter=BlockingLimiter(),
    )

    assert callback.answers and callback.answers[0][1] is True
    assert "42" in (callback.answers[0][0] or "")
    assert callback.message.edited == []
