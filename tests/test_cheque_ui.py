"""Phase 8 cheque UI tests: screens, callbacks, wizard, claim, and cancel."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

from db_helpers import fund_from_clearing, make_user, make_user_account
from pr_point.application.cheques import (
    ChequeDraft,
    ChequePreview,
    ChequeService,
    ChequeView,
)
from pr_point.bot.callbacks import (
    STALE_CALLBACK_SECONDS,
    ChequeClaimCallback,
    cheque_callback,
    cheque_claim_callback,
    cheque_wizard_callback,
    is_valid_cheque,
    is_valid_cheque_claim,
    is_valid_cheque_wizard,
)
from pr_point.bot.handlers.cheques import (
    _codec,
    _deep_link,
    handle_cheque_callback,
    handle_cheque_claim,
    handle_cheque_wizard_callback,
    handle_cheque_wizard_text,
    send_claim_preview,
)
from pr_point.bot.handlers.menu import handle_menu_text
from pr_point.bot.menu import menu_label
from pr_point.bot.screens import (
    cheque_claim_keyboard,
    render_cheque_claim_preview,
    render_cheque_detail,
    render_cheque_preview,
    render_cheques_home,
)
from pr_point.core.cheque_tokens import ChequeTokenCodec
from pr_point.core.config import Settings
from pr_point.domain.enums import ChequeStatus
from pr_point.infrastructure.db.models.cheque import Cheque
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

SECRET = "ui-cheque-secret-" + "z" * 32
CODEC = ChequeTokenCodec(SECRET)
SETTINGS = Settings(_env_file=None, cheque_secret=SECRET)


class FakeMessage:
    def __init__(self, text: str | None = None, from_user=None) -> None:
        self.text = text
        self.from_user = from_user
        self.answers: list[tuple[str, object]] = []
        self.edited: list[tuple[str, object]] = []

    async def answer(self, text: str, reply_markup=None, **kwargs) -> None:
        self.answers.append((text, reply_markup))

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.edited.append((text, reply_markup))


class FakeTelegramUser:
    """Stand-in for ``aiogram.types.User``: ``id`` is the Telegram id."""

    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id
        self.telegram_id = telegram_id


class FakeUser:
    """Stand-in for the persisted ``User`` row: ``id`` is the internal id."""

    def __init__(self, user_id: int, telegram_id: int, locale: str = "en") -> None:
        self.id = user_id
        self.telegram_id = telegram_id
        self.locale = locale


class FakeCallback:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeTelegramUser(telegram_id)
        self.message = FakeMessage(from_user=self.from_user)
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


def view(
    *,
    cheque_id: int = 41,
    status: ChequeStatus = ChequeStatus.ACTIVE,
    activation_count: int = 0,
    activation_limit: int = 2,
    amount_total: int = 100,
) -> ChequeView:
    per_activation = amount_total // activation_limit
    remaining = (activation_limit - activation_count) * per_activation
    return ChequeView(
        cheque_id=cheque_id,
        creator_id=7,
        amount_total=amount_total,
        activation_limit=activation_limit,
        activation_count=activation_count,
        amount_per_activation=per_activation,
        status=status,
        expires_at=datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        code="a" * 32,
        remaining_amount=remaining,
        remaining_activations=activation_limit - activation_count,
    )


def test_cheque_callback_validation() -> None:
    now = int(time.time())
    good = cheque_callback("open", 7001, cheque_id=5)
    assert is_valid_cheque(good, 7001)
    assert not is_valid_cheque(good, 7002)
    stale = cheque_callback("open", 7001, cheque_id=5, issued=now - STALE_CALLBACK_SECONDS - 1)
    assert not is_valid_cheque(stale, 7001)

    wizard = cheque_wizard_callback("confirm", 7001)
    assert is_valid_cheque_wizard(wizard, 7001)
    assert not is_valid_cheque_wizard(wizard, 7002)

    claim = cheque_claim_callback(5, "a" * 24, 7001)
    assert is_valid_cheque_claim(claim, 7001)
    assert not is_valid_cheque_claim(claim, 7002)
    assert not is_valid_cheque_claim(
        ChequeClaimCallback(cheque_id=5, token="short", owner=7001, issued=now), 7001
    )


def test_deep_link_keeps_legacy_format_and_adds_version_hint() -> None:
    code = "a" * 32
    assert _deep_link("testbot", code) == f"https://t.me/testbot?start=cheque_{code}"
    assert _deep_link("testbot", code, 0) == f"https://t.me/testbot?start=cheque_{code}"
    assert _deep_link("testbot", code, 2) == f"https://t.me/testbot?start=cheque_2_{code}"
    longest = _deep_link("testbot", code, 65535)
    assert longest is not None
    payload = longest.split("start=", 1)[1]
    assert payload == f"cheque_65535_{code}"
    assert len(payload) <= 64
    assert _deep_link("testbot", None) is None
    assert _deep_link("testbot", "") is None


def test_handler_codec_uses_configured_active_version() -> None:
    settings = Settings(
        _env_file=None,
        cheque_secret=SECRET,
        cheque_keys={2: "v2-" + "q" * 32},
        cheque_active_key_version=2,
    )
    codec = _codec(settings)
    assert codec is not None
    assert codec.active_version == 2
    assert codec.key_versions == (0, 2)


def test_cheque_screens_render_amounts_and_status() -> None:
    home = render_cheques_home("en")
    assert "Cheques" in home
    preview = ChequePreview(
        amount_total=100,
        activation_limit=4,
        amount_per_activation=25,
        expires_at=datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
    )
    text = render_cheque_preview(preview, 100, 4, "en")
    assert "25 Points" in text and "4" in text

    detail = render_cheque_detail(view(), deep_link="https://t.me/bot?start=cheque_x", locale="en")
    assert "Cheque #41" in detail
    assert "https://t.me/bot?start=cheque_x" in detail

    claim_text = render_cheque_claim_preview(view(status=ChequeStatus.PARTIALLY_CLAIMED), "en")
    assert "50 Points" in claim_text


def test_claim_keyboard_does_not_contain_the_bearer_code() -> None:
    markup = cheque_claim_keyboard(5, "b" * 24, "en", 7001)
    packed = markup.inline_keyboard[0][0].callback_data
    assert "b" * 24 in packed
    assert "a" * 32 not in packed


async def _fund(session, user_id: int, amount: int) -> int:
    account_id = await make_user_account(session, user_id)
    await fund_from_clearing(
        session, account_id, amount, key=f"cheque-ui-fund:{user_id}:{uuid.uuid4()}"
    )
    return account_id


async def _create_cheque(
    session_factory, creator_id: int, amount: int, limit: int
) -> tuple[int, str, int]:
    async with UnitOfWork(session_factory) as uow:
        created = await ChequeService(uow.session, codec=CODEC).create_cheque(
            creator_id, ChequeDraft(amount_total=amount, activation_limit=limit)
        )
        return created.cheque.id, created.code, created.cheque.escrow_account_id


async def test_menu_opens_cheque_home(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        user = await make_user(uow.session, 7101)
        user_id, telegram_id = user.id, user.telegram_id

    message = FakeMessage(
        menu_label("menu.cheques", "en"), from_user=FakeUser(user_id, telegram_id)
    )
    await handle_menu_text(
        message,
        user=FakeUser(user_id, telegram_id),
        session_factory=session_factory,
        locale="en",
    )
    assert "Create a cheque" in message.answers[0][0]
    assert message.answers[0][1] is not None


async def test_creation_wizard_funds_cheque_and_shows_link(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 7201)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id, telegram_id = creator.id, creator.telegram_id

    user = FakeUser(creator_id, telegram_id)
    state = FakeState()
    callback = FakeCallback(telegram_id)
    await handle_cheque_callback(
        callback,
        cheque_callback("new", telegram_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        state=state,
        settings=SETTINGS,
        bot_username="testbot",
    )
    assert state.data["step"] == "amount"
    code = CODEC.unseal_from_state(state.data["code_sealed"])
    assert code not in repr(state.data)

    await handle_cheque_wizard_text(
        FakeMessage("100", from_user=user),
        user=user,
        session_factory=session_factory,
        locale="en",
        state=state,
        settings=SETTINGS,
    )
    assert state.data["step"] == "activations"
    preview_message = FakeMessage("2", from_user=user)
    await handle_cheque_wizard_text(
        preview_message,
        user=user,
        session_factory=session_factory,
        locale="en",
        state=state,
        settings=SETTINGS,
    )
    assert state.data["step"] == "preview"
    assert "50 Points" in preview_message.answers[-1][0]

    await handle_cheque_wizard_callback(
        callback,
        cheque_wizard_callback("confirm", telegram_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        state=state,
        settings=SETTINGS,
        bot_username="testbot",
    )
    created_text = callback.message.edited[-1][0]
    assert "https://t.me/testbot?start=cheque_" in created_text
    assert code in created_text

    async with session_factory() as session:
        cheque = (
            (await session.execute(Cheque.__table__.select().order_by(Cheque.id.desc()).limit(1)))
            .mappings()
            .one()
        )
        assert cheque["amount_total"] == 100
        assert cheque["activation_limit"] == 2
        assert cheque["status"] == ChequeStatus.ACTIVE
        escrow = await session.get(WalletAccount, cheque["escrow_account_id"])
        assert escrow is not None and escrow.balance == 100
        creator_account = await session.get(WalletAccount, creator_account_id)
        assert creator_account is not None and creator_account.balance == 0


async def test_duplicate_confirm_does_not_double_fund(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 7301)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id, telegram_id = creator.id, creator.telegram_id

    user = FakeUser(creator_id, telegram_id)
    state = FakeState(
        {
            "step": "preview",
            "amount_total": 100,
            "activation_limit": 2,
            "code_sealed": CODEC.seal_for_state("a" * 32),
            "telegram_id": telegram_id,
        }
    )
    callback = FakeCallback(telegram_id)
    await handle_cheque_wizard_callback(
        callback,
        cheque_wizard_callback("confirm", telegram_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        state=state,
        settings=SETTINGS,
        bot_username="testbot",
    )
    second = FakeState(
        {
            "step": "preview",
            "amount_total": 100,
            "activation_limit": 2,
            "code_sealed": CODEC.seal_for_state("a" * 32),
            "telegram_id": telegram_id,
        }
    )
    await handle_cheque_wizard_callback(
        callback,
        cheque_wizard_callback("confirm", telegram_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        state=second,
        settings=SETTINGS,
        bot_username="testbot",
    )

    async with session_factory() as session:
        count = (await session.execute(Cheque.__table__.select())).all()
        assert len(count) == 1
        creator_account = await session.get(WalletAccount, creator_account_id)
        assert creator_account is not None and creator_account.balance == 0


async def test_claim_preview_then_claim_callback_credits_once(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 7401)
        claimant = await make_user(uow.session, 7402)
        await _fund(uow.session, creator.id, 100)
        creator_id = creator.id
        claimant_id, claimant_telegram_id = claimant.id, claimant.telegram_id

    cheque_id, code, escrow_id = await _create_cheque(session_factory, creator_id, 100, 2)

    claimant_user = FakeUser(claimant_id, claimant_telegram_id)
    preview_message = FakeMessage(from_user=FakeTelegramUser(claimant_telegram_id))
    await send_claim_preview(
        preview_message,
        claimant_user,
        code,
        "en",
        session_factory,
        SETTINGS,
    )
    assert "50 Points" in preview_message.answers[-1][0]
    packed = preview_message.answers[-1][1].inline_keyboard[0][0].callback_data
    claim_data = ChequeClaimCallback.unpack(packed)
    assert claim_data.cheque_id == cheque_id

    callback = FakeCallback(claimant_telegram_id)
    await handle_cheque_claim(
        callback,
        claim_data,
        user=claimant_user,
        session_factory=session_factory,
        locale="en",
        settings=SETTINGS,
    )
    assert callback.message.edited, callback.answers

    await handle_cheque_claim(
        callback,
        claim_data,
        user=claimant_user,
        session_factory=session_factory,
        locale="en",
        settings=SETTINGS,
    )
    assert "already claimed" in callback.message.edited[-1][0]

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None and cheque.activation_count == 1
        escrow = await session.get(WalletAccount, escrow_id)
        assert escrow is not None and escrow.balance == 50


async def test_claim_rejects_token_bound_to_another_user(clean_db, session_factory) -> None:
    issued = int(time.time())
    token_for_alice = CODEC.claim_token(cheque_id=5, user_id=1, issued=issued)
    callback = FakeCallback(7002)
    forged = ChequeClaimCallback(cheque_id=5, token=token_for_alice, owner=7002, issued=issued)
    await handle_cheque_claim(
        callback,
        forged,
        user=FakeUser(2, 7002),
        session_factory=session_factory,
        locale="en",
        settings=SETTINGS,
    )
    assert callback.answers[-1][0] == ("This screen has expired. The menu was refreshed.")
    assert callback.message.edited == []


async def test_cancel_confirm_refunds_unclaimed_remainder(clean_db, session_factory) -> None:
    async with UnitOfWork(session_factory) as uow:
        creator = await make_user(uow.session, 7501)
        claimant = await make_user(uow.session, 7502)
        creator_account_id = await _fund(uow.session, creator.id, 100)
        creator_id, telegram_id = creator.id, creator.telegram_id
        claimant_id = claimant.id

    cheque_id, code, escrow_id = await _create_cheque(session_factory, creator_id, 100, 2)
    async with UnitOfWork(session_factory) as uow:
        await ChequeService(uow.session, codec=CODEC).claim_by_code(code, user_id=claimant_id)

    user = FakeUser(creator_id, telegram_id)
    callback = FakeCallback(telegram_id)
    await handle_cheque_callback(
        callback,
        cheque_callback("cancel", telegram_id, cheque_id=cheque_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        settings=SETTINGS,
    )
    assert "returned to you" in callback.message.edited[-1][0]

    await handle_cheque_callback(
        callback,
        cheque_callback("cancel_confirm", telegram_id, cheque_id=cheque_id),
        user=user,
        session_factory=session_factory,
        locale="en",
        settings=SETTINGS,
    )
    assert "Refunded 50 Points" in callback.answers[-1][0]
    assert "Cheque #" in callback.message.edited[-1][0]

    async with session_factory() as session:
        cheque = await session.get(Cheque, cheque_id)
        assert cheque is not None and cheque.status is ChequeStatus.CANCELLED
        escrow = await session.get(WalletAccount, escrow_id)
        assert escrow is not None and escrow.balance == 0
        creator_account = await session.get(WalletAccount, creator_account_id)
        assert creator_account is not None and creator_account.balance == 50
