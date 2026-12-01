"""Pure screen renderers shared by handlers and tests."""

from __future__ import annotations

import uuid

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from pr_point.application.earn import (
    COUNTRY_CHOICES,
    REPORT_REASONS,
    EarnPage,
    EarnTaskCard,
)
from pr_point.application.users import ProfileView
from pr_point.bot.callbacks import (
    LocaleCallback,
    country_callback,
    earn_page_callback,
    issued_now,
    nav_callback,
    report_reason_callback,
    report_skip_callback,
    submission_review_callback,
    task_action_callback,
    view_confirm_callback,
)
from pr_point.core.i18n import translate
from pr_point.core.locales import SUPPORTED_LOCALES
from pr_point.core.security import view_confirm_token

_LEVEL_CODES = ("starter", "bronze", "silver", "gold", "platinum")


def level_name(code: str | None, locale: str) -> str:
    if code is None:
        return translate("common.not_available", locale=locale)
    key = f"level.{code}.name" if code in _LEVEL_CODES else None
    if key is None:
        return code
    text = translate(key, locale=locale)
    return code if text == key else text


def telegram_display(profile: ProfileView) -> str:
    if profile.username:
        return f"@{profile.username}"
    name = " ".join(part for part in (profile.first_name, profile.last_name) if part)
    return name or str(profile.telegram_id)


def render_main_menu(locale: str, name: str | None = None) -> str:
    return translate(
        "menu.title", locale=locale, name=name or translate("common.friend", locale=locale)
    )


def render_account(profile: ProfileView, locale: str) -> str:
    language = translate(f"common.language.{profile.locale}", locale=locale)
    premium = translate(
        "common.yes" if profile.is_premium else "common.no",
        locale=locale,
    )
    lines = [
        translate("account.title", locale=locale),
        translate("account.id", locale=locale, user_id=profile.user_id),
        translate("account.telegram", locale=locale, telegram=telegram_display(profile)),
        translate("account.language", locale=locale, language=language),
        translate("account.premium", locale=locale, premium=premium),
        translate("account.points", locale=locale, points=profile.balance),
        translate(
            "account.level",
            locale=locale,
            level=level_name(profile.level_code, locale),
            completed=profile.completed_tasks_count,
        ),
    ]
    if profile.next_level_code is not None and profile.next_level_threshold is not None:
        lines.append(
            translate(
                "account.next_level",
                locale=locale,
                level=level_name(profile.next_level_code, locale),
                threshold=profile.next_level_threshold,
            )
        )
    return "\n".join(lines)


def account_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    language = nav_callback("language", telegram_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("account.button.language", locale=locale),
                    callback_data=language.pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=nav_callback("menu", telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=nav_callback("menu", telegram_id).pack(),
                ),
            ],
        ]
    )


def render_language(locale: str) -> str:
    return "\n".join(
        [
            translate("language.title", locale=locale),
            translate(
                "language.current",
                locale=locale,
                language=translate(f"common.language.{locale}", locale=locale),
            ),
            translate("language.hint", locale=locale),
        ]
    )


