"""Opaque inline-callback payloads with ownership and staleness checks.

Every internal action and screen name is language-neutral. Localized labels are
looked up at render time and are never used as callback identifiers.
"""

from __future__ import annotations

import re
import secrets
import time

from aiogram.filters.callback_data import CallbackData

from pr_point.application.campaigns import SUPPORTED_TASK_TYPES
from pr_point.application.earn import COUNTRY_CHOICES, REPORT_REASONS
from pr_point.core.cheque_tokens import CHEQUE_CLAIM_TOKEN_LENGTH
from pr_point.core.locales import SUPPORTED_LOCALES
from pr_point.core.security import VIEW_CONFIRM_TOKEN_LENGTH
from pr_point.domain.policies import (
    MAX_CALLBACK_FUTURE_SKEW_SECONDS,
    STALE_CALLBACK_SECONDS,
    SUBMISSION_REVIEW_CALLBACK_SECONDS,
)

_FUTURE_SKEW_SECONDS = MAX_CALLBACK_FUTURE_SKEW_SECONDS

SCREENS: frozenset[str] = frozenset(
    {
        "account",
        "history",
        "referral",
        "levels",
        "language",
        "menu",
        "earn",
        "earn_channel",
        "earn_group",
        "earn_view_post",
        "earn_reaction",
        "earn_bot_action",
        "earn_web_app",
        "earn_premium_boost",
        "country",
        "advertise",
        "my_campaigns",
        "topup",
        "mandatory",
    }
)
EARN_CATEGORIES: frozenset[str] = frozenset(
    {
        "channel",
        "group",
        "view_post",
        "reaction",
        "bot_action",
        "web_app",
        "premium_boost",
    }
)
TASK_ACTIONS: frozenset[str] = frozenset(
    {"view", "start", "check", "submit", "hide", "report", "back"}
)
REVIEW_ACTIONS: frozenset[str] = frozenset({"approve", "reject", "reasons"})
REJECTION_REASONS: frozenset[str] = frozenset(
    {
        "not_completed",
        "wrong_target",
        "unreadable",
        "duplicate_evidence",
        "policy_violation",
        "other",
    }
)
ADVERTISE_ACTIONS: frozenset[str] = frozenset(
    {
        "home",
        "new",
        "list",
        "open",
        "pause",
        "resume",
        "cancel",
        "cancel_confirm",
        "back",
    }
)
AUTO_ACTIONS: frozenset[str] = frozenset(
    {"home", "connect", "create", "confirm", "open", "back", "premium", "skip", "wizard_back"}
)
WIZARD_ACTIONS: frozenset[str] = frozenset(
    {"type", "premium", "verification", "skip", "back", "cancel", "confirm"}
)
CHEQUE_ACTIONS: frozenset[str] = frozenset(
    {"home", "new", "list", "open", "cancel", "cancel_confirm", "back"}
)
CHEQUE_WIZARD_ACTIONS: frozenset[str] = frozenset({"back", "cancel", "confirm"})
PAY_ACTIONS: frozenset[str] = frozenset({"home", "buy"})
MANDATORY_ACTIONS: frozenset[str] = frozenset(
    {
        "home",
        "add_channel",
        "add_group",
        "open",
        "check",
        "pause",
        "resume",
        "remove",
        "remove_confirm",
        "invite",
        "invite_clear",
        "required",
        "optional",
        "up",
        "down",
        "item_remove",
        "item_add",
        "config_pause",
        "config_resume",
        "history",
        "verify",
        "back",
    }
)
TASK_TYPE_VALUES: frozenset[str] = frozenset(task.value for task in SUPPORTED_TASK_TYPES)
VERIFICATION_VALUES: frozenset[str] = frozenset({"automatic", "manual"})
_VIEW_TOKEN_RE = re.compile(rf"^[0-9a-f]{{{VIEW_CONFIRM_TOKEN_LENGTH}}}$")
_PAY_REQUEST_RE = re.compile(r"^[0-9a-f]{8}$")


class NavCallback(CallbackData, prefix="nav"):
    screen: str
    owner: int
    issued: int


class LocaleCallback(CallbackData, prefix="loc"):
    locale: str
    owner: int
    issued: int


class HistoryCallback(CallbackData, prefix="hist"):
    page: int
    owner: int
    issued: int


class EarnPageCallback(CallbackData, prefix="ep"):
    category: str
    page: int
    owner: int
    issued: int


class TaskActionCallback(CallbackData, prefix="ta"):
    action: str
    task_id: int
    category: str
    page: int
    owner: int
    issued: int


class ReportReasonCallback(CallbackData, prefix="rr"):
    task_id: int
    reason: str
    category: str
    page: int
    owner: int
    issued: int


class CountrySelectCallback(CallbackData, prefix="cs"):
    code: str
    owner: int
    issued: int


