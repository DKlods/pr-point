"""Advertiser UI tests: screens, callback ownership, staleness, and localization."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from pr_point.application.campaigns import (
    CampaignDetail,
    CampaignPage,
    CampaignPreview,
    CampaignSummary,
    CampaignTaskView,
)
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    WizardCallback,
    advertise_callback,
    is_valid_advertise,
    is_valid_wizard,
    wizard_callback,
)
from pr_point.bot.handlers.advertise import (
    handle_advertise_callback,
    handle_wizard_callback,
)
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
    task_type_keyboard,
)
from pr_point.domain.enums import (
    CampaignStatus,
    CampaignTargetType,
    TaskStatus,
    TaskType,
    VerifierMode,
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


class FakeState:
    def __init__(self, data: dict | None = None) -> None:
        self.data = dict(data or {})
        self.cleared = False
        self.state: object | None = None

    async def get_data(self) -> dict:
        return dict(self.data)

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def set_state(self, state) -> None:
        self.state = state

    async def clear(self) -> None:
        self.data.clear()
        self.cleared = True


def summary(
    *,
    campaign_id: int = 12,
    status: CampaignStatus = CampaignStatus.ACTIVE,
) -> CampaignSummary:
    return CampaignSummary(
        campaign_id=campaign_id,
        title="Test campaign",
        task_type=TaskType.VIEW_POST,
        status=status,
        budget_total=1000,
        gross_cost_per_completion=100,
        fee_rate_bps=1000,
        max_completions=10,
        completed_count=2,
        escrow_available=700,
        reserved=100,
        spent=200,
        refunded=0,
        pending_reviews=1,
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        expires_at=None,
        cancellation_requested_at=None,
    )


def detail(status: CampaignStatus = CampaignStatus.ACTIVE) -> CampaignDetail:
    return CampaignDetail(
        summary=summary(status=status),
        instructions="Open the post and confirm after the timer.",
        target_label="Test campaign",
        target_url="https://t.me/testchannel/123",
        countries=("RU",),
        pause_reason=None,
        tasks=(
            CampaignTaskView(
                task_id=3,
                status=TaskStatus.ACTIVE,
                completed_count=2,
                max_completions=10,
            ),
        ),
    )


def preview() -> CampaignPreview:
    return CampaignPreview(
        task_type=TaskType.VIEW_POST,
        target_type=CampaignTargetType.POST,
        verification_mode=VerifierMode.TIMED_CONFIRMATION,
        target_chat_id=None,
        target_message_id=123,
        target_url="https://t.me/testchannel/123",
        target_bot_username=None,
        web_app_url=None,
        title="Test campaign",
        instructions="Open the post.",
        content_locale="ru",
        gross_cost_per_completion=100,
        performer_reward=90,
        platform_fee=10,
        completions=10,
        budget_total=1000,
        platform_fee_total=100,
        reserve_total=1000,
        premium_only=False,
        countries=("RU",),
        retention_days=None,
        limitations=("timed_confirmation",),
    )


def test_advertise_screens_are_localized() -> None:
    for locale, title, hint in (
        ("ru", "Реклама", "Создайте кампанию"),
        ("en", "Advertising", "Create a campaign"),
    ):
        home = render_advertise_home(locale)
        assert title in home and hint in home
        assert "advertise." not in home

        listing = render_campaign_list(
            CampaignPage(page=1, page_size=5, total=1, items=(summary(),)), locale
        )
        assert "Test campaign" in listing
        assert "advertise." not in listing

        card = render_campaign_detail(detail(), locale)
        assert "Test campaign" in card
        assert "advertise." not in card

        review = render_campaign_preview(preview(), locale)
        assert "advertise." not in review
        assert ("Комиссия" if locale == "ru" else "Platform fee") in review

        confirm = render_cancel_confirm(detail(), locale)
        assert "advertise." not in confirm


def test_keyboards_are_owned_by_the_recipient() -> None:
    telegram_id = 7001
    other = 7002
    for keyboard in (
        advertise_home_keyboard("ru", telegram_id),
        task_type_keyboard("ru", telegram_id),
        preview_keyboard("ru", telegram_id),
        campaign_list_keyboard(
            CampaignPage(page=1, page_size=5, total=1, items=(summary(),)),
            "ru",
            telegram_id,
        ),
        campaign_detail_keyboard(detail(), "ru", telegram_id),
        cancel_confirm_keyboard(12, "ru", telegram_id),
    ):
        for row in keyboard.inline_keyboard:
            for button in row:
                if button.callback_data and button.callback_data.startswith(("adv", "wz")):
                    assert str(telegram_id) in button.callback_data
                    assert str(other) not in button.callback_data


def test_advertise_callbacks_reject_foreign_owner_and_stale() -> None:
    now = int(time.time())
    fresh = advertise_callback("list", 7001, page=2, issued=now)
    assert is_valid_advertise(fresh, 7001, now)
    assert not is_valid_advertise(fresh, 7002, now)

    stale = advertise_callback("list", 7001, issued=now - STALE_CALLBACK_SECONDS - 5)
    assert not is_valid_advertise(stale, 7001, now)

    assert is_valid_wizard(wizard_callback("type", 7001, value="view_post", issued=now), 7001, now)
    assert not is_valid_wizard(
        wizard_callback("type", 7001, value="view_post", issued=now), 7002, now
    )
    forged_type = WizardCallback(action="type", value="unknown", owner=7001, issued=now)
    assert not is_valid_wizard(forged_type, 7001, now)
    forged_confirm = WizardCallback(action="confirm", value="payload", owner=7001, issued=now)
    assert not is_valid_wizard(forged_confirm, 7001, now)


async def test_forged_advertise_callback_is_rejected_without_mutation() -> None:
    now = int(time.time())
    callback_data = advertise_callback("cancel_confirm", 7002, campaign_id=12, issued=now)
    callback = FakeCallback(callback_data.pack(), telegram_id=7001)
    state = FakeState({"step": "preview"})

    await handle_advertise_callback(
        callback,
        callback_data,
        user=type("U", (), {"id": 1, "telegram_id": 7001})(),
        session_factory=object(),
        locale="ru",
        state=state,
    )

    assert callback.answers and callback.answers[0][1] is True
    assert callback.message.edited == []
    assert callback.message.answers, "rejected callback refreshes the menu"
    assert state.cleared is False


async def test_stale_wizard_callback_is_rejected() -> None:
    now = int(time.time())
    callback_data = wizard_callback("confirm", 7001, issued=now - STALE_CALLBACK_SECONDS - 5)
    callback = FakeCallback(callback_data.pack(), telegram_id=7001)
    state = FakeState({"step": "preview"})

    await handle_wizard_callback(
        callback,
        callback_data,
        user=type("U", (), {"id": 1, "telegram_id": 7001})(),
        session_factory=object(),
        locale="en",
        state=state,
    )

    assert callback.answers and callback.answers[0][1] is True
    assert callback.message.edited == []
    assert state.cleared is False
