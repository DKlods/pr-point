"""Register all user-facing routers."""

from aiogram import Dispatcher, F, Router
from aiogram.filters import Command, CommandStart, StateFilter

from pr_point.bot.callbacks import (
    AdvertiseCallback,
    AutoCallback,
    ChequeCallback,
    ChequeClaimCallback,
    ChequeWizardCallback,
    CountrySelectCallback,
    EarnPageCallback,
    HistoryCallback,
    LocaleCallback,
    MandatoryCallback,
    NavCallback,
    PayCallback,
    ReportReasonCallback,
    ReportSkipCallback,
    SubmissionReviewCallback,
    TaskActionCallback,
    ViewConfirmCallback,
    WizardCallback,
)


def setup_routers(dispatcher: Dispatcher) -> None:
    """Create fresh routers per dispatcher so tests can build several safely."""
    from pr_point.bot.handlers import (
        advertise,
        auto_channels,
        cheques,
        earn,
        mandatory,
        menu,
        payments,
        start,
    )

    start_router = Router(name="start")
    start_router.message.register(start.handle_start, CommandStart())

    earn_router = Router(name="earn")
    earn_router.message_reaction.register(earn.handle_message_reaction)
    earn_router.message_reaction_count.register(earn.handle_message_reaction_count)
    earn_router.my_chat_member.register(earn.handle_my_chat_member)
    earn_router.callback_query.register(earn.handle_earn_page, EarnPageCallback.filter())
    earn_router.callback_query.register(earn.handle_task_action, TaskActionCallback.filter())
    earn_router.callback_query.register(earn.handle_view_confirm, ViewConfirmCallback.filter())
    earn_router.callback_query.register(
        earn.handle_submission_review, SubmissionReviewCallback.filter()
    )
    earn_router.callback_query.register(earn.handle_country_select, CountrySelectCallback.filter())
    earn_router.callback_query.register(earn.handle_report_reason, ReportReasonCallback.filter())
    earn_router.callback_query.register(earn.handle_report_skip, ReportSkipCallback.filter())
    # A report comment may be any message type; the state filter keeps this
    # handler from swallowing ordinary chat while no report is in progress.
    earn_router.message.register(
        earn.handle_report_comment, StateFilter(earn.EarnStates.waiting_report_comment)
    )
    earn_router.message.register(
        earn.handle_screenshot, StateFilter(earn.EarnStates.waiting_screenshot)
    )

    menu_router = Router(name="menu")
    menu_router.message.register(menu.handle_menu_text)
    menu_router.callback_query.register(menu.handle_nav, NavCallback.filter())
    menu_router.callback_query.register(menu.handle_history, HistoryCallback.filter())
    menu_router.callback_query.register(menu.handle_locale, LocaleCallback.filter())

    advertise_router = Router(name="advertise")
    advertise_router.callback_query.register(
        advertise.handle_advertise_callback, AdvertiseCallback.filter()
    )
    advertise_router.callback_query.register(
        advertise.handle_wizard_callback, WizardCallback.filter()
    )
    advertise_router.message.register(
        advertise.handle_wizard_text, StateFilter(advertise.AdvertiseStates.waiting_value)
    )

    auto_router = Router(name="auto_channels")
    auto_router.callback_query.register(auto_channels.handle_auto_callback, AutoCallback.filter())
    auto_router.message.register(
        auto_channels.handle_auto_text,
        StateFilter(auto_channels.AutoStates.waiting_value),
    )

    cheque_router = Router(name="cheques")
    cheque_router.callback_query.register(cheques.handle_cheque_callback, ChequeCallback.filter())
    cheque_router.callback_query.register(
        cheques.handle_cheque_wizard_callback, ChequeWizardCallback.filter()
    )
    cheque_router.callback_query.register(cheques.handle_cheque_claim, ChequeClaimCallback.filter())
    cheque_router.message.register(
        cheques.handle_cheque_wizard_text,
        StateFilter(cheques.ChequeStates.waiting_value),
    )

    payments_router = Router(name="payments")
    payments_router.pre_checkout_query.register(payments.handle_pre_checkout_query)
    payments_router.message.register(payments.handle_successful_payment, F.successful_payment)
    payments_router.message.register(payments.handle_topup_command, Command("topup"))
    payments_router.message.register(payments.handle_paysupport_command, Command("paysupport"))
    payments_router.callback_query.register(payments.handle_pay_callback, PayCallback.filter())

    mandatory_router = Router(name="mandatory")
    mandatory_router.callback_query.register(
        mandatory.handle_mandatory_callback, MandatoryCallback.filter()
    )
    mandatory_router.message.register(
        mandatory.handle_mandatory_text,
        StateFilter(
            mandatory.MandatoryStates.waiting_target,
            mandatory.MandatoryStates.waiting_invite_link,
        ),
    )

    # /start and the stateful report handler must run before the catch-all menu.
    dispatcher.include_router(start_router)
    dispatcher.include_router(earn_router)
    dispatcher.include_router(advertise_router)
    dispatcher.include_router(auto_router)
    dispatcher.include_router(cheque_router)
    dispatcher.include_router(payments_router)
    dispatcher.include_router(mandatory_router)
    dispatcher.include_router(menu_router)