def language_keyboard(current_locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()

    def label(code: str) -> str:
        prefix = "✅ " if code == current_locale else ""
        return prefix + translate(f"common.language.{code}", locale=current_locale)

    rows = [
        [
            InlineKeyboardButton(
                text=label(code),
                callback_data=LocaleCallback(
                    locale=code,
                    owner=telegram_id,
                    issued=issued,
                ).pack(),
            )
        ]
        for code in SUPPORTED_LOCALES
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=current_locale),
                callback_data=nav_callback("account", telegram_id).pack(),
            ),
            InlineKeyboardButton(
                text=translate("common.cancel", locale=current_locale),
                callback_data=nav_callback("menu", telegram_id).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def country_name(code: str, locale: str) -> str:
    key = f"country.{code}"
    text = translate(key, locale=locale)
    return code if text == key else text


def _category_label(category: str, locale: str) -> str:
    return translate(f"earn.category.{category}", locale=locale)


def _status_label(status: str, locale: str) -> str:
    key = f"status.{status}"
    text = translate(key, locale=locale)
    return status if text == key else text


def render_earn_home(
    locale: str,
    channel: int,
    group: int,
    country: str | None,
    view_post: int = 0,
    reaction: int = 0,
    bot_action: int = 0,
    web_app: int = 0,
    premium_boost: int = 0,
) -> str:
    lines = [
        translate("earn.title", locale=locale),
        translate(
            "earn.home.summary",
            locale=locale,
            channel=channel,
            group=group,
            view_post=view_post,
            reaction=reaction,
            bot_action=bot_action,
            web_app=web_app,
            premium_boost=premium_boost,
        ),
    ]
    if country is None:
        lines.append(translate("earn.home.country_missing", locale=locale))
    else:
        lines.append(
            translate(
                "earn.home.country_selected",
                locale=locale,
                country=country_name(country, locale),
            )
        )
    return "\n".join(lines)


def earn_home_keyboard(
    locale: str,
    telegram_id: int,
    channel: int,
    group: int,
    view_post: int = 0,
    reaction: int = 0,
    bot_action: int = 0,
    web_app: int = 0,
    premium_boost: int = 0,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("earn.button.channels", locale=locale, count=channel),
                    callback_data=earn_page_callback("channel", 1, telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("earn.button.groups", locale=locale, count=group),
                    callback_data=earn_page_callback("group", 1, telegram_id).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.view_posts", locale=locale, count=view_post),
                    callback_data=earn_page_callback("view_post", 1, telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("earn.button.reactions", locale=locale, count=reaction),
                    callback_data=earn_page_callback("reaction", 1, telegram_id).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.bot_actions", locale=locale, count=bot_action),
                    callback_data=earn_page_callback("bot_action", 1, telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("earn.button.web_apps", locale=locale, count=web_app),
                    callback_data=earn_page_callback("web_app", 1, telegram_id).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=translate(
                        "earn.button.premium_boosts", locale=locale, count=premium_boost
                    ),
                    callback_data=earn_page_callback("premium_boost", 1, telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.country", locale=locale),
                    callback_data=nav_callback("country", telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id).pack(),
                )
            ],
        ]
    )


def render_earn_page(page: EarnPage, locale: str) -> str:
    lines = [
        translate(f"earn.list.title.{page.category}", locale=locale),
        translate(
            "earn.list.page",
            locale=locale,
            page=page.page,
            pages=page.pages,
            total=page.total,
        ),
    ]
    if not page.items:
        lines.append(translate(f"earn.list.empty.{page.category}", locale=locale))
        return "\n".join(lines)
    offset = (page.page - 1) * page.page_size
    for index, card in enumerate(page.items, start=offset + 1):
        lines.append(
            translate(
                "earn.list.item",
                locale=locale,
                number=index,
                title=card.title,
                reward=card.reward_points,
            )
        )
    return "\n".join(lines)


def earn_page_keyboard(page: EarnPage, locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    authenticated = issued_now()
    for card in page.items:
        label = card.title if len(card.title) <= 40 else card.title[:39] + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=task_action_callback(
                        "view",
                        card.task_id,
                        page.category,
                        page.page,
                        telegram_id,
                        issued=authenticated,
                    ).pack(),
                )
            ]
        )
    navigation: list[InlineKeyboardButton] = []
    if page.has_previous:
        navigation.append(
            InlineKeyboardButton(
                text=translate("earn.button.previous", locale=locale),
                callback_data=earn_page_callback(
                    page.category, page.page - 1, telegram_id, issued=authenticated
                ).pack(),
            )
        )
    if page.has_next:
        navigation.append(
            InlineKeyboardButton(
                text=translate("earn.button.next", locale=locale),
                callback_data=earn_page_callback(
                    page.category, page.page + 1, telegram_id, issued=authenticated
                ).pack(),
            )
        )
    if navigation:
        rows.append(navigation)
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=nav_callback("earn", telegram_id, issued=authenticated).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=authenticated).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_task_card(card: EarnTaskCard, locale: str) -> str:
    is_view_post = card.category == "view_post"
    countries = (
        ", ".join(country_name(code, locale) for code in card.countries)
        if card.countries
        else translate("earn.card.targeting.all", locale=locale)
    )
    if card.retention_days:
        retention_key = "earn.card.retention.view_post" if is_view_post else "earn.card.retention"
        retention = translate(retention_key, locale=locale, days=card.retention_days)
    else:
        retention = translate("earn.card.no_retention", locale=locale)
    lines = [
        translate("earn.card.title", locale=locale, title=card.title),
        translate(
            "earn.card.category",
            locale=locale,
            category=_category_label(card.category, locale),
        ),
        translate("earn.card.target", locale=locale, target=card.title),
        translate("earn.card.instructions", locale=locale, instructions=card.instructions),
        translate("earn.card.reward", locale=locale, reward=card.reward_points),
        translate(
            "earn.card.verification.manual"
            if card.verifier_mode == "manual"
            else f"earn.card.verification.{card.category}",
            locale=locale,
        ),
        retention,
        translate("earn.card.targeting", locale=locale, countries=countries),
        translate(
            "earn.card.status", locale=locale, status=_status_label(card.task_status, locale)
        ),
    ]
    if is_view_post:
        if card.target_url is not None:
            lines.append(translate("earn.card.post_link", locale=locale, url=card.target_url))
        if card.view_delay_seconds is not None:
            lines.append(
                translate(
                    "earn.card.view.delay",
                    locale=locale,
                    seconds=card.view_delay_seconds,
                )
            )
        lines.append(translate("earn.card.view.disclaimer", locale=locale))
        if card.existing_attempt_id is not None and card.view_remaining_seconds is not None:
            if card.view_remaining_seconds > 0:
                lines.append(
                    translate(
                        "earn.card.view.remaining",
                        locale=locale,
                        seconds=card.view_remaining_seconds,
                    )
                )
            else:
                lines.append(translate("earn.card.view.ready", locale=locale))
    if card.premium_only:
        lines.append(translate("earn.card.targeting.premium", locale=locale))
    if card.category == "premium_boost":
        lines.append(translate("earn.card.boost.disclaimer", locale=locale))
    elif card.category == "bot_action":
        lines.append(translate("earn.card.bot_action.disclaimer", locale=locale))
    elif card.category == "web_app":
        lines.append(translate("earn.card.web_app.disclaimer", locale=locale))
    elif card.category == "reaction":
        lines.append(translate("earn.card.reaction.disclaimer", locale=locale))
    if card.existing_attempt_id is not None:
        if card.submission_status == "pending_review":
            lines.append(translate("earn.card.submission.pending", locale=locale))
        elif card.submission_status == "escalated":
            lines.append(translate("earn.card.submission.escalated", locale=locale))
        elif card.attempt_status == "submitted":
            lines.append(translate("earn.card.submission.pending", locale=locale))
        else:
            active_key = (
                "earn.card.active_attempt.view_post" if is_view_post else "earn.card.active_attempt"
            )
            lines.append(translate(active_key, locale=locale))
    elif card.can_start:
        hint_key = "earn.card.start_hint.view_post" if is_view_post else "earn.card.start_hint"
        lines.append(translate(hint_key, locale=locale))
    return "\n".join(lines)


