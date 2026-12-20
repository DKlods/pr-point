"""Owner UI for auto channels: wizard, validation, preview, and creation."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from db_helpers import fund_from_clearing, make_user, make_user_account
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    AutoCallback,
    auto_callback,
    is_valid_auto,
)
from pr_point.bot.handlers.auto_channels import (
    AutoStates,
    handle_auto_callback,
    handle_auto_text,
)
from pr_point.bot.screens import (
    AutoSourceRow,
    auto_home_keyboard,
    country_name,
    render_auto_home,
    render_auto_preview,
)
from pr_point.core.i18n import translate
from pr_point.domain.enums import AutoSourceStatus, CampaignStatus
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoSourceConnection,
    Campaign,
    CampaignCountry,
)
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

SOURCE_CHAT_ID = -1009876543999
SOURCE_USERNAME = "auto_ui_channel"


class FakeMessage:
    def __init__(self, text: str = "", telegram_id: int = 7001) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=telegram_id)
        self.edited: list[tuple[str, object]] = []
        self.answers: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.answers.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str, telegram_id: int = 7001) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=telegram_id)
        self.message = FakeMessage(telegram_id=telegram_id)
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


async def _owner_with_source(
    session_factory,
    *,
    telegram_id: int = 41001,
    username: str = SOURCE_USERNAME,
    stale: bool = False,
    verified_username: str | None = None,
):
    async with UnitOfWork(session_factory) as uow:
        owner = await make_user(uow.session, telegram_id)
        account_id = await make_user_account(uow.session, owner.id)
        await fund_from_clearing(uow.session, account_id, 1000, key=f"auto_ui_topup:{telegram_id}")
        source = AutoSourceConnection(
            owner_id=owner.id,
            telegram_chat_id=SOURCE_CHAT_ID,
            username=username,
            verified_username=verified_username or username,
            username_verified_at=datetime.now(UTC),
            username_stale=stale,
            title="Auto UI channel",
            status=AutoSourceStatus.ACTIVE,
            ingestion_enabled=not stale,
            bot_member_status="member",
            bot_is_member=True,
            membership_observed_at=datetime.now(UTC),
        )
        uow.session.add(source)
        await uow.session.flush()
        return SimpleNamespace(
            id=owner.id,
            telegram_id=owner.telegram_id,
            source_id=source.id,
            source_chat_id=source.telegram_chat_id,
            username=source.username,
        )


async def _send_text(state: FakeState, owner, text: str, locale: str = "en") -> FakeMessage:
    message = FakeMessage(text, owner.telegram_id)
    await handle_auto_text(message, state, user=owner, locale=locale)
    return message


async def _run_callback(
    state: FakeState,
    owner,
    callback_data: AutoCallback,
    *,
    session_factory,
    locale: str = "en",
) -> FakeCallback:
    callback = FakeCallback(callback_data.pack(), owner.telegram_id)
    await handle_auto_callback(
        callback,
        callback_data,
        user=owner,
        session_factory=session_factory,
        locale=locale,
        state=state,
    )
    return callback


async def test_auto_campaign_wizard_full_flow_preview_and_creation(
    clean_db, session_factory
) -> None:
    owner = await _owner_with_source(session_factory)
    state = FakeState()

    callback = await _run_callback(
        state,
        owner,
        auto_callback("create", owner.telegram_id, source_id=owner.source_id),
        session_factory=session_factory,
    )
    assert state.state is AutoStates.waiting_value
    assert state.data["step"] == "title"
    assert translate("advertise.auto.wizard.title", locale="en") in callback.message.edited[-1][0]

    message = await _send_text(state, owner, "")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.title_invalid", locale="en")
    assert state.data["step"] == "title"

    message = await _send_text(state, owner, "Launch")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.budget", locale="en")
    assert state.data["step"] == "budget"
    assert state.data["title"] == "Launch"

    message = await _send_text(state, owner, "0")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.amount_invalid", locale="en")
    assert state.data["step"] == "budget"

    message = await _send_text(state, owner, "200")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.gross", locale="en")
    assert state.data["step"] == "gross"
    assert state.data["budget"] == 200

    message = await _send_text(state, owner, "300")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.amount_invalid", locale="en")
    assert state.data["step"] == "gross"

    message = await _send_text(state, owner, "60")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.expiry", locale="en")
    assert state.data["step"] == "expiry"
    assert state.data["gross"] == 60

    message = await _send_text(state, owner, "0")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.expiry_invalid", locale="en")
    assert state.data["step"] == "expiry"

    message = await _send_text(state, owner, "7")
    assert message.answers[-1][0] == translate("advertise.auto.wizard.premium", locale="en")
    assert state.data["step"] == "premium"
    assert state.data["expiry_days"] == 7

    callback = await _run_callback(
        state,
        owner,
        auto_callback("premium", owner.telegram_id, value="yes"),
        session_factory=session_factory,
    )
    assert state.data["step"] == "countries"
    assert state.data["premium_only"] is True
    assert (
        translate("advertise.auto.wizard.countries", locale="en")
        in (callback.message.edited[-1][0])
    )

    message = await _send_text(state, owner, "ZZ")
    assert message.answers[-1][0] == translate(
        "advertise.auto.wizard.countries_invalid", locale="en"
    )
    assert state.data["step"] == "countries"

    message = await _send_text(state, owner, "RU, KZ")
    expected_preview = render_auto_preview(
        username=owner.username,
        title="Launch",
        budget_total=200,
        gross_cost_per_completion=60,
        locale="en",
        expiry_days=7,
        countries=("RU", "KZ"),
        premium_only=True,
    )
    assert message.answers[-1][0] == expected_preview
    assert state.data["step"] == "preview"
    assert state.data["countries"] == ("RU", "KZ")
    creation_key = state.data["creation_key"]

    callback = await _run_callback(
        state,
        owner,
        auto_callback("confirm", owner.telegram_id),
        session_factory=session_factory,
    )
    assert state.cleared is True
    assert callback.answers[-1][0] is not None
    assert "created and active" in callback.answers[-1][0]
    assert callback.message.edited
    assert "Launch" in callback.message.edited[-1][0]

    async with session_factory() as session:
        campaign = (
            await session.execute(select(Campaign).where(Campaign.creation_key == creation_key))
        ).scalar_one()
        assert campaign.status is CampaignStatus.ACTIVE
        assert campaign.budget_total == 200
        assert campaign.gross_cost_per_completion == 60
        assert campaign.max_completions == 3
        assert campaign.premium_only is True
        assert campaign.content_locale == "en"
        assert campaign.instructions == "Launch"
        assert campaign.expires_at is not None
        assert campaign.target_chat_id == owner.source_chat_id
        auto = (
            await session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign.id)
            )
        ).scalar_one()
        assert auto.is_active is True
        assert auto.source_connection_id == owner.source_id
        countries = list(
            (
                await session.execute(
                    select(CampaignCountry.country_code)
                    .where(CampaignCountry.campaign_id == campaign.id)
                    .order_by(CampaignCountry.country_code)
                )
            ).scalars()
        )
        assert countries == ["KZ", "RU"]


async def test_auto_campaign_wizard_skip_paths_and_premium_no(clean_db, session_factory) -> None:
    owner = await _owner_with_source(session_factory, telegram_id=41002)
    state = FakeState(
        {
            "step": "expiry",
            "source_id": owner.source_id,
            "source_username": owner.username,
            "creation_key": "auto-ui-skip",
            "title": "Skip path",
            "budget": 100,
            "gross": 50,
            "expiry_days": None,
            "premium_only": False,
            "countries": (),
            "content_locale": "en",
        }
    )

    callback = await _run_callback(
        state,
        owner,
        auto_callback("skip", owner.telegram_id),
        session_factory=session_factory,
    )
    assert state.data["step"] == "premium"
    assert state.data["expiry_days"] is None
    assert (
        translate("advertise.auto.wizard.premium", locale="en") in (callback.message.edited[-1][0])
    )

    callback = await _run_callback(
        state,
        owner,
        auto_callback("premium", owner.telegram_id, value="no"),
        session_factory=session_factory,
    )
    assert state.data["step"] == "countries"
    assert state.data["premium_only"] is False
    assert (
        translate("advertise.auto.wizard.countries", locale="en")
        in (callback.message.edited[-1][0])
    )

    callback = await _run_callback(
        state,
        owner,
        auto_callback("skip", owner.telegram_id),
        session_factory=session_factory,
    )
    assert state.data["step"] == "preview"
    assert state.data["countries"] == ()
    preview = callback.message.edited[-1][0]
    assert translate("advertise.auto.preview.expires_none", locale="en") in preview
    assert translate("earn.card.targeting.all", locale="en") in preview
    assert translate("common.no", locale="en") in preview


@pytest.mark.parametrize(
    ("locale", "step", "value", "key"),
    [
        ("ru", "title", "", "advertise.auto.wizard.title_invalid"),
        ("en", "title", "", "advertise.auto.wizard.title_invalid"),
        ("ru", "budget", "0", "advertise.auto.wizard.amount_invalid"),
        ("en", "budget", "0", "advertise.auto.wizard.amount_invalid"),
        ("ru", "gross", "101", "advertise.auto.wizard.amount_invalid"),
        ("en", "gross", "101", "advertise.auto.wizard.amount_invalid"),
        ("ru", "expiry", "0", "advertise.auto.wizard.expiry_invalid"),
        ("en", "expiry", "0", "advertise.auto.wizard.expiry_invalid"),
        ("ru", "countries", "ZZ", "advertise.auto.wizard.countries_invalid"),
        ("en", "countries", "ZZ", "advertise.auto.wizard.countries_invalid"),
    ],
)
async def test_auto_wizard_validation_is_localized(
    locale: str, step: str, value: str, key: str
) -> None:
    owner = SimpleNamespace(telegram_id=41003)
    state = FakeState(
        {
            "step": step,
            "budget": 100,
            "gross": 50,
            "title": "Validation",
            "expiry_days": None,
            "countries": (),
            "premium_only": False,
        }
    )
    message = await _send_text(state, owner, value, locale=locale)
    assert message.answers[-1][0] == translate(key, locale=locale)
    assert state.data["step"] == step


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_auto_preview_includes_all_configured_fields(locale: str) -> None:
    text = render_auto_preview(
        username=SOURCE_USERNAME,
        title="Preview title",
        budget_total=250,
        gross_cost_per_completion=50,
        locale=locale,
        expiry_days=14,
        countries=("RU", "KZ"),
        premium_only=True,
    )
    assert SOURCE_USERNAME in text
    assert "Preview title" in text
    assert "250" in text
    assert "50" in text
    assert "5" in text
    assert "14" in text
    assert country_name("RU", locale) in text
    assert country_name("KZ", locale) in text
    assert translate("common.yes", locale=locale) in text
    assert "advertise." not in text


async def test_stale_source_blocks_create_and_shows_reverification_hint(
    clean_db, session_factory
) -> None:
    owner = await _owner_with_source(
        session_factory,
        telegram_id=41004,
        stale=True,
        verified_username=SOURCE_USERNAME,
    )
    state = FakeState()
    callback = await _run_callback(
        state,
        owner,
        auto_callback("create", owner.telegram_id, source_id=owner.source_id),
        session_factory=session_factory,
        locale="ru",
    )
    assert callback.answers[-1] == (
        translate("advertise.auto.error.source_username_stale", locale="ru"),
        True,
    )
    assert state.state is None
    assert state.cleared is False

    row = AutoSourceRow(
        connection_id=owner.source_id,
        username=owner.username,
        title="Auto UI channel",
        status="active",
        ingestion_enabled=False,
        bot_is_member=True,
        campaign_id=None,
        campaign_status=None,
        campaign_active=False,
        username_safe=False,
        username_stale=True,
    )
    text = render_auto_home([row], "ru")
    assert translate("advertise.auto.source_stale_hint", locale="ru") in text
    assert translate("advertise.auto.status.username_stale", locale="ru") in text
    keyboard = auto_home_keyboard([row], "ru", owner.telegram_id)
    assert all(
        "create" not in (button.callback_data or "")
        for keyboard_row in keyboard.inline_keyboard
        for button in keyboard_row
    )


def test_auto_callbacks_are_owner_bound_fresh_and_value_safe() -> None:
    now = int(time.time())
    fresh = auto_callback("create", 7001, source_id=1, issued=now)
    assert is_valid_auto(fresh, 7001, now)
    assert not is_valid_auto(fresh, 7002, now)

    stale = auto_callback("skip", 7001, issued=now - STALE_CALLBACK_SECONDS - 1)
    assert not is_valid_auto(stale, 7001, now)

    premium = auto_callback("premium", 7001, value="yes", issued=now)
    assert premium.value == "yes"
    assert is_valid_auto(premium, 7001, now)
    with pytest.raises(ValueError):
        auto_callback("premium", 7001, value="maybe")
    with pytest.raises(ValueError):
        auto_callback("skip", 7001, value="unexpected")

    forged = AutoCallback(action="create", source_id=1, owner=7001, issued=now, value="unexpected")
    assert not is_valid_auto(forged, 7001, now)