class ReportSkipCallback(CallbackData, prefix="rs"):
    owner: int
    issued: int


class ViewConfirmCallback(CallbackData, prefix="vc"):
    attempt_id: int
    token: str
    page: int
    issued: int


class SubmissionReviewCallback(CallbackData, prefix="sr"):
    action: str
    submission_id: int
    reason: str
    owner: int
    issued: int


class AdvertiseCallback(CallbackData, prefix="adv"):
    action: str
    campaign_id: int
    page: int
    owner: int
    issued: int


class WizardCallback(CallbackData, prefix="wz"):
    action: str
    value: str
    owner: int
    issued: int


class AutoCallback(CallbackData, prefix="autoui"):
    action: str
    source_id: int
    owner: int
    issued: int
    value: str = ""


class ChequeCallback(CallbackData, prefix="chq"):
    action: str
    cheque_id: int
    page: int
    owner: int
    issued: int


class ChequeWizardCallback(CallbackData, prefix="chw"):
    action: str
    owner: int
    issued: int


class ChequeClaimCallback(CallbackData, prefix="cq"):
    """A claim button never carries the bearer code, only a bound token."""

    cheque_id: int
    token: str
    owner: int
    issued: int


class PayCallback(CallbackData, prefix="pay"):
    action: str
    package_id: int
    owner: int
    issued: int
    request: str = ""


class MandatoryCallback(CallbackData, prefix="mnd"):
    action: str
    ref: int
    owner: int
    issued: int


def issued_now() -> int:
    return int(time.time())