def task_keyboard(
    card: EarnTaskCard,
    locale: str,
    telegram_id: int,
    *,
    page: int,
    view_confirm_secret: str | None = None,
    issued: int | None = None,
) -> InlineKeyboardMarkup:
    # Callers that already hold a database session pass the authoritative
    # clock here so generation and validation share one time source.
    issued = issued_now() if issued is None else issued
    rows: list[list[InlineKeyboardButton]] = []
    if card.target_url is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("earn.button.open", locale=locale),
                    url=card.target_url,
                )
            ]
        )
    if card.existing_attempt_id is not None:
        if (
            card.category == "view_post"
            and card.attempt_nonce is not None
            and card.attempt_user_id is not None
            and view_confirm_secret
        ):
            token = view_confirm_token(
                view_confirm_secret,
                attempt_id=card.existing_attempt_id,
                user_id=card.attempt_user_id,
                nonce=uuid.UUID(card.attempt_nonce),
                issued=issued,
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=translate("earn.button.confirm_view", locale=locale),
                        callback_data=view_confirm_callback(
                            card.existing_attempt_id,
                            token,
                            page=page,
                            issued=issued,
                        ).pack(),
                    )
                ]
            )
        elif card.category in {"channel", "group"}:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=translate(f"earn.button.check.{card.category}", locale=locale),
                        callback_data=task_action_callback(
                            "check",
                            card.task_id,
                            card.category,
                            page,
                            telegram_id,
                            issued=issued,
                        ).pack(),
                    )
                ]
            )
        elif card.verifier_mode == "manual":
            if card.attempt_status == "submitted":
                pass
            else:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=translate("earn.button.send_screenshot", locale=locale),
                            callback_data=task_action_callback(
                                "submit",
                                card.task_id,
                                card.category,
                                page,
                                telegram_id,
                                issued=issued,
                            ).pack(),
                        )
                    ]
                )
        elif card.category == "premium_boost":
            rows.append(
                [
                    InlineKeyboardButton(
                        text=translate("earn.button.check_boost", locale=locale),
                        callback_data=task_action_callback(
                            "check",
                            card.task_id,
                            card.category,
                            page,
                            telegram_id,
                            issued=issued,
                        ).pack(),
                    )
                ]
            )
        elif card.category == "reaction":
            # Reaction completion arrives as a server update. There is no safe
            # client-side "check" that could prove a reaction.
            pass
        elif card.category == "web_app":
            # Automatic Web App confirmation is delivered by the Mini App
            # backend, not by a callback button.
            pass
    elif card.can_start:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("earn.button.start", locale=locale),
                    callback_data=task_action_callback(
                        "start", card.task_id, card.category, page, telegram_id, issued=issued
                    ).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("earn.button.hide", locale=locale),
                callback_data=task_action_callback(
                    "hide", card.task_id, card.category, page, telegram_id, issued=issued
                ).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.report", locale=locale),
                callback_data=task_action_callback(
                    "report", card.task_id, card.category, page, telegram_id, issued=issued
                ).pack(),
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=earn_page_callback(
                    card.category, page, telegram_id, issued=issued
                ).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_country(locale: str, current: str | None) -> str:
    lines = [translate("earn.country.title", locale=locale)]
    if current is None:
        lines.append(translate("earn.country.missing", locale=locale))
    else:
        lines.append(
            translate(
                "earn.country.current",
                locale=locale,
                country=country_name(current, locale),
            )
        )
    lines.append(translate("earn.country.hint", locale=locale))
    return "\n".join(lines)


