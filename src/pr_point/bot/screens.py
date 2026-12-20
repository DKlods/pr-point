"""Pure screen renderers shared by handlers and tests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from pr_point.application.campaigns import (
    SUPPORTED_TASK_TYPES,
    CampaignDetail,
    CampaignPage,
    CampaignPreview,
)
from pr_point.application.cheques import ChequePage, ChequePreview, ChequeView
from pr_point.application.earn import (
    COUNTRY_CHOICES,
    REPORT_REASONS,
    EarnPage,
    EarnTaskCard,
)
from pr_point.application.history import HistoryPage
from pr_point.application.levels import LevelsView
from pr_point.application.payments import RecentOrderView, TopupPackageView
from pr_point.application.referrals import build_referral_link
from pr_point.application.users import ProfileView
from pr_point.bot.callbacks import (
    LocaleCallback,
    advertise_callback,
    auto_callback,
    cheque_callback,
    cheque_claim_callback,
    cheque_wizard_callback,
    country_callback,
    earn_page_callback,
    history_callback,
    issued_now,
    mandatory_callback,
    nav_callback,
    pay_callback,
    report_reason_callback,
    report_skip_callback,
    submission_review_callback,
    task_action_callback,
    view_confirm_callback,
    wizard_callback,
)
from pr_point.core.i18n import translate
from pr_point.core.locales import SUPPORTED_LOCALES
from pr_point.core.security import view_confirm_token
from pr_point.domain.policies import (
    DEFAULT_CHEQUE_EXPIRY_DAYS,
    MAX_CHEQUE_ACTIVATIONS,
    MAX_CHEQUE_TOTAL_POINTS,
    MIN_CHEQUE_POINTS,
)


def level_name(code: str | None, locale: str, *, name_key: str | None = None) -> str:
    if code is None:
        return translate("common.not_available", locale=locale)
    key = name_key or f"level.{code}.name"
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


def render_account(profile: ProfileView, locale: str, *, bot_username: str | None = None) -> str:
    language = translate(f"common.language.{profile.locale}", locale=locale)
    premium = translate(
        "common.yes" if profile.is_premium else "common.no",
        locale=locale,
    )
    country = (
        country_name(profile.country_code, locale)
        if profile.country_code
        else translate("common.not_available", locale=locale)
    )
    lines = [
        translate("account.title", locale=locale),
        translate("account.id", locale=locale, user_id=profile.user_id),
        translate("account.telegram", locale=locale, telegram=telegram_display(profile)),
        translate("account.language", locale=locale, language=language),
        translate("account.country", locale=locale, country=country),
        translate("account.premium", locale=locale, premium=premium),
        translate("account.points", locale=locale, points=profile.balance),
        translate("account.points_reserved", locale=locale, points=profile.reserved_points),
        translate(
            "account.level",
            locale=locale,
            level=level_name(profile.level_code, locale, name_key=profile.level_name_key),
            completed=profile.completed_tasks_count,
        ),
    ]
    if profile.next_level_code is not None and profile.next_level_threshold is not None:
        lines.append(
            translate(
                "account.next_level",
                locale=locale,
                level=level_name(
                    profile.next_level_code,
                    locale,
                    name_key=profile.next_level_name_key,
                ),
                threshold=profile.next_level_threshold,
            )
        )
    lines.append(translate("account.campaigns", locale=locale, count=profile.campaigns_created))
    lines.append(translate("account.referral_invited", locale=locale, count=profile.referral_count))
    if bot_username:
        lines.append(
            translate(
                "account.referral_link",
                locale=locale,
                link=build_referral_link(bot_username, profile.referral_code),
            )
        )
    else:
        lines.append(translate("account.referral_code", locale=locale, code=profile.referral_code))
    return "\n".join(lines)


def account_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    language = nav_callback("language", telegram_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("account.button.topup", locale=locale),
                    callback_data=nav_callback("topup", telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("account.button.language", locale=locale),
                    callback_data=language.pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("account.button.history", locale=locale),
                    callback_data=nav_callback("history", telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("account.button.referral", locale=locale),
                    callback_data=nav_callback("referral", telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("account.button.levels", locale=locale),
                    callback_data=nav_callback("levels", telegram_id).pack(),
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


def render_topup(
    packages: list[TopupPackageView],
    locale: str,
    *,
    points_per_star: int = 10,
) -> str:
    lines = [
        translate("topup.title", locale=locale),
        translate("topup.rate", locale=locale, points=points_per_star),
        translate("topup.hint", locale=locale),
    ]
    if not packages:
        lines.append(translate("topup.empty", locale=locale))
    else:
        for package in packages:
            lines.append(
                translate(
                    "topup.package",
                    locale=locale,
                    stars=package.stars_amount,
                    points=package.points_amount,
                )
            )
    return "\n".join(lines)


def topup_keyboard(
    packages: list[TopupPackageView], telegram_id: int, locale: str
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=translate(
                    "topup.button.buy",
                    locale=locale,
                    stars=package.stars_amount,
                    points=package.points_amount,
                ),
                callback_data=pay_callback("buy", telegram_id, package_id=package.id).pack(),
            )
        ]
        for package in packages
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=nav_callback("account", telegram_id).pack(),
            ),
            InlineKeyboardButton(
                text=translate("account.button.history", locale=locale),
                callback_data=nav_callback("history", telegram_id).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_topup_invoice_sent(stars_amount: int, points_amount: int, locale: str) -> str:
    return "\n".join(
        [
            translate("topup.invoice_sent.title", locale=locale),
            translate(
                "topup.invoice_sent.body",
                locale=locale,
                stars=stars_amount,
                points=points_amount,
            ),
            translate("topup.invoice_sent.hint", locale=locale),
        ]
    )


def render_paysupport(orders: list[RecentOrderView], locale: str) -> str:
    lines = [
        translate("paysupport.title", locale=locale),
        translate("paysupport.intro", locale=locale),
        translate("paysupport.how", locale=locale),
        translate("paysupport.no_secrets", locale=locale),
    ]
    if orders:
        lines.append(translate("paysupport.orders", locale=locale))
        for order in orders:
            lines.append(
                translate(
                    "paysupport.order",
                    locale=locale,
                    reference=order_reference(order.order_id),
                    stars=order.stars_amount,
                    points=order.points_amount,
                    status=translate(
                        f"topup.status.{order.status}",
                        locale=locale,
                    ),
                    date=_format_time(order.paid_at or order.created_at),
                )
            )
    else:
        lines.append(translate("paysupport.empty", locale=locale))
    lines.append(translate("paysupport.confirmation", locale=locale))
    return "\n".join(lines)


def paysupport_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("topup.title", locale=locale),
                    callback_data=nav_callback("topup", telegram_id).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("account.button.history", locale=locale),
                    callback_data=nav_callback("history", telegram_id).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=nav_callback("account", telegram_id).pack(),
                ),
            ],
        ]
    )


def order_reference(order_id: int) -> str:
    """A non-secret support reference; never a payload, charge, or update id."""
    return f"PS-{order_id}"


def render_referral(profile: ProfileView, locale: str, *, bot_username: str | None = None) -> str:
    lines = [translate("referral.title", locale=locale)]
    if bot_username:
        lines.append(
            translate(
                "referral.link",
                locale=locale,
                link=build_referral_link(bot_username, profile.referral_code),
            )
        )
    else:
        lines.append(translate("referral.code", locale=locale, code=profile.referral_code))
    lines.extend(
        [
            translate("referral.invited", locale=locale, count=profile.referral_count),
            translate("referral.paid", locale=locale, points=profile.referral_paid_points),
            translate(
                "referral.accrued",
                locale=locale,
                points=profile.referral_accrued_points,
            ),
            translate("referral.hint", locale=locale),
        ]
    )
    return "\n".join(lines)


def referral_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=nav_callback("account", telegram_id).pack(),
                )
            ]
        ]
    )


def _operation_label(operation_type: str, locale: str) -> str:
    key = f"history.operation.{operation_type}"
    text = translate(key, locale=locale)
    return operation_type if text == key else text


def _history_status(status: str, locale: str) -> str:
    key = f"history.status.{status}"
    text = translate(key, locale=locale)
    return status if text == key else text


def _history_reference(item, locale: str) -> str | None:
    if item.reference_kind is None or item.reference_value is None:
        return None
    key = f"history.reference.{item.reference_kind}"
    text = translate(key, locale=locale, value=item.reference_value)
    return None if text == key else text


def render_history(page: HistoryPage, locale: str) -> str:
    lines = [translate("history.title", locale=locale)]
    if not page.items:
        lines.append(translate("history.empty", locale=locale))
    else:
        for item in page.items:
            amount = f"+{item.amount}" if item.amount > 0 else str(item.amount)
            lines.append(
                translate(
                    "history.item",
                    locale=locale,
                    date=_format_time(item.posted_at),
                    label=_operation_label(item.operation_type, locale),
                    amount=amount,
                    status=_history_status(item.status, locale),
                )
            )
            reference = _history_reference(item, locale)
            if reference is not None:
                lines.append(
                    translate("history.item_reference", locale=locale, reference=reference)
                )
    lines.append(translate("history.page", locale=locale, page=page.page, pages=page.pages))
    return "\n".join(lines)


def history_keyboard(page: HistoryPage, telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    navigation: list[InlineKeyboardButton] = []
    if page.has_previous:
        navigation.append(
            InlineKeyboardButton(
                text=translate("common.previous", locale=locale),
                callback_data=history_callback(page.page - 1, telegram_id).pack(),
            )
        )
    if page.has_next:
        navigation.append(
            InlineKeyboardButton(
                text=translate("common.next", locale=locale),
                callback_data=history_callback(page.page + 1, telegram_id).pack(),
            )
        )
    if navigation:
        rows.append(navigation)
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=nav_callback("account", telegram_id).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def levels_keyboard(telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=nav_callback("account", telegram_id).pack(),
                )
            ]
        ]
    )


def _localized_key(key: str | None, code: str, locale: str) -> str:
    if not key:
        return code
    text = translate(key, locale=locale)
    return code if text == key else text


def _localized_optional_key(key: str | None, locale: str) -> str | None:
    if not key:
        return None
    text = translate(key, locale=locale)
    return None if text == key else text


def _benefit_name(key: str, locale: str) -> str:
    message_key = f"level.benefit.{key}"
    text = translate(message_key, locale=locale)
    if text != message_key:
        return text
    return key.replace("_", " ").replace("-", " ").strip()[:64] or key


def _benefit_value(value, locale: str) -> str:
    if isinstance(value, bool):
        return translate("common.yes" if value else "common.no", locale=locale)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value[:80]
    if isinstance(value, (list, tuple)):
        return ", ".join(_benefit_value(item, locale) for item in value[:10])
    if isinstance(value, dict):
        return ", ".join(
            f"{_benefit_name(str(key), locale)}: {_benefit_value(item, locale)}"
            for key, item in list(value.items())[:10]
        )
    return str(value)[:80]


def _benefit_lines(benefits, locale: str) -> list[str]:
    if not benefits:
        return [translate("levels.benefits.none", locale=locale)]
    if isinstance(benefits, dict):
        return [
            translate(
                "levels.benefit",
                locale=locale,
                name=_benefit_name(str(key), locale),
                value=_benefit_value(value, locale),
            )
            for key, value in list(benefits.items())[:10]
        ]
    if isinstance(benefits, (list, tuple)):
        return [
            translate("levels.benefit_item", locale=locale, value=_benefit_value(value, locale))
            for value in benefits[:10]
        ]
    return [translate("levels.benefit_item", locale=locale, value=_benefit_value(benefits, locale))]


def render_levels(view: LevelsView, locale: str) -> str:
    lines = [translate("levels.title", locale=locale)]
    if view.current_code is None:
        lines.append(translate("levels.current.none", locale=locale))
    else:
        lines.append(
            translate(
                "levels.current",
                locale=locale,
                level=_localized_key(view.current_name_key, view.current_code, locale),
            )
        )
    lines.append(translate("levels.completed", locale=locale, completed=view.completed_tasks))
    if view.is_max:
        lines.append(translate("levels.max", locale=locale))
    elif view.next_threshold is not None:
        lines.append(
            translate(
                "levels.next",
                locale=locale,
                level=_localized_key(view.next_name_key, view.next_code or "", locale),
                threshold=view.next_threshold,
                remaining=view.remaining_to_next or 0,
            )
        )
        if view.progress_percent is not None:
            lines.append(translate("levels.progress", locale=locale, percent=view.progress_percent))
    if not view.levels:
        lines.append(translate("levels.empty", locale=locale))
        return "\n".join(lines)
    lines.append(translate("levels.list.title", locale=locale))
    for level in view.levels:
        marker = translate("levels.marker.current", locale=locale) if level.is_current else ""
        lines.append(
            translate(
                "levels.item",
                locale=locale,
                marker=marker,
                level=_localized_key(level.name_key, level.code, locale),
                threshold=level.threshold,
            )
        )
        description = _localized_optional_key(level.description_key, locale)
        if description:
            lines.append(
                translate("levels.item.description", locale=locale, description=description)
            )
        for benefit in _benefit_lines(level.benefits, locale):
            lines.append(translate("levels.item.benefit", locale=locale, benefit=benefit))
    lines.append(translate("levels.display_only", locale=locale))
    return "\n".join(lines)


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


def _task_type_label(task_type: str, locale: str) -> str:
    key = f"advertise.task_type.{task_type}"
    text = translate(key, locale=locale)
    return task_type if text == key else text


def _limitation_label(code: str, locale: str) -> str:
    key = f"advertise.limitation.{code}"
    text = translate(key, locale=locale)
    return code if text == key else text


def _pause_reason_label(code: str, locale: str) -> str:
    key = f"advertise.pause_reason.{code}"
    text = translate(key, locale=locale)
    return code if text == key else text


def _verification_label(mode, locale: str, task_type=None) -> str:
    value = getattr(mode, "value", str(mode))
    keys: list[str] = []
    if task_type is not None:
        type_value = getattr(task_type, "value", str(task_type))
        keys.append(f"advertise.verification.{value}.{type_value}")
    keys.append(f"advertise.verification.{value}")
    for key in keys:
        text = translate(key, locale=locale)
        if text != key:
            return text
    return value


def _preview_target(preview: CampaignPreview) -> str:
    """Show the actual target, never the instructions or a bare title."""
    if preview.target_url:
        return preview.target_url
    if preview.web_app_url:
        return preview.web_app_url
    if preview.target_bot_username:
        return f"@{preview.target_bot_username}"
    if preview.target_chat_id is not None:
        return str(preview.target_chat_id)
    return preview.title


def _retention_text(days: int | None, locale: str, *, detail: bool = False) -> str:
    if days is None:
        return translate("advertise.retention.none", locale=locale)
    key = (
        "advertise.retention.informational_detail"
        if detail
        else "advertise.retention.informational"
    )
    return translate(key, locale=locale, days=days)


def render_advertise_home(locale: str) -> str:
    return "\n".join(
        [
            translate("advertise.title", locale=locale),
            translate("advertise.home.hint", locale=locale),
        ]
    )


def advertise_home_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.new", locale=locale),
                    callback_data=advertise_callback("new", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.list", locale=locale),
                    callback_data=advertise_callback("list", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.auto", locale=locale),
                    callback_data=auto_callback("home", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                )
            ],
        ]
    )


def render_task_type_selection(locale: str) -> str:
    return "\n".join(
        [
            translate("advertise.wizard.type.title", locale=locale),
            translate("advertise.wizard.type.hint", locale=locale),
        ]
    )


def task_type_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows = [
        [
            InlineKeyboardButton(
                text=_task_type_label(task.value, locale),
                callback_data=wizard_callback(
                    "type", telegram_id, value=task.value, issued=issued
                ).pack(),
            )
        ]
        for task in SUPPORTED_TASK_TYPES
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.cancel", locale=locale),
                callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_wizard_text_prompt(step: str, task_type: str, locale: str) -> str:
    lines = [translate(f"advertise.wizard.{step}.prompt", locale=locale)]
    hint_key = f"advertise.wizard.{step}.hint.{task_type}"
    hint = translate(hint_key, locale=locale)
    if hint != hint_key:
        lines.append(hint)
    return "\n".join(lines)


def wizard_value_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
                ),
            ]
        ]
    )


def wizard_skip_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.skip", locale=locale),
                    callback_data=wizard_callback("skip", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
                ),
            ],
        ]
    )


def render_wizard_premium(locale: str) -> str:
    return translate("advertise.wizard.premium.prompt", locale=locale)


def render_wizard_verification(
    automatic_available: bool, locale: str, *, task_type: str | None = None
) -> str:
    lines = [translate("advertise.wizard.verification.prompt", locale=locale)]
    if task_type == "premium_boost":
        hint_key = "advertise.wizard.verification.premium_boost_hint"
    elif automatic_available:
        hint_key = "advertise.wizard.verification.automatic_hint"
    else:
        hint_key = "advertise.wizard.verification.manual_only_hint"
    lines.append(translate(hint_key, locale=locale))
    return "\n".join(lines)


def wizard_verification_keyboard(
    locale: str,
    telegram_id: int,
    *,
    automatic_available: bool,
    task_type: str | None = None,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    premium = task_type == "premium_boost"
    rows: list[list[InlineKeyboardButton]] = []
    if automatic_available:
        automatic_key = (
            "advertise.wizard.verification.automatic.premium_boost"
            if premium
            else "advertise.wizard.verification.automatic"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(automatic_key, locale=locale),
                    callback_data=wizard_callback(
                        "verification", telegram_id, value="automatic", issued=issued
                    ).pack(),
                )
            ]
        )
    manual_key = (
        "advertise.wizard.verification.manual.premium_boost"
        if premium
        else "advertise.wizard.verification.manual"
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate(manual_key, locale=locale),
                callback_data=wizard_callback(
                    "verification", telegram_id, value="manual", issued=issued
                ).pack(),
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("advertise.wizard.back", locale=locale),
                callback_data=wizard_callback("back", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("common.cancel", locale=locale),
                callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wizard_premium_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.premium.yes", locale=locale),
                    callback_data=wizard_callback(
                        "premium", telegram_id, value="yes", issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("advertise.wizard.premium.no", locale=locale),
                    callback_data=wizard_callback(
                        "premium", telegram_id, value="no", issued=issued
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
                ),
            ],
        ]
    )


def render_campaign_preview(preview: CampaignPreview, locale: str) -> str:
    countries = (
        ", ".join(country_name(code, locale) for code in preview.countries)
        if preview.countries
        else translate("earn.card.targeting.all", locale=locale)
    )
    lines = [
        translate("advertise.preview.title", locale=locale),
        translate(
            "advertise.preview.type",
            locale=locale,
            task_type=_task_type_label(preview.task_type.value, locale),
        ),
        translate("advertise.preview.name", locale=locale, title=preview.title),
        translate("advertise.preview.target", locale=locale, target=_preview_target(preview)),
        translate("advertise.preview.target_note", locale=locale),
        translate(
            "advertise.preview.instructions",
            locale=locale,
            instructions=preview.instructions,
        ),
        translate(
            "advertise.preview.verification",
            locale=locale,
            mode=_verification_label(preview.verification_mode, locale, preview.task_type),
        ),
        translate(
            "advertise.preview.gross",
            locale=locale,
            gross=preview.gross_cost_per_completion,
        ),
        translate(
            "advertise.preview.reward",
            locale=locale,
            reward=preview.performer_reward,
        ),
        translate(
            "advertise.preview.fee",
            locale=locale,
            fee=preview.platform_fee,
        ),
        translate(
            "advertise.preview.fee_total",
            locale=locale,
            fee=preview.platform_fee_total,
        ),
        translate(
            "advertise.preview.completions",
            locale=locale,
            completions=preview.completions,
        ),
        translate(
            "advertise.preview.budget",
            locale=locale,
            budget=preview.budget_total,
        ),
        translate(
            "advertise.preview.reserve",
            locale=locale,
            reserve=preview.reserve_total,
        ),
        translate("advertise.preview.countries", locale=locale, countries=countries),
        translate(
            "advertise.preview.premium",
            locale=locale,
            value=translate("common.yes" if preview.premium_only else "common.no", locale=locale),
        ),
        _retention_text(preview.retention_days, locale),
    ]
    if preview.limitations:
        lines.append(
            translate(
                "advertise.preview.limitations",
                locale=locale,
                limitations=", ".join(
                    _limitation_label(code, locale) for code in preview.limitations
                ),
            )
        )
    return "\n".join(lines)


def preview_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.confirm", locale=locale),
                    callback_data=wizard_callback("confirm", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=wizard_callback("cancel", telegram_id, issued=issued).pack(),
                ),
            ],
        ]
    )


def render_campaign_list(page: CampaignPage, locale: str) -> str:
    if not page.items:
        return "\n".join(
            [
                translate("advertise.list.title", locale=locale),
                translate("advertise.list.empty", locale=locale),
            ]
        )
    lines = [
        translate("advertise.list.title", locale=locale),
        translate(
            "advertise.list.page",
            locale=locale,
            page=page.page,
            pages=page.pages,
            total=page.total,
        ),
    ]
    for item in page.items:
        lines.append(
            translate(
                "advertise.list.item",
                locale=locale,
                campaign_id=item.campaign_id,
                title=item.title,
                status=_status_label(item.status.value, locale),
                budget=item.budget_total,
                completed=item.completed_count,
                capacity=item.max_completions,
                active=item.active_attempts,
                pending=item.pending_reviews,
                failed=item.failed_attempts,
                expired=item.expired_attempts,
                remaining=item.remaining_capacity,
            )
        )
    return "\n".join(lines)


def campaign_list_keyboard(
    page: CampaignPage, locale: str, telegram_id: int
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    for item in page.items:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(
                        "advertise.button.open_item",
                        locale=locale,
                        campaign_id=item.campaign_id,
                    ),
                    callback_data=advertise_callback(
                        "open",
                        telegram_id,
                        campaign_id=item.campaign_id,
                        page=page.page,
                        issued=issued,
                    ).pack(),
                )
            ]
        )
    navigation: list[InlineKeyboardButton] = []
    if page.has_previous:
        navigation.append(
            InlineKeyboardButton(
                text=translate("advertise.button.prev", locale=locale),
                callback_data=advertise_callback(
                    "list", telegram_id, page=page.page - 1, issued=issued
                ).pack(),
            )
        )
    if page.has_next:
        navigation.append(
            InlineKeyboardButton(
                text=translate("advertise.button.next", locale=locale),
                callback_data=advertise_callback(
                    "list", telegram_id, page=page.page + 1, issued=issued
                ).pack(),
            )
        )
    if navigation:
        rows.append(navigation)
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("advertise.button.new", locale=locale),
                callback_data=advertise_callback("new", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_time(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value is not None else "-"


def render_campaign_detail(detail: CampaignDetail, locale: str) -> str:
    summary = detail.summary
    countries = (
        ", ".join(country_name(code, locale) for code in detail.countries)
        if detail.countries
        else translate("earn.card.targeting.all", locale=locale)
    )
    lines = [
        translate("advertise.detail.title", locale=locale, campaign_id=summary.campaign_id),
        translate("advertise.detail.name", locale=locale, title=summary.title),
        translate(
            "advertise.detail.status",
            locale=locale,
            status=_status_label(summary.status.value, locale),
        ),
        translate(
            "advertise.detail.type",
            locale=locale,
            task_type=_task_type_label(summary.task_type.value, locale),
        ),
        translate("advertise.detail.target", locale=locale, target=detail.target_label),
        translate("advertise.detail.instructions", locale=locale, instructions=detail.instructions),
        translate(
            "advertise.detail.verification",
            locale=locale,
            mode=_verification_label(detail.verification_mode, locale, detail.summary.task_type),
        ),
        translate("advertise.detail.gross", locale=locale, gross=summary.gross_cost_per_completion),
        translate(
            "advertise.detail.reward",
            locale=locale,
            reward=summary.gross_cost_per_completion
            - summary.gross_cost_per_completion * summary.fee_rate_bps // 10_000,
        ),
        translate("advertise.detail.budget", locale=locale, budget=summary.budget_total),
        translate("advertise.detail.funded", locale=locale, amount=summary.funded_total),
        translate(
            "advertise.detail.capacity",
            locale=locale,
            completed=summary.completed_count,
            capacity=summary.max_completions,
        ),
        translate(
            "advertise.detail.remaining",
            locale=locale,
            remaining=summary.remaining_capacity,
        ),
        translate("advertise.detail.attempts", locale=locale, count=summary.total_attempts),
        translate("advertise.detail.active", locale=locale, count=summary.active_attempts),
        translate("advertise.detail.pending", locale=locale, count=summary.pending_reviews),
        translate("advertise.detail.failed", locale=locale, count=summary.failed_attempts),
        translate("advertise.detail.rejected", locale=locale, count=summary.rejected_attempts),
        translate("advertise.detail.expired", locale=locale, count=summary.expired_attempts),
        translate("advertise.detail.cancelled", locale=locale, count=summary.cancelled_attempts),
        translate("advertise.detail.escrow", locale=locale, amount=summary.escrow_available),
        translate("advertise.detail.reserved", locale=locale, amount=summary.reserved),
        translate("advertise.detail.spent", locale=locale, amount=summary.spent),
        translate("advertise.detail.refunded", locale=locale, amount=summary.refunded),
        translate("advertise.detail.countries", locale=locale, countries=countries),
        translate(
            "advertise.detail.premium",
            locale=locale,
            value=translate("common.yes" if detail.premium_only else "common.no", locale=locale),
        ),
        _retention_text(detail.retention_days, locale, detail=True),
        translate("advertise.detail.created", locale=locale, at=_format_time(summary.created_at)),
        translate("advertise.detail.expires", locale=locale, at=_format_time(summary.expires_at)),
    ]
    if detail.pause_reason:
        lines.append(
            translate(
                "advertise.detail.pause_reason",
                locale=locale,
                reason=_pause_reason_label(detail.pause_reason, locale),
            )
        )
    if summary.cancellation_requested_at is not None:
        lines.append(translate("advertise.detail.cancelling", locale=locale))
    return "\n".join(lines)


def campaign_detail_keyboard(
    detail: CampaignDetail, locale: str, telegram_id: int
) -> InlineKeyboardMarkup:
    issued = issued_now()
    summary = detail.summary
    rows: list[list[InlineKeyboardButton]] = []
    if summary.status.value == "active":
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.pause", locale=locale),
                    callback_data=advertise_callback(
                        "pause", telegram_id, campaign_id=summary.campaign_id, issued=issued
                    ).pack(),
                )
            ]
        )
    elif summary.status.value == "paused":
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.resume", locale=locale),
                    callback_data=advertise_callback(
                        "resume", telegram_id, campaign_id=summary.campaign_id, issued=issued
                    ).pack(),
                )
            ]
        )
    if summary.status.value in {"active", "paused", "draining"}:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.cancel", locale=locale),
                    callback_data=advertise_callback(
                        "cancel", telegram_id, campaign_id=summary.campaign_id, issued=issued
                    ).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("advertise.button.list", locale=locale),
                callback_data=advertise_callback("list", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_cancel_confirm(detail: CampaignDetail, locale: str) -> str:
    return "\n".join(
        [
            translate(
                "advertise.cancel.confirm",
                locale=locale,
                campaign_id=detail.summary.campaign_id,
            ),
            translate(
                "advertise.cancel.refund_hint",
                locale=locale,
                amount=detail.summary.escrow_available,
            ),
        ]
    )


def cancel_confirm_keyboard(
    campaign_id: int, locale: str, telegram_id: int
) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.cancel.yes", locale=locale),
                    callback_data=advertise_callback(
                        "cancel_confirm",
                        telegram_id,
                        campaign_id=campaign_id,
                        issued=issued,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=advertise_callback(
                        "open", telegram_id, campaign_id=campaign_id, issued=issued
                    ).pack(),
                )
            ],
        ]
    )


# ------------------------------------------------------------- auto channels


@dataclass(frozen=True, slots=True)
class AutoSourceRow:
    connection_id: int
    username: str
    title: str | None
    status: str
    ingestion_enabled: bool
    bot_is_member: bool
    campaign_id: int | None
    campaign_status: str | None
    campaign_active: bool
    username_safe: bool = True
    username_stale: bool = False


def _auto_source_status_label(row: AutoSourceRow, locale: str) -> str:
    if row.username_stale or not row.username_safe:
        key = "advertise.auto.status.username_stale"
    elif row.status == "disabled":
        key = "advertise.auto.status.disabled"
    elif not row.bot_is_member:
        key = "advertise.auto.status.unavailable"
    elif not row.ingestion_enabled:
        key = "advertise.auto.status.reception_off"
    elif row.status == "active":
        key = "advertise.auto.status.active"
    else:
        key = "advertise.auto.status.pending"
    return translate(key, locale=locale)


def render_auto_home(rows: list[AutoSourceRow], locale: str) -> str:
    lines = [
        translate("advertise.auto.title", locale=locale),
        translate("advertise.auto.hint", locale=locale),
    ]
    if not rows:
        lines.append(translate("advertise.auto.empty", locale=locale))
    for row in rows:
        label = f"@{row.username}"
        if row.title:
            label = f"{row.title} ({label})"
        lines.append(translate("advertise.auto.source", locale=locale, source=label))
        lines.append(
            translate(
                "advertise.auto.source_status",
                locale=locale,
                status=_auto_source_status_label(row, locale),
            )
        )
        if row.username_stale or not row.username_safe:
            lines.append(translate("advertise.auto.source_stale_hint", locale=locale))
        if row.campaign_id is not None:
            lines.append(
                translate(
                    "advertise.auto.campaign_line",
                    locale=locale,
                    campaign_id=row.campaign_id,
                    status=row.campaign_status or "",
                    active=translate(
                        "advertise.auto.campaign_active"
                        if row.campaign_active
                        else "advertise.auto.campaign_inactive",
                        locale=locale,
                    ),
                )
            )
    return "\n".join(lines)


def auto_home_keyboard(
    rows: list[AutoSourceRow], locale: str, telegram_id: int
) -> InlineKeyboardMarkup:
    issued = issued_now()
    keyboard: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=translate("advertise.auto.button.connect", locale=locale),
                callback_data=auto_callback("connect", telegram_id, issued=issued).pack(),
            )
        ]
    ]
    for row in rows:
        if row.campaign_id is not None:
            button = InlineKeyboardButton(
                text=translate(
                    "advertise.auto.button.open",
                    locale=locale,
                    campaign_id=row.campaign_id,
                ),
                callback_data=auto_callback(
                    "open",
                    telegram_id,
                    source_id=row.campaign_id,
                    issued=issued,
                ).pack(),
            )
        elif (
            row.status == "active"
            and row.ingestion_enabled
            and row.username_safe
            and not row.username_stale
        ):
            button = InlineKeyboardButton(
                text=translate(
                    "advertise.auto.button.create",
                    locale=locale,
                    username=row.username,
                ),
                callback_data=auto_callback(
                    "create", telegram_id, source_id=row.connection_id, issued=issued
                ).pack(),
            )
        else:
            continue
        keyboard.append([button])
    keyboard.append(
        [
            InlineKeyboardButton(
                text=translate("advertise.auto.button.back", locale=locale),
                callback_data=advertise_callback("home", telegram_id, issued=issued).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def render_auto_connect(locale: str) -> str:
    return translate("advertise.auto.connect_prompt", locale=locale)


def render_auto_wizard_text(step: str, locale: str) -> str:
    return translate(f"advertise.auto.wizard.{step}", locale=locale)


def render_auto_premium_prompt(locale: str) -> str:
    return translate("advertise.auto.wizard.premium", locale=locale)


def auto_wizard_keyboard(
    locale: str,
    telegram_id: int,
    *,
    step: str | None = None,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    if step == "premium":
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("advertise.auto.premium.yes", locale=locale),
                    callback_data=auto_callback(
                        "premium", telegram_id, value="yes", issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("advertise.auto.premium.no", locale=locale),
                    callback_data=auto_callback(
                        "premium", telegram_id, value="no", issued=issued
                    ).pack(),
                ),
            ]
        )
    elif step in {"expiry", "countries"}:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.skip", locale=locale),
                    callback_data=auto_callback("skip", telegram_id, issued=issued).pack(),
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if step is not None:
        nav.append(
            InlineKeyboardButton(
                text=translate("advertise.wizard.back", locale=locale),
                callback_data=auto_callback("wizard_back", telegram_id, issued=issued).pack(),
            )
        )
    nav.append(
        InlineKeyboardButton(
            text=translate("common.cancel", locale=locale),
            callback_data=auto_callback("home", telegram_id, issued=issued).pack(),
        )
    )
    rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _auto_countries_label(countries: tuple[str, ...], locale: str) -> str:
    if not countries:
        return translate("earn.card.targeting.all", locale=locale)
    return ", ".join(country_name(code, locale) for code in countries)


def render_auto_preview(
    *,
    username: str,
    title: str,
    budget_total: int,
    gross_cost_per_completion: int,
    locale: str,
    expiry_days: int | None = None,
    countries: tuple[str, ...] = (),
    premium_only: bool = False,
) -> str:
    completions = budget_total // gross_cost_per_completion if gross_cost_per_completion > 0 else 0
    expires = (
        translate("advertise.auto.preview.expires_value", locale=locale, days=expiry_days)
        if expiry_days is not None
        else translate("advertise.auto.preview.expires_none", locale=locale)
    )
    return "\n".join(
        [
            translate("advertise.auto.preview.title", locale=locale),
            translate("advertise.auto.preview.source", locale=locale, username=username),
            translate("advertise.auto.preview.name", locale=locale, title=title),
            translate(
                "advertise.auto.preview.budget",
                locale=locale,
                budget=budget_total,
            ),
            translate(
                "advertise.auto.preview.gross",
                locale=locale,
                gross=gross_cost_per_completion,
            ),
            translate(
                "advertise.auto.preview.completions",
                locale=locale,
                completions=completions,
            ),
            translate(
                "advertise.auto.preview.expires",
                locale=locale,
                expires=expires,
            ),
            translate(
                "advertise.auto.preview.countries",
                locale=locale,
                countries=_auto_countries_label(countries, locale),
            ),
            translate(
                "advertise.auto.preview.premium",
                locale=locale,
                value=translate("common.yes" if premium_only else "common.no", locale=locale),
            ),
            translate("advertise.auto.preview.hint", locale=locale),
        ]
    )


def auto_preview_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("advertise.button.confirm", locale=locale),
                    callback_data=auto_callback(
                        "confirm", telegram_id, source_id=0, issued=issued
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=translate("advertise.wizard.back", locale=locale),
                    callback_data=auto_callback("wizard_back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=auto_callback("home", telegram_id, issued=issued).pack(),
                ),
            ],
        ]
    )


# ------------------------------------------------------------------- cheques


def render_cheques_home(locale: str) -> str:
    return "\n".join(
        [
            translate("cheque.home.title", locale=locale),
            translate("cheque.home.hint", locale=locale),
            translate(
                "cheque.home.rules",
                locale=locale,
                min_points=MIN_CHEQUE_POINTS,
                max_points=MAX_CHEQUE_TOTAL_POINTS,
                max_activations=MAX_CHEQUE_ACTIVATIONS,
                days=DEFAULT_CHEQUE_EXPIRY_DAYS,
            ),
        ]
    )


def cheques_home_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.new", locale=locale),
                    callback_data=cheque_callback("new", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.list", locale=locale),
                    callback_data=cheque_callback("list", telegram_id, issued=issued).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                )
            ],
        ]
    )


def render_cheque_wizard_amount(locale: str) -> str:
    return "\n".join(
        [
            translate(
                "cheque.wizard.amount.prompt",
                locale=locale,
                min_points=MIN_CHEQUE_POINTS,
                max_points=MAX_CHEQUE_TOTAL_POINTS,
            ),
            translate("cheque.wizard.amount.hint", locale=locale),
        ]
    )


def render_cheque_wizard_activations(amount_total: int, locale: str) -> str:
    return "\n".join(
        [
            translate(
                "cheque.wizard.activations.prompt",
                locale=locale,
                amount=amount_total,
                max_activations=MAX_CHEQUE_ACTIVATIONS,
            ),
            translate("cheque.wizard.activations.hint", locale=locale),
        ]
    )


def cheque_wizard_text_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=cheque_wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=cheque_wizard_callback(
                        "cancel", telegram_id, issued=issued
                    ).pack(),
                ),
            ]
        ]
    )


def render_cheque_preview(
    preview: ChequePreview, amount_total: int, activation_limit: int, locale: str
) -> str:
    return "\n".join(
        [
            translate("cheque.preview.title", locale=locale),
            translate("cheque.preview.total", locale=locale, amount=amount_total),
            translate(
                "cheque.preview.activations",
                locale=locale,
                count=activation_limit,
            ),
            translate(
                "cheque.preview.per_activation",
                locale=locale,
                amount=preview.amount_per_activation,
            ),
            translate(
                "cheque.preview.expires",
                locale=locale,
                at=_format_time(preview.expires_at),
            ),
            translate("cheque.preview.reserve_note", locale=locale, amount=amount_total),
        ]
    )


def cheque_preview_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.confirm", locale=locale),
                    callback_data=cheque_wizard_callback(
                        "confirm", telegram_id, issued=issued
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=cheque_wizard_callback("back", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=cheque_wizard_callback(
                        "cancel", telegram_id, issued=issued
                    ).pack(),
                ),
            ],
        ]
    )


def render_cheque_created(
    view: ChequeView,
    *,
    code: str,
    deep_link: str | None,
    locale: str,
) -> str:
    lines = [
        translate("cheque.created.title", locale=locale),
        translate("cheque.created.total", locale=locale, amount=view.amount_total),
        translate(
            "cheque.created.activations",
            locale=locale,
            count=view.activation_limit,
        ),
        translate(
            "cheque.created.per_activation",
            locale=locale,
            amount=view.amount_per_activation,
        ),
        translate("cheque.created.expires", locale=locale, at=_format_time(view.expires_at)),
    ]
    if deep_link is not None:
        lines.append(translate("cheque.created.link", locale=locale, link=deep_link))
    else:
        lines.append(translate("cheque.created.link_unavailable", locale=locale))
    lines.append(translate("cheque.created.code", locale=locale, code=code))
    lines.append(translate("cheque.created.share_hint", locale=locale))
    return "\n".join(lines)


def cheque_created_keyboard(cheque_id: int, locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.open", locale=locale),
                    callback_data=cheque_callback(
                        "open", telegram_id, cheque_id=cheque_id, issued=issued
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.list", locale=locale),
                    callback_data=cheque_callback("list", telegram_id, issued=issued).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                ),
            ],
        ]
    )


def render_cheque_list(page: ChequePage, locale: str) -> str:
    lines = [translate("cheque.list.title", locale=locale)]
    if not page.items:
        lines.append(translate("cheque.list.empty", locale=locale))
        return "\n".join(lines)
    lines.append(
        translate(
            "cheque.list.page",
            locale=locale,
            page=page.page,
            pages=page.pages,
            total=page.total,
        )
    )
    for item in page.items:
        lines.append(
            translate(
                "cheque.list.item",
                locale=locale,
                cheque_id=item.cheque_id,
                status=_status_label(item.status.value, locale),
                claimed=item.activation_count,
                limit=item.activation_limit,
                remaining=item.remaining_amount,
                expires=_format_time(item.expires_at),
            )
        )
    return "\n".join(lines)


def cheque_list_keyboard(page: ChequePage, locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    for item in page.items:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(
                        "cheque.button.open_item",
                        locale=locale,
                        cheque_id=item.cheque_id,
                    ),
                    callback_data=cheque_callback(
                        "open",
                        telegram_id,
                        cheque_id=item.cheque_id,
                        page=page.page,
                        issued=issued,
                    ).pack(),
                )
            ]
        )
    navigation: list[InlineKeyboardButton] = []
    if page.has_previous:
        navigation.append(
            InlineKeyboardButton(
                text=translate("cheque.button.prev", locale=locale),
                callback_data=cheque_callback(
                    "list", telegram_id, page=page.page - 1, issued=issued
                ).pack(),
            )
        )
    if page.has_next:
        navigation.append(
            InlineKeyboardButton(
                text=translate("cheque.button.next", locale=locale),
                callback_data=cheque_callback(
                    "list", telegram_id, page=page.page + 1, issued=issued
                ).pack(),
            )
        )
    if navigation:
        rows.append(navigation)
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("cheque.button.new", locale=locale),
                callback_data=cheque_callback("new", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_cheque_detail(view: ChequeView, *, deep_link: str | None, locale: str) -> str:
    lines = [
        translate("cheque.detail.title", locale=locale, cheque_id=view.cheque_id),
        translate(
            "cheque.detail.status",
            locale=locale,
            status=_status_label(view.status.value, locale),
        ),
        translate("cheque.detail.total", locale=locale, amount=view.amount_total),
        translate(
            "cheque.detail.per_activation",
            locale=locale,
            amount=view.amount_per_activation,
        ),
        translate(
            "cheque.detail.claimed",
            locale=locale,
            count=view.activation_count,
            limit=view.activation_limit,
        ),
        translate("cheque.detail.remaining", locale=locale, amount=view.remaining_amount),
        translate("cheque.detail.expires", locale=locale, at=_format_time(view.expires_at)),
        translate("cheque.detail.created", locale=locale, at=_format_time(view.created_at)),
    ]
    if view.code is not None:
        lines.append(translate("cheque.detail.code", locale=locale, code=view.code))
    if deep_link is not None:
        lines.append(translate("cheque.detail.link", locale=locale, link=deep_link))
    if view.status.value == "cancelled":
        lines.append(translate("cheque.detail.cancelled", locale=locale))
    elif view.status.value == "expired":
        lines.append(translate("cheque.detail.expired", locale=locale))
    return "\n".join(lines)


def cheque_detail_keyboard(
    view: ChequeView, locale: str, telegram_id: int, *, page: int = 1
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    if view.status.value in {"active", "partially_claimed"} and view.remaining_amount > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("cheque.button.cancel", locale=locale),
                    callback_data=cheque_callback(
                        "cancel",
                        telegram_id,
                        cheque_id=view.cheque_id,
                        page=page,
                        issued=issued,
                    ).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("cheque.button.list", locale=locale),
                callback_data=cheque_callback("list", telegram_id, page=page, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_cheque_cancel_confirm(view: ChequeView, locale: str) -> str:
    return "\n".join(
        [
            translate(
                "cheque.cancel.confirm.title",
                locale=locale,
                cheque_id=view.cheque_id,
            ),
            translate(
                "cheque.cancel.confirm.body",
                locale=locale,
                refund=view.remaining_amount,
                claimed=view.activation_count,
                limit=view.activation_limit,
            ),
        ]
    )


def cheque_cancel_confirm_keyboard(
    cheque_id: int, locale: str, telegram_id: int, *, page: int = 1
) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("cheque.cancel.yes", locale=locale),
                    callback_data=cheque_callback(
                        "cancel_confirm",
                        telegram_id,
                        cheque_id=cheque_id,
                        page=page,
                        issued=issued,
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=cheque_callback(
                        "open",
                        telegram_id,
                        cheque_id=cheque_id,
                        page=page,
                        issued=issued,
                    ).pack(),
                )
            ],
        ]
    )


def render_cheque_claim_preview(view: ChequeView, locale: str) -> str:
    return "\n".join(
        [
            translate("cheque.claim.preview.title", locale=locale),
            translate(
                "cheque.claim.preview.amount",
                locale=locale,
                amount=view.amount_per_activation,
            ),
            translate("cheque.claim.preview.total", locale=locale, amount=view.amount_total),
            translate(
                "cheque.claim.preview.progress",
                locale=locale,
                claimed=view.activation_count,
                limit=view.activation_limit,
            ),
            translate(
                "cheque.claim.preview.expires",
                locale=locale,
                at=_format_time(view.expires_at),
            ),
            translate("cheque.claim.preview.hint", locale=locale),
        ]
    )


def cheque_claim_keyboard(
    cheque_id: int,
    token: str,
    locale: str,
    telegram_id: int,
    *,
    issued: int | None = None,
) -> InlineKeyboardMarkup:
    issued_at = issued_now() if issued is None else issued
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("cheque.claim.button", locale=locale),
                    callback_data=cheque_claim_callback(
                        cheque_id, token, telegram_id, issued=issued_at
                    ).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued_at).pack(),
                )
            ],
        ]
    )


def render_cheque_claim_success(outcome, locale: str) -> str:
    return translate(
        "cheque.claim.success",
        locale=locale,
        amount=outcome.amount,
        claimed=outcome.activation_count,
        limit=outcome.activation_limit,
    )


def render_cheque_claim_already(outcome, locale: str) -> str:
    return translate("cheque.claim.already", locale=locale, amount=outcome.amount)


def render_cheque_claim_expired(locale: str) -> str:
    return translate("cheque.claim.expired", locale=locale)


def render_cheque_claim_self(locale: str) -> str:
    return translate("cheque.claim.self", locale=locale)


def cheque_result_keyboard(locale: str, telegram_id: int) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("earn.button.menu", locale=locale),
                    callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
                )
            ]
        ]
    )


# --------------------------------------------------------- mandatory subscription


def _mandatory_status_label(status: str, locale: str) -> str:
    key = f"mandatory.status.{status}"
    text = translate(key, locale=locale)
    return text if text != key else translate("mandatory.status.unknown", locale=locale)


def _mandatory_access_label(state: str, locale: str) -> str:
    key = f"mandatory.access.{state}"
    text = translate(key, locale=locale)
    return text if text != key else translate("mandatory.access.unknown", locale=locale)


def _mandatory_aggregate_label(result: str, locale: str) -> str:
    key = f"mandatory.result.{result}"
    text = translate(key, locale=locale)
    return text if text != key else translate("mandatory.result.error", locale=locale)


def render_mandatory_home(home, locale: str, *, gate_available: bool = False) -> str:
    lines = [translate("mandatory.title", locale=locale)]
    config = home.config
    if config is None:
        lines.append(translate("mandatory.empty", locale=locale))
        lines.append(translate("mandatory.empty.hint", locale=locale))
        return "\n\n".join(lines)
    state = (
        translate("mandatory.config.active", locale=locale)
        if config.is_active
        else translate("mandatory.config.paused", locale=locale)
    )
    lines.append(translate("mandatory.config.line", locale=locale, state=state))
    if not config.items:
        lines.append(translate("mandatory.no_items", locale=locale))
    else:
        for item in config.items:
            kind = (
                translate("mandatory.required", locale=locale)
                if item.is_required
                else translate("mandatory.optional", locale=locale)
            )
            lines.append(
                translate(
                    "mandatory.item_line",
                    locale=locale,
                    title=item.chat.display_title,
                    kind=kind,
                    state=_mandatory_access_label(item.chat.access_state, locale),
                )
            )
        listed = {item.managed_chat_id for item in config.items}
        for chat in home.managed_chats:
            if chat.id in listed or chat.removed_at is not None:
                continue
            lines.append(
                translate(
                    "mandatory.item_line",
                    locale=locale,
                    title=chat.display_title,
                    kind=translate("mandatory.unlisted", locale=locale),
                    state=_mandatory_access_label(chat.access_state, locale),
                )
            )
    if gate_available:
        lines.append(translate("mandatory.gate_available", locale=locale))
    lines.append(translate("mandatory.home.hint", locale=locale))
    return "\n".join(lines)


def mandatory_home_keyboard(
    home,
    telegram_id: int,
    locale: str,
    *,
    gate_available: bool = False,
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    config = home.config
    if config is not None:
        for item in config.items:
            mark = "✅" if item.chat.is_active else "⚠️"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{mark} {item.chat.display_title}",
                        callback_data=mandatory_callback(
                            "open", telegram_id, ref=item.managed_chat_id, issued=issued
                        ).pack(),
                    )
                ]
            )
    listed = {item.managed_chat_id for item in config.items} if config else set()
    for chat in home.managed_chats:
        if chat.id in listed or chat.removed_at is not None:
            continue
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'⚠️' if not chat.is_active else '➕'} {chat.display_title}",
                    callback_data=mandatory_callback(
                        "open", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("mandatory.add_channel", locale=locale),
                callback_data=mandatory_callback("add_channel", telegram_id, issued=issued).pack(),
            ),
            InlineKeyboardButton(
                text=translate("mandatory.add_group", locale=locale),
                callback_data=mandatory_callback("add_group", telegram_id, issued=issued).pack(),
            ),
        ]
    )
    if config is not None and config.items:
        if config.is_active:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=translate("mandatory.verify", locale=locale),
                        callback_data=mandatory_callback(
                            "verify", telegram_id, ref=config.id, issued=issued
                        ).pack(),
                    )
                ]
            )
        toggle = "config_resume" if not config.is_active else "config_pause"
        label = (
            "mandatory.config.resume_button"
            if not config.is_active
            else "mandatory.config.pause_button"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(label, locale=locale),
                    callback_data=mandatory_callback(
                        toggle, telegram_id, ref=config.id, issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("mandatory.history_button", locale=locale),
                    callback_data=mandatory_callback(
                        "history", telegram_id, ref=config.id, issued=issued
                    ).pack(),
                ),
            ]
        )
    if gate_available:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("mandatory.check_subscription", locale=locale),
                    callback_data=mandatory_callback("verify", telegram_id, issued=issued).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("earn.button.menu", locale=locale),
                callback_data=nav_callback("menu", telegram_id, issued=issued).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_mandatory_chat(chat, config, locale: str) -> str:
    lines = [
        translate("mandatory.chat.title", locale=locale, title=chat.display_title),
        translate("mandatory.chat.type", locale=locale, chat_type=chat.chat_type),
        translate("mandatory.chat.telegram_id", locale=locale, chat_id=chat.telegram_chat_id),
        translate(
            "mandatory.chat.access",
            locale=locale,
            state=_mandatory_access_label(chat.access_state, locale),
        ),
        translate(
            "mandatory.chat.bot_status",
            locale=locale,
            status=chat.bot_member_status,
        ),
    ]
    if chat.username:
        lines.append(translate("mandatory.chat.username", locale=locale, username=chat.username))
    if chat.has_invite_link:
        lines.append(
            translate(
                "mandatory.chat.invite_set",
                locale=locale,
                masked=chat.masked_invite_link or "https://t.me/+••••••••",
            )
        )
    if chat.last_checked_at is not None:
        lines.append(
            translate(
                "mandatory.chat.last_checked",
                locale=locale,
                when=chat.last_checked_at.strftime("%Y-%m-%d %H:%M UTC"),
            )
        )
    if config is not None:
        item = next((row for row in config.items if row.managed_chat_id == chat.id), None)
        if item is not None:
            kind = (
                translate("mandatory.required", locale=locale)
                if item.is_required
                else translate("mandatory.optional", locale=locale)
            )
            lines.append(translate("mandatory.chat.item", locale=locale, kind=kind))
        else:
            lines.append(translate("mandatory.chat.not_in_config", locale=locale))
    return "\n".join(lines)


def render_mandatory_confirm_remove(chat, locale: str) -> str:
    return translate("mandatory.remove.confirm", locale=locale, title=chat.display_title)


def mandatory_chat_keyboard(chat, config, telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("mandatory.check_access", locale=locale),
                callback_data=mandatory_callback(
                    "check", telegram_id, ref=chat.id, issued=issued
                ).pack(),
            ),
            InlineKeyboardButton(
                text=translate(
                    "mandatory.resume"
                    if chat.can_resume or chat.access_state == "paused"
                    else "mandatory.pause",
                    locale=locale,
                ),
                callback_data=mandatory_callback(
                    "resume" if chat.can_resume or chat.access_state == "paused" else "pause",
                    telegram_id,
                    ref=chat.id,
                    issued=issued,
                ).pack(),
            ),
        ]
    )
    item = (
        next((row for row in config.items if row.managed_chat_id == chat.id), None)
        if config is not None
        else None
    )
    if item is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(
                        "mandatory.mark_optional"
                        if item.is_required
                        else "mandatory.mark_required",
                        locale=locale,
                    ),
                    callback_data=mandatory_callback(
                        "optional" if item.is_required else "required",
                        telegram_id,
                        ref=chat.id,
                        issued=issued,
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("mandatory.remove_item", locale=locale),
                    callback_data=mandatory_callback(
                        "item_remove", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("mandatory.move_up", locale=locale),
                    callback_data=mandatory_callback(
                        "up", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("mandatory.move_down", locale=locale),
                    callback_data=mandatory_callback(
                        "down", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                ),
            ]
        )
    elif config is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("mandatory.item_add", locale=locale),
                    callback_data=mandatory_callback(
                        "item_add", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                )
            ]
        )
    if chat.is_private:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate(
                        "mandatory.invite_replace"
                        if chat.has_invite_link
                        else "mandatory.invite_set",
                        locale=locale,
                    ),
                    callback_data=mandatory_callback(
                        "invite", telegram_id, ref=chat.id, issued=issued
                    ).pack(),
                )
            ]
        )
        if chat.has_invite_link:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=translate("mandatory.invite_clear", locale=locale),
                        callback_data=mandatory_callback(
                            "invite_clear", telegram_id, ref=chat.id, issued=issued
                        ).pack(),
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("mandatory.remove_chat", locale=locale),
                callback_data=mandatory_callback(
                    "remove", telegram_id, ref=chat.id, issued=issued
                ).pack(),
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("common.back", locale=locale),
                callback_data=mandatory_callback("home", telegram_id, issued=issued).pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mandatory_confirm_keyboard(chat_id: int, telegram_id: int, locale: str) -> InlineKeyboardMarkup:
    issued = issued_now()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translate("mandatory.remove.confirm_button", locale=locale),
                    callback_data=mandatory_callback(
                        "remove_confirm", telegram_id, ref=chat_id, issued=issued
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text=translate("common.cancel", locale=locale),
                    callback_data=mandatory_callback(
                        "open", telegram_id, ref=chat_id, issued=issued
                    ).pack(),
                ),
            ]
        ]
    )


def render_mandatory_verify(report, locale: str, *, gate: bool = False) -> str:
    lines = [
        translate("mandatory.verify.title", locale=locale, name=report.name),
    ]
    if gate:
        lines.append(translate("mandatory.gate.intro", locale=locale))
    if not report.items:
        lines.append(translate("mandatory.verify.none", locale=locale))
    for item in report.items:
        kind = (
            translate("mandatory.required", locale=locale)
            if item.is_required
            else translate("mandatory.optional", locale=locale)
        )
        title = item.title or str(item.managed_chat_id)
        lines.append(
            translate(
                "mandatory.verify.item",
                locale=locale,
                title=title,
                kind=kind,
                status=_mandatory_status_label(item.result.value, locale),
            )
        )
    lines.append(
        translate(
            "mandatory.verify.aggregate",
            locale=locale,
            result=_mandatory_aggregate_label(report.result.value, locale),
        )
    )
    if report.result.value == "pass":
        lines.append(translate("mandatory.verify.pass_hint", locale=locale))
    elif report.result.value == "fail":
        lines.append(translate("mandatory.verify.fail_hint", locale=locale))
    elif report.result.value == "partial":
        lines.append(translate("mandatory.verify.partial_hint", locale=locale))
    else:
        lines.append(translate("mandatory.verify.error_hint", locale=locale))
    if report.has_temporary:
        lines.append(translate("mandatory.verify.retry_hint", locale=locale))
    return "\n".join(lines)


def mandatory_verify_keyboard(
    report, telegram_id: int, locale: str, *, gate: bool = False
) -> InlineKeyboardMarkup:
    issued = issued_now()
    rows: list[list[InlineKeyboardButton]] = []
    for item in report.items:
        if item.result.value == "pass" or not item.join_link:
            continue
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("mandatory.verify.join", locale=locale, title=item.title or "—"),
                    url=item.join_link,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translate("mandatory.verify.again", locale=locale),
                callback_data=mandatory_callback(
                    "verify", telegram_id, ref=report.config_id, issued=issued
                ).pack(),
            )
        ]
    )
    if not gate:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translate("common.back", locale=locale),
                    callback_data=mandatory_callback("home", telegram_id, issued=issued).pack(),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_mandatory_history(runs, locale: str) -> str:
    lines = [translate("mandatory.history.title", locale=locale)]
    if not runs:
        lines.append(translate("mandatory.history.empty", locale=locale))
    for run in runs:
        lines.append(
            translate(
                "mandatory.history.line",
                locale=locale,
                when=run.checked_at.strftime("%Y-%m-%d %H:%M UTC"),
                result=_mandatory_aggregate_label(run.result, locale),
            )
        )
    return "\n".join(lines)


def render_mandatory_add_prompt(kind: str, locale: str) -> str:
    return translate(f"mandatory.add.prompt.{kind}", locale=locale)


def render_mandatory_invite_prompt(locale: str) -> str:
    return translate("mandatory.invite.prompt", locale=locale)