def nav_callback(screen: str, telegram_id: int, *, issued: int | None = None) -> NavCallback:
    if screen not in SCREENS:
        raise ValueError(f"unknown screen: {screen}")
    return NavCallback(
        screen=screen,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def locale_callback(locale: str, telegram_id: int, *, issued: int | None = None) -> LocaleCallback:
    if locale not in SUPPORTED_LOCALES:
        raise ValueError(f"unsupported locale: {locale}")
    return LocaleCallback(
        locale=locale,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def history_callback(page: int, telegram_id: int, *, issued: int | None = None) -> HistoryCallback:
    return HistoryCallback(
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def pay_callback(
    action: str,
    telegram_id: int,
    *,
    package_id: int = 0,
    request: str | None = None,
    issued: int | None = None,
) -> PayCallback:
    if action not in PAY_ACTIONS:
        raise ValueError(f"unknown pay action: {action}")
    if package_id < 0:
        raise ValueError("invalid package id")
    if action == "buy" and package_id <= 0:
        raise ValueError("a buy action requires a package id")
    if request is not None and not _PAY_REQUEST_RE.match(request):
        raise ValueError("invalid purchase request token")
    return PayCallback(
        action=action,
        package_id=package_id,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
        # One token per rendered button. Re-delivery of the same callback keeps
        # it; opening the screen again mints a new one.
        request=request if request is not None else secrets.token_hex(4),
    )


def earn_page_callback(
    category: str,
    page: int,
    telegram_id: int,
    *,
    issued: int | None = None,
) -> EarnPageCallback:
    if category not in EARN_CATEGORIES:
        raise ValueError(f"unknown category: {category}")
    return EarnPageCallback(
        category=category,
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def task_action_callback(
    action: str,
    task_id: int,
    category: str,
    page: int,
    telegram_id: int,
    *,
    issued: int | None = None,
) -> TaskActionCallback:
    if action not in TASK_ACTIONS:
        raise ValueError(f"unknown task action: {action}")
    if category not in EARN_CATEGORIES:
        raise ValueError(f"unknown category: {category}")
    return TaskActionCallback(
        action=action,
        task_id=task_id,
        category=category,
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def report_reason_callback(
    task_id: int,
    reason: str,
    category: str,
    page: int,
    telegram_id: int,
    *,
    issued: int | None = None,
) -> ReportReasonCallback:
    if reason not in REPORT_REASONS:
        raise ValueError(f"unknown report reason: {reason}")
    if category not in EARN_CATEGORIES:
        raise ValueError(f"unknown category: {category}")
    return ReportReasonCallback(
        task_id=task_id,
        reason=reason,
        category=category,
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def country_callback(
    code: str, telegram_id: int, *, issued: int | None = None
) -> CountrySelectCallback:
    if code not in COUNTRY_CHOICES:
        raise ValueError(f"unknown country: {code}")
    return CountrySelectCallback(
        code=code,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def report_skip_callback(telegram_id: int, *, issued: int | None = None) -> ReportSkipCallback:
    return ReportSkipCallback(
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def view_confirm_callback(
    attempt_id: int,
    token: str,
    *,
    page: int = 1,
    issued: int | None = None,
) -> ViewConfirmCallback:
    if attempt_id <= 0 or not _VIEW_TOKEN_RE.match(token):
        raise ValueError("invalid view confirmation callback")
    return ViewConfirmCallback(
        attempt_id=attempt_id,
        token=token,
        page=max(1, page),
        issued=issued_now() if issued is None else issued,
    )


def submission_review_callback(
    action: str,
    submission_id: int,
    reviewer_telegram_id: int,
    *,
    reason: str = "",
    issued: int | None = None,
) -> SubmissionReviewCallback:
    if action not in REVIEW_ACTIONS:
        raise ValueError(f"unknown review action: {action}")
    if submission_id <= 0:
        raise ValueError("invalid submission id")
    if action == "reject" and reason not in REJECTION_REASONS:
        raise ValueError(f"unknown rejection reason: {reason}")
    if action != "reject" and reason:
        raise ValueError("only a rejection carries a reason")
    return SubmissionReviewCallback(
        action=action,
        submission_id=submission_id,
        reason=reason,
        owner=reviewer_telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def advertise_callback(
    action: str,
    telegram_id: int,
    *,
    campaign_id: int = 0,
    page: int = 1,
    issued: int | None = None,
) -> AdvertiseCallback:
    if action not in ADVERTISE_ACTIONS:
        raise ValueError(f"unknown advertise action: {action}")
    if campaign_id < 0:
        raise ValueError("invalid campaign id")
    return AdvertiseCallback(
        action=action,
        campaign_id=campaign_id,
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def auto_callback(
    action: str,
    telegram_id: int,
    *,
    source_id: int = 0,
    value: str = "",
    issued: int | None = None,
) -> AutoCallback:
    if action not in AUTO_ACTIONS:
        raise ValueError(f"unknown auto action: {action}")
    if source_id < 0:
        raise ValueError("invalid source id")
    if action == "premium" and value not in {"yes", "no"}:
        raise ValueError(f"unknown auto premium choice: {value}")
    if action != "premium" and value:
        raise ValueError("only premium carries a value")
    return AutoCallback(
        action=action,
        source_id=source_id,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
        value=value,
    )


def cheque_callback(
    action: str,
    telegram_id: int,
    *,
    cheque_id: int = 0,
    page: int = 1,
    issued: int | None = None,
) -> ChequeCallback:
    if action not in CHEQUE_ACTIONS:
        raise ValueError(f"unknown cheque action: {action}")
    if cheque_id < 0:
        raise ValueError("invalid cheque id")
    return ChequeCallback(
        action=action,
        cheque_id=cheque_id,
        page=max(1, page),
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def cheque_wizard_callback(
    action: str, telegram_id: int, *, issued: int | None = None
) -> ChequeWizardCallback:
    if action not in CHEQUE_WIZARD_ACTIONS:
        raise ValueError(f"unknown cheque wizard action: {action}")
    return ChequeWizardCallback(
        action=action,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def cheque_claim_callback(
    cheque_id: int,
    token: str,
    telegram_id: int,
    *,
    issued: int | None = None,
) -> ChequeClaimCallback:
    if cheque_id <= 0:
        raise ValueError("invalid cheque id")
    if len(token) != CHEQUE_CLAIM_TOKEN_LENGTH:
        raise ValueError("invalid claim token")
    return ChequeClaimCallback(
        cheque_id=cheque_id,
        token=token,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def wizard_callback(
    action: str,
    telegram_id: int,
    *,
    value: str = "",
    issued: int | None = None,
) -> WizardCallback:
    if action not in WIZARD_ACTIONS:
        raise ValueError(f"unknown wizard action: {action}")
    if action == "type" and value not in TASK_TYPE_VALUES:
        raise ValueError(f"unknown task type: {value}")
    if action == "premium" and value not in {"yes", "no"}:
        raise ValueError(f"unknown premium choice: {value}")
    if action == "verification" and value not in VERIFICATION_VALUES:
        raise ValueError(f"unknown verification choice: {value}")
    if action not in {"type", "premium", "verification"} and value:
        raise ValueError("only type, premium and verification carry a value")
    return WizardCallback(
        action=action,
        value=value,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def _fresh(issued: int, now: int, max_age_seconds: int = STALE_CALLBACK_SECONDS) -> bool:
    age = now - issued
    return -_FUTURE_SKEW_SECONDS <= age <= max_age_seconds


def _owned_and_fresh(
    owner: int,
    issued: int,
    actor: int,
    now: int | None,
    *,
    max_age_seconds: int = STALE_CALLBACK_SECONDS,
) -> bool:
    current = issued_now() if now is None else now
    return owner == actor and _fresh(issued, current, max_age_seconds)


def is_valid_nav(callback: NavCallback, actor_telegram_id: int, now: int | None = None) -> bool:
    return callback.screen in SCREENS and _owned_and_fresh(
        callback.owner, callback.issued, actor_telegram_id, now
    )


def is_valid_locale(
    callback: LocaleCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return callback.locale in SUPPORTED_LOCALES and _owned_and_fresh(
        callback.owner, callback.issued, actor_telegram_id, now
    )


def is_valid_history(
    callback: HistoryCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return callback.page >= 1 and _owned_and_fresh(
        callback.owner, callback.issued, actor_telegram_id, now
    )


def is_valid_pay(callback: PayCallback, actor_telegram_id: int, now: int | None = None) -> bool:
    return (
        callback.action in PAY_ACTIONS
        and (callback.action != "buy" or callback.package_id > 0)
        and (callback.action != "buy" or bool(_PAY_REQUEST_RE.match(callback.request)))
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_earn_page(
    callback: EarnPageCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return (
        callback.category in EARN_CATEGORIES
        and callback.page >= 1
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_task_action(
    callback: TaskActionCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return (
        callback.action in TASK_ACTIONS
        and callback.category in EARN_CATEGORIES
        and callback.task_id > 0
        and callback.page >= 1
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_report_reason(
    callback: ReportReasonCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return (
        callback.reason in REPORT_REASONS
        and callback.category in EARN_CATEGORIES
        and callback.task_id > 0
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_country(
    callback: CountrySelectCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return callback.code in COUNTRY_CHOICES and _owned_and_fresh(
        callback.owner, callback.issued, actor_telegram_id, now
    )


def is_valid_report_skip(
    callback: ReportSkipCallback, actor_telegram_id: int, now: int | None = None
) -> bool:
    return _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)


def is_valid_view_confirm(callback: ViewConfirmCallback, now: int | None = None) -> bool:
    return (
        callback.attempt_id > 0
        and callback.page >= 1
        and bool(_VIEW_TOKEN_RE.match(callback.token))
        and _fresh(callback.issued, issued_now() if now is None else now)
    )


def is_valid_submission_review(
    callback: SubmissionReviewCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    if callback.action not in REVIEW_ACTIONS or callback.submission_id <= 0:
        return False
    if callback.action == "reject" and callback.reason not in REJECTION_REASONS:
        return False
    if callback.action != "reject" and callback.reason:
        return False
    return _owned_and_fresh(
        callback.owner,
        callback.issued,
        actor_telegram_id,
        now,
        max_age_seconds=SUBMISSION_REVIEW_CALLBACK_SECONDS,
    )


def is_valid_advertise(
    callback: AdvertiseCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    return (
        callback.action in ADVERTISE_ACTIONS
        and callback.campaign_id >= 0
        and callback.page >= 1
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_auto(
    callback: AutoCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    if callback.action not in AUTO_ACTIONS or callback.source_id < 0:
        return False
    if callback.action == "premium":
        if callback.value not in {"yes", "no"}:
            return False
    elif callback.value:
        return False
    return _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)


def is_valid_wizard(
    callback: WizardCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    if callback.action not in WIZARD_ACTIONS:
        return False
    if callback.action == "type" and callback.value not in TASK_TYPE_VALUES:
        return False
    if callback.action == "premium" and callback.value not in {"yes", "no"}:
        return False
    if callback.action == "verification" and callback.value not in VERIFICATION_VALUES:
        return False
    if callback.action not in {"type", "premium", "verification"} and callback.value:
        return False
    return _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)


def is_valid_cheque(
    callback: ChequeCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    return (
        callback.action in CHEQUE_ACTIONS
        and callback.cheque_id >= 0
        and callback.page >= 1
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def is_valid_cheque_wizard(
    callback: ChequeWizardCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    return callback.action in CHEQUE_WIZARD_ACTIONS and _owned_and_fresh(
        callback.owner, callback.issued, actor_telegram_id, now
    )


def is_valid_cheque_claim(
    callback: ChequeClaimCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    """Structural and ownership check only; the handler verifies the HMAC."""
    return (
        callback.cheque_id > 0
        and len(callback.token) == CHEQUE_CLAIM_TOKEN_LENGTH
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )


def mandatory_callback(
    action: str,
    telegram_id: int,
    *,
    ref: int = 0,
    issued: int | None = None,
) -> MandatoryCallback:
    if action not in MANDATORY_ACTIONS:
        raise ValueError(f"unknown mandatory-subscription action: {action}")
    if ref < 0:
        raise ValueError("invalid mandatory-subscription reference")
    return MandatoryCallback(
        action=action,
        ref=ref,
        owner=telegram_id,
        issued=issued_now() if issued is None else issued,
    )


def is_valid_mandatory(
    callback: MandatoryCallback,
    actor_telegram_id: int,
    now: int | None = None,
) -> bool:
    return (
        callback.action in MANDATORY_ACTIONS
        and callback.ref >= 0
        and _owned_and_fresh(callback.owner, callback.issued, actor_telegram_id, now)
    )