def country_keyboard(locale: str, telegram_id: int, current: str | None) -> InlineKeyboardMarkup:
    issued = issued_now()
    buttons = [
        InlineKeyboardButton(
            text=("✅ " if code == current else "") + country_name(code, locale),
            callback_data=country_callback(code, telegram_id, issued=issued).pack(),
        )
        for code in COUNTRY_CHOICES
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=nav_callback("earn", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_report_reasons(locale: str) -> str:
    return translate("earn.report.title", locale=locale)


def report_reasons_keyboard(
    task_id: int,
    category: str,
    page: int,
    locale: str,
    telegram_id: int,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows = [
        [
            InlineKeyboardButton(
                text=translate(f"earn.report.reason.{reason}", locale=locale),
                callback_data=report_reason_callback(
                    task_id, reason, category, page, telegram_id, issued=issued
                ).pack(),
            )
        ]
        for reason in REPORT_REASONS
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=task_action_callback(
                    "view", task_id, category, page, telegram_id, issued=issued
                ).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_report_comment(locale: str, max_length: int) -> str:
    return translate("earn.report.comment_prompt", locale=locale, max_length=max_length)


def report_comment_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("earn.report.skip", locale=locale),
                    callback_data=report_skip_callback(telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                )
            ],
        ]
    )


def render_report_submitted(locale: str) -> str:
    return translate("earn.report.submitted", locale=locale)


def render_submission_review(
    locale: str,
    *,
    submission_id: int,
    task_id: int,
    performer: str,
) -> str:
    return translate(
        "review.submission.new",
        locale=locale,
        submission_id=submission_id,
        task_id=task_id,
        performer=performer,
    )


def submission_review_keyboard(
    submission_id: int,
    reviewer_telegram_id: int,
    locale: str,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("review.button.approve", locale=locale),
                    callback_data=submission_review_callback(
                        "approve", submission_id, reviewer_telegram_id, issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("review.button.reject", locale=locale),
                    callback_data=submission_review_callback(
                        "reasons",
                        submission_id,
                        reviewer_telegram_id,
                        issued=issued,
                    ).pack(),
                ),
            ]
        ]
    )


def submission_review_keyboard_from_params(
    params: dict[str, object],
    locale: str,
) -> InlineKeyboardMarkup | None:
    """Rebuild review controls for an outbox-delivered submission notice."""
    submission_id = params.get("submission_id")
    reviewer_telegram_id = params.get("reviewer_telegram_id")
    if isinstance(submission_id, bool) or not isinstance(submission_id, int) or submission_id <= 0:
        return None
    if (
        isinstance(reviewer_telegram_id, bool)
        or not isinstance(reviewer_telegram_id, int)
        or reviewer_telegram_id <= 0
    ):
        return None
    return submission_review_keyboard(submission_id, reviewer_telegram_id, locale)


def submission_reject_keyboard(
    submission_id: int,
    reviewer_telegram_id: int,
    locale: str,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows = [
        [
            InlineKeyboardButton(
                text=translate(f"review.reason.{reason}", locale=locale),
                callback_data=submission_review_callback(
                    "reject",
                    submission_id,
                    reviewer_telegram_id,
                    reason=reason,
                    issued=issued,
                ).pack(),
            )
        ]
        for reason in (
            "not_completed",
            "wrong_target",
            "unreadable",
            "duplicate_evidence",
            "policy_violation",
            "other",
        )
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_submission_decision(
    locale: str,
    *,
    approved: bool,
    submission_id: int,
    reward: int = 0,
) -> str:
    if approved:
        return translate(
            "review.result.approved",
            locale=locale,
            submission_id=submission_id,
            reward=reward,
        )
    return translate("review.result.rejected", locale=locale, submission_id=submission_id)


def screenshot_prompt_keyboard(
    locale: str,
    telegram_id: int,
    *,
    task_id: int,
    category: str,
    page: int,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=task_action_callback(
                        "view", task_id, category, page, telegram_id, issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                ),
            ]
        ]
    )
