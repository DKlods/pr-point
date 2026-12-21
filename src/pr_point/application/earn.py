"""Earn listing, eligibility, explicit start, hide, and report services."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, false, func, or_, select, text, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.auto_sources import source_username_is_safe
from pr_point.application.campaign_anomaly import (
    AUTO_REVIEW_ELIGIBLE_STATUSES,
    detect_auto_escrow_anomaly,
    is_policy_review_campaign,
    load_existing_campaign_escrow,
    route_auto_campaign_to_policy_review,
)
from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.nonces import new_web_app_nonce
from pr_point.application.reactions import (
    ReactionConfigError,
    requirement_from_config,
)
from pr_point.domain.enums import (
    AttemptStatus,
    AutoSourceStatus,
    AutoWorkStatus,
    CampaignStatus,
    CampaignTargetType,
    LedgerOperationType,
    ReportStatus,
    ReportTargetType,
    TaskStatus,
    TaskType,
    UserStatus,
    VerifierMode,
    WalletAccountStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec, attempt_reserve_key
from pr_point.domain.policies import (
    DEFAULT_VIEW_CONFIRM_DELAY_SECONDS,
    MAX_VIEW_CONFIRM_DELAY_SECONDS,
    MIN_VIEW_CONFIRM_DELAY_SECONDS,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourcePost,
    Campaign,
    CampaignCountry,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    TaskSubmission,
    UserHiddenTask,
)
from pr_point.infrastructure.db.models.trust import Report
from pr_point.infrastructure.db.models.wallet import WalletAccount

ACTIVE_ATTEMPT_STATUSES = (
    AttemptStatus.STARTED,
    AttemptStatus.WAITING,
    AttemptStatus.SUBMITTED,
    AttemptStatus.PENDING_RETENTION,
)
CATEGORY_TASK_TYPES = {
    "channel": TaskType.SUBSCRIBE_CHANNEL,
    "group": TaskType.SUBSCRIBE_GROUP,
    "view_post": TaskType.VIEW_POST,
    "reaction": TaskType.REACTION,
    "bot_action": TaskType.BOT_ACTION,
    "web_app": TaskType.WEB_APP,
    "premium_boost": TaskType.PREMIUM_BOOST,
}
CATEGORY_TARGET_TYPES = {
    "channel": CampaignTargetType.CHANNEL,
    "group": CampaignTargetType.GROUP,
    "view_post": CampaignTargetType.POST,
    "reaction": CampaignTargetType.CHANNEL,
    "bot_action": CampaignTargetType.BOT,
    "web_app": CampaignTargetType.WEB_APP,
    "premium_boost": CampaignTargetType.CHANNEL,
}
# Categories whose attempts are completed by a screenshot reviewed by the
# campaign owner. They are only offered as manual when the task declares
# ``verifier_mode = manual``; an automatic declaration is never downgraded.
MANUAL_CATEGORIES = frozenset({"reaction", "bot_action", "web_app", "premium_boost"})
CHAT_CATEGORIES = frozenset({"channel", "group", "reaction", "premium_boost"})
REPORT_REASONS = ("spam", "misleading", "prohibited", "broken_target", "other")
EARN_PAGE_SIZE = 5

# Public Telegram post links only. Private invite and /c/ links are secrets and
# are never rendered, logged, or used as view-post targets.
_POST_HOSTS = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me"})
_POST_PATH_RE = re.compile(r"^/([A-Za-z0-9_]{4,})/([1-9][0-9]*)/?$")
_POST_URL_SQL_PATTERN = (
    r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/[A-Za-z0-9_]{4,}/[1-9][0-9]*/?"
    r"(?:\?[A-Za-z0-9_=&%.-]*)?$"
)

# Small, explicit selector. Country matching uses only this stored field; the
# product never infers location from Telegram or IP data.
COUNTRY_CHOICES: tuple[str, ...] = (
    "RU",
    "KZ",
    "BY",
    "UA",
    "UZ",
    "KG",
    "TJ",
    "AM",
    "AZ",
    "GE",
    "MD",
    "TR",
    "AE",
    "DE",
    "GB",
    "US",
    "CA",
    "IN",
    "ID",
    "BR",
)


class EarnError(Exception):
    code = "unavailable"

    def __init__(self, message: str = "") -> None:
        super().__init__(message or self.code)


class TaskNotFoundError(EarnError):
    code = "task_not_found"


class TaskNotAvailableError(EarnError):
    code = "task_not_available"


class AlreadyCompletedError(EarnError):
    code = "already_completed"


class AlreadySubscribedError(EarnError):
    code = "already_subscribed"


class CampaignExhaustedError(EarnError):
    code = "campaign_exhausted"


class UserNotEligibleError(EarnError):
    code = "not_eligible"


class DuplicateReportError(EarnError):
    code = "report_duplicate"


class AttemptNotFoundError(EarnError):
    code = "attempt_not_found"


class AttemptNotActiveError(EarnError):
    code = "attempt_not_active"


class AttemptNotOwnedError(EarnError):
    code = "attempt_not_owned"


class HideBlockedError(EarnError):
    code = "hide_blocked_active"

    def __init__(self, attempt_id: int, expires_at: datetime) -> None:
        super().__init__(f"attempt {attempt_id} is still active")
        self.attempt_id = attempt_id
        self.expires_at = expires_at


class AlreadyActiveError(EarnError):
    code = "already_active"

    def __init__(self, attempt_id: int, expires_at: datetime) -> None:
        super().__init__(f"attempt {attempt_id} is already active")
        self.attempt_id = attempt_id
        self.expires_at = expires_at


@dataclass(frozen=True, slots=True)
class EarnTaskCard:
    task_id: int
    campaign_id: int
    category: str
    title: str
    instructions: str
    reward_points: int
    gross_points: int
    fee_rate_bps: int
    retention_days: int | None
    premium_only: bool
    countries: tuple[str, ...]
    target_url: str | None
    task_status: str
    campaign_status: str
    existing_attempt_id: int | None
    can_start: bool
    view_delay_seconds: int | None = None
    confirm_after: datetime | None = None
    view_remaining_seconds: int | None = None
    attempt_nonce: str | None = None
    attempt_user_id: int | None = None
    attempt_expires_at: datetime | None = None
    verifier_mode: str = VerifierMode.AUTOMATIC.value
    target_bot_username: str | None = None
    web_app_nonce: str | None = None
    attempt_status: str | None = None
    submission_status: str | None = None


@dataclass(frozen=True, slots=True)
class EarnPage:
    category: str
    page: int
    page_size: int
    total: int
    items: tuple[EarnTaskCard, ...]

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def has_previous(self) -> bool:
        return self.page > 1


@dataclass(frozen=True, slots=True)
class EarnCounts:
    channel: int
    group: int
    view_post: int
    reaction: int = 0
    bot_action: int = 0
    web_app: int = 0
    premium_boost: int = 0


@dataclass(frozen=True, slots=True)
class StartContext:
    task_id: int
    campaign_id: int
    task_type: str
    category: str
    chat_id: int | None
    title: str
    target_url: str | None
    gross_points: int
    fee_rate_bps: int
    target_message_id: int | None = None
    view_delay_seconds: int | None = None
    verifier_mode: str = VerifierMode.AUTOMATIC.value
    web_app_nonce: str | None = None


@dataclass(frozen=True, slots=True)
class StartResult:
    attempt_id: int
    task_id: int
    expires_at: datetime
    already_active: bool
    web_app_nonce: str | None = None


@dataclass(frozen=True, slots=True)
class AttemptContext:
    attempt_id: int
    task_id: int
    campaign_id: int
    task_type: str
    category: str
    chat_id: int | None
    title: str
    target_url: str | None
    expires_at: datetime
    status: str
    confirm_after: datetime | None = None
    view_delay_seconds: int | None = None
    verifier_mode: str = VerifierMode.AUTOMATIC.value
    target_bot_username: str | None = None
    web_app_nonce: str | None = None


def safe_target_url(value: str | None) -> str | None:
    """Return a public http(s) URL only; invite links and arbitrary text are hidden.

    Private invite links are secrets: they are never turned into buttons and
    never logged. This phase does not create invite links.
    """
    if not value:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    if any(char.isspace() for char in value):
        return None
    path = parts.path.lower()
    if path.startswith("/+") or "/joinchat/" in path:
        return None
    if "invite" in (parts.query or "").lower():
        return None
    return value


def safe_post_url(value: str | None) -> str | None:
    """Return a public Telegram post URL, or ``None`` for anything else.

    Accepted form: ``https://t.me/<public_username>/<message_id>`` (optionally
    with a harmless query such as ``?single``). Invite links, ``/c/`` links,
    fragments, and non-Telegram hosts are rejected so they cannot leak.
    """
    if not value or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or host not in _POST_HOSTS:
        return None
    if parts.username or parts.password or parts.fragment:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port not in (None, 80, 443):
        return None
    if "invite" in (parts.query or "").lower():
        return None
    match = _POST_PATH_RE.match(parts.path)
    if match is None:
        return None
    return value


def post_message_id(value: str | None) -> int | None:
    """Extract the numeric message ID from a validated public post URL."""
    safe = safe_post_url(value)
    if safe is None:
        return None
    match = _POST_PATH_RE.match(urlsplit(safe).path)
    return int(match.group(2)) if match is not None else None


def post_url_username(value: str | None) -> str | None:
    """Extract the public username embedded in a validated post URL."""
    safe = safe_post_url(value)
    if safe is None:
        return None
    match = _POST_PATH_RE.match(urlsplit(safe).path)
    return match.group(1) if match is not None else None


def category_for(task_type: TaskType) -> str:
    if task_type is TaskType.SUBSCRIBE_CHANNEL:
        return "channel"
    if task_type is TaskType.SUBSCRIBE_GROUP:
        return "group"
    if task_type is TaskType.VIEW_POST:
        return "view_post"
    if task_type is TaskType.REACTION:
        return "reaction"
    if task_type is TaskType.BOT_ACTION:
        return "bot_action"
    if task_type is TaskType.WEB_APP:
        return "web_app"
    if task_type is TaskType.PREMIUM_BOOST:
        return "premium_boost"
    raise TaskNotAvailableError(f"unsupported task type: {task_type}")


def safe_web_app_url(value: str | None) -> str | None:
    """Return an HTTPS Mini App URL only.

    Web App URLs are opened by Telegram, so a plain ``http`` link, credentials,
    or a fragment is rejected. Private invite links are never produced here.
    """
    safe = safe_target_url(value)
    if safe is None:
        return None
    try:
        parts = urlsplit(safe)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.fragment or parts.username or parts.password:
        return None
    return safe


def category_target_url(task: Task, campaign: Campaign, category: str) -> str | None:
    if category == "view_post":
        # Auto-post tasks snapshot the URL on the task; manual post tasks keep it
        # on the campaign. The task snapshot wins so a renamed/unlinked source
        # never changes an already published task.
        return safe_post_url(task.target_url or campaign.target_url)
    if category == "bot_action":
        username = (task.target_bot_username or "").strip().lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9_]{4,32}", username):
            return f"https://t.me/{username}"
        return safe_target_url(campaign.target_url)
    if category == "web_app":
        return safe_web_app_url(task.web_app_url or campaign.target_url)
    return safe_target_url(campaign.target_url)


def _target_label(task: Task, campaign: Campaign) -> str:
    if campaign.title:
        return campaign.title
    first_line = task.instructions.strip().splitlines()[0] if task.instructions.strip() else ""
    return first_line[:80] or f"Task {task.id}"


def reward_for(gross: int, fee_rate_bps: int) -> int:
    return gross - (gross * fee_rate_bps // 10_000)


class EarnService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        view_confirm_delay_seconds: int = DEFAULT_VIEW_CONFIRM_DELAY_SECONDS,
        view_confirm_secret: str | None = None,
        clock: Clock | None = None,
        reaction_updates_enabled: bool = True,
        web_app_enabled: bool = False,
        web_app_bot_token_configured: bool = False,
        web_app_attestation_configured: bool = False,
    ) -> None:
        if not (
            MIN_VIEW_CONFIRM_DELAY_SECONDS
            <= view_confirm_delay_seconds
            <= MAX_VIEW_CONFIRM_DELAY_SECONDS
        ):
            raise ValueError("view confirmation delay is outside the accepted range")
        self.session = session
        self.ledger = WalletLedgerService(session)
        self.view_confirm_delay_seconds = view_confirm_delay_seconds
        self.view_confirm_secret = view_confirm_secret
        self.clock = clock or DatabaseClock()
        self.reaction_updates_enabled = reaction_updates_enabled
        self.web_app_enabled = web_app_enabled
        self.web_app_bot_token_configured = web_app_bot_token_configured
        self.web_app_attestation_configured = web_app_attestation_configured

    async def _get_user(self, user_id: int) -> User:
        user = await self.session.get(User, user_id)
        if user is None:
            raise UserNotEligibleError("user does not exist")
        return user

    def _view_delay_seconds(self, task: Task) -> int:
        """Resolve and validate a view-post delay.

        A task may pin its own delay in ``verifier_config``. Otherwise the
        deployment setting configured on the service applies. Invalid values
        are rejected before any attempt or reservation is created; they are
        never silently converted to zero.
        """
        configured = (task.verifier_config or {}).get("confirm_delay_seconds")
        if configured is None:
            delay = self.view_confirm_delay_seconds
        elif isinstance(configured, bool) or not isinstance(configured, int):
            raise TaskNotAvailableError("view confirmation delay is invalid")
        else:
            delay = configured
        if not (MIN_VIEW_CONFIRM_DELAY_SECONDS <= delay <= MAX_VIEW_CONFIRM_DELAY_SECONDS):
            raise TaskNotAvailableError("view confirmation delay is invalid")
        return delay

    def _eligible_conditions(self, user: User, category: str) -> list[object]:
        task_type = CATEGORY_TASK_TYPES[category]
        target_type = CATEGORY_TARGET_TYPES[category]
        active_attempt_count = (
            select(func.count(TaskAttempt.id))
            .where(
                TaskAttempt.task_id == Task.id,
                TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
            .correlate(Task)
            .scalar_subquery()
        )
        escrow_balance = (
            select(func.coalesce(WalletAccount.balance, 0))
            .where(
                WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                WalletAccount.owner_id == Campaign.id,
                WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                WalletAccount.currency == "PTS",
            )
            .correlate(Campaign)
            .scalar_subquery()
        )
        has_countries = (
            select(CampaignCountry.campaign_id)
            .where(CampaignCountry.campaign_id == Campaign.id)
            .exists()
        )
        country_matches = (
            select(CampaignCountry.campaign_id)
            .where(
                CampaignCountry.campaign_id == Campaign.id,
                CampaignCountry.country_code == user.country_code,
            )
            .exists()
            if user.country_code
            else false()
        )
        auto_identity_safe = or_(
            Task.source_post_id.is_(None),
            select(AutoSourceConnection.id)
            .join(
                AutoCampaign,
                AutoCampaign.source_connection_id == AutoSourceConnection.id,
            )
            .where(
                AutoCampaign.campaign_id == Campaign.id,
                AutoSourceConnection.username_stale.is_(False),
                AutoSourceConnection.status == AutoSourceStatus.ACTIVE,
                AutoSourceConnection.ingestion_enabled.is_(True),
                AutoSourceConnection.bot_is_member.is_(True),
                AutoSourceConnection.verified_username.is_not(None),
                func.lower(AutoSourceConnection.username)
                == func.lower(AutoSourceConnection.verified_username),
                # A task URL snapshot must still match the owner-verified
                # username; a rename never silently rewrites old task URLs.
                func.lower(func.coalesce(Task.target_url, ""))
                == func.lower(
                    func.concat(
                        "https://t.me/",
                        AutoSourceConnection.verified_username,
                        "/",
                        Task.source_message_id,
                    )
                ),
            )
            .exists(),
        )
        conditions = [
            Task.task_type == task_type,
            Task.status == TaskStatus.ACTIVE,
            Campaign.target_type == target_type,
            Campaign.status == CampaignStatus.ACTIVE,
            Campaign.owner_id != user.id,
            true() if user.is_premium else Campaign.premium_only.is_(False),
            Campaign.expires_at.is_(None) | (Campaign.expires_at > func.clock_timestamp()),
            Task.completed_count + active_attempt_count < Task.max_completions,
            escrow_balance >= Campaign.gross_cost_per_completion,
            or_(~has_countries, country_matches),
            auto_identity_safe,
            # An edited source post must disappear from the catalogue immediately,
            # even while already-started attempts are still allowed to settle.
            or_(
                Task.source_post_id.is_(None),
                select(AutoSourcePost.id)
                .where(
                    AutoSourcePost.id == Task.source_post_id,
                    AutoSourcePost.revision == Task.source_revision,
                )
                .exists(),
            ),
        ]
        if category == "view_post":
            # A timed-confirmation target must be a public post link. Malformed
            # or private targets are not shown as functional tasks. Auto-post
            # tasks carry the snapshot on the task row.
            conditions.extend(
                [
                    func.lower(func.coalesce(Task.target_url, Campaign.target_url)).op("~")(
                        _POST_URL_SQL_PATTERN
                    ),
                    Campaign.verification_mode == VerifierMode.TIMED_CONFIRMATION,
                    Task.verifier_mode == VerifierMode.TIMED_CONFIRMATION,
                ]
            )
        elif category == "reaction":
            # The target must be a concrete post. Automatic mode is offered only
            # when this deployment actually requests personal reaction updates.
            target_message = func.coalesce(Task.target_message_id, Campaign.target_message_id)
            conditions.extend(
                [
                    func.coalesce(Task.target_chat_id, Campaign.target_chat_id).is_not(None),
                    # A concrete message may be stored, or resolved from a public
                    # post URL at event time. Both are valid reaction targets.
                    or_(
                        target_message.is_not(None),
                        func.lower(Campaign.target_url).op("~")(_POST_URL_SQL_PATTERN),
                    ),
                    Task.verifier_mode.in_([VerifierMode.AUTOMATIC, VerifierMode.MANUAL]),
                ]
            )
            if not self.reaction_updates_enabled:
                conditions.append(Task.verifier_mode == VerifierMode.MANUAL)
        elif category == "bot_action":
            # No third-party bot integration is implemented, so only the
            # explicitly declared manual screenshot flow is listed.
            conditions.extend(
                [
                    Task.verifier_mode == VerifierMode.MANUAL,
                    or_(
                        Task.target_bot_username.is_not(None),
                        Campaign.target_url.is_not(None),
                    ),
                ]
            )
        elif category == "web_app":
            conditions.append(func.coalesce(Task.web_app_url, Campaign.target_url).is_not(None))
            if (
                self.web_app_enabled
                and self.web_app_bot_token_configured
                and self.web_app_attestation_configured
            ):
                conditions.append(
                    Task.verifier_mode.in_([VerifierMode.MANUAL, VerifierMode.WEB_APP])
                )
            else:
                conditions.append(Task.verifier_mode == VerifierMode.MANUAL)
        elif category == "premium_boost":
            conditions.extend(
                [
                    func.coalesce(Task.target_chat_id, Campaign.target_chat_id).is_not(None),
                    Task.verifier_mode.in_([VerifierMode.AUTOMATIC, VerifierMode.MANUAL]),
                    # Premium is an eligibility requirement, never proof of a
                    # boost. The actual boost is checked separately.
                    true() if user.is_premium else false(),
                ]
            )
        else:
            conditions.append(
                func.coalesce(Task.target_chat_id, Campaign.target_chat_id).is_not(None)
            )
        return conditions

    async def _base_query(self, user: User, category: str):
        conditions = self._eligible_conditions(user, category)
        active_attempt = (
            select(TaskAttempt.id)
            .where(
                TaskAttempt.task_id == Task.id,
                TaskAttempt.user_id == user.id,
                TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
            .exists()
        )
        completed = (
            select(TaskCompletion.id)
            .where(TaskCompletion.task_id == Task.id, TaskCompletion.user_id == user.id)
            .exists()
        )
        hidden = (
            select(UserHiddenTask.task_id)
            .where(UserHiddenTask.user_id == user.id, UserHiddenTask.task_id == Task.id)
            .exists()
        )
        return (
            select(Task, Campaign)
            .join(Campaign, Campaign.id == Task.campaign_id)
            .where(
                Task.task_type == CATEGORY_TASK_TYPES[category],
                Campaign.target_type == CATEGORY_TARGET_TYPES[category],
                ~hidden,
                ~completed,
                or_(and_(*conditions), active_attempt),
            )
        )

    async def list_page(
        self,
        user_id: int,
        category: str,
        *,
        page: int = 1,
        page_size: int = EARN_PAGE_SIZE,
    ) -> EarnPage:
        if category not in CATEGORY_TASK_TYPES:
            raise TaskNotAvailableError(f"unknown category: {category}")
        user = await self._get_user(user_id)
        page_size = min(max(1, page_size), 20)
        base = await self._base_query(user, category)
        total = (
            await self.session.execute(
                select(func.count()).select_from(base.with_only_columns(Task.id).subquery())
            )
        ).scalar_one()
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, page), pages)
        rows = (
            await self.session.execute(
                base.order_by(Task.created_at.desc(), Task.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        campaign_ids = [campaign.id for _, campaign in rows]
        task_ids = [task.id for task, _ in rows]
        sources = await self._auto_sources_for_campaigns(campaign_ids)
        countries: dict[int, list[str]] = {}
        if campaign_ids:
            for campaign_id, code in (
                await self.session.execute(
                    select(CampaignCountry.campaign_id, CampaignCountry.country_code)
                    .where(CampaignCountry.campaign_id.in_(campaign_ids))
                    .order_by(CampaignCountry.campaign_id, CampaignCountry.country_code)
                )
            ).all():
                countries.setdefault(campaign_id, []).append(code)
        attempts: dict[int, TaskAttempt] = {}
        if task_ids:
            for attempt in (
                await self.session.execute(
                    select(TaskAttempt)
                    .where(
                        TaskAttempt.task_id.in_(task_ids),
                        TaskAttempt.user_id == user.id,
                        TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                    )
                    .order_by(TaskAttempt.id.desc())
                )
            ).scalars():
                attempts.setdefault(attempt.task_id, attempt)
        submissions = await self._latest_submission_statuses(
            [attempt.id for attempt in attempts.values()]
        )
        current = await self.clock.now(self.session)
        cards = tuple(
            self._card(
                task,
                campaign,
                countries.get(campaign.id, []),
                attempts.get(task.id),
                current,
                submissions.get(attempts[task.id].id) if task.id in attempts else None,
                source_safe=self._auto_task_identity_safe(task, sources.get(campaign.id)),
                source_ready=(
                    task.source_post_id is None or self._auto_source_ready(sources.get(campaign.id))
                ),
            )
            for task, campaign in rows
        )
        return EarnPage(
            category=category,
            page=page,
            page_size=page_size,
            total=total,
            items=cards,
        )

    async def counts(self, user_id: int) -> EarnCounts:
        totals = {
            category: (await self.list_page(user_id, category, page=1, page_size=1)).total
            for category in CATEGORY_TASK_TYPES
        }
        return EarnCounts(**totals)

    def _card(
        self,
        task: Task,
        campaign: Campaign,
        countries: list[str],
        attempt: TaskAttempt | None,
        now: datetime,
        submission_status: str | None = None,
        *,
        source_safe: bool = True,
        source_ready: bool = True,
    ) -> EarnTaskCard:
        category = category_for(task.task_type)
        reward = reward_for(campaign.gross_cost_per_completion, campaign.fee_rate_bps)
        is_view_post = category == "view_post"
        target_url = category_target_url(task, campaign, category) if source_safe else None
        target_ready = source_safe
        if is_view_post:
            target_ready = (
                target_ready
                and target_url is not None
                and campaign.verification_mode is VerifierMode.TIMED_CONFIRMATION
                and task.verifier_mode is VerifierMode.TIMED_CONFIRMATION
            )
        elif category == "reaction":
            try:
                requirement_from_config(task.verifier_config)
            except ReactionConfigError:
                target_ready = False
            if task.verifier_mode is VerifierMode.AUTOMATIC and not self.reaction_updates_enabled:
                target_ready = False
            if task.verifier_mode not in {VerifierMode.AUTOMATIC, VerifierMode.MANUAL}:
                target_ready = False
            if (campaign.target_message_id or task.target_message_id) is None and post_message_id(
                campaign.target_url
            ) is None:
                target_ready = False
        elif category == "bot_action":
            target_ready = (
                target_ready
                and task.verifier_mode is VerifierMode.MANUAL
                and target_url is not None
            )
        elif category == "web_app":
            target_ready = (
                target_ready
                and target_url is not None
                and task.verifier_mode
                in {
                    VerifierMode.MANUAL,
                    VerifierMode.WEB_APP,
                }
            )
            if task.verifier_mode is VerifierMode.WEB_APP:
                target_ready = (
                    target_ready
                    and self.web_app_enabled
                    and self.web_app_bot_token_configured
                    and self.web_app_attestation_configured
                )
        elif category == "premium_boost":
            target_ready = target_ready and (
                (campaign.target_chat_id or task.target_chat_id) is not None
                and task.verifier_mode in {VerifierMode.AUTOMATIC, VerifierMode.MANUAL}
            )
        view_delay = None
        view_remaining = None
        if is_view_post:
            try:
                view_delay = self._view_delay_seconds(task)
            except TaskNotAvailableError:
                view_delay = None
            if attempt is not None:
                snapshot = (attempt.verifier_payload or {}).get("required_delay_seconds")
                if snapshot is not None:
                    try:
                        view_delay = int(snapshot)
                    except TypeError, ValueError:
                        view_delay = None
            if (
                view_delay is None
                or not MIN_VIEW_CONFIRM_DELAY_SECONDS
                <= view_delay
                <= MAX_VIEW_CONFIRM_DELAY_SECONDS
                or self.view_confirm_secret is None
            ):
                target_ready = False
            if attempt is not None and attempt.confirm_after is not None:
                view_remaining = max(0, math.ceil((attempt.confirm_after - now).total_seconds()))
        can_start = (
            source_safe
            and source_ready
            and task.status is TaskStatus.ACTIVE
            and campaign.status is CampaignStatus.ACTIVE
            and attempt is None
            and target_ready
        )
        web_app_nonce = None
        if attempt is not None and category == "web_app":
            state = (attempt.verifier_payload or {}).get("web_app")
            if isinstance(state, dict) and isinstance(state.get("nonce"), str):
                web_app_nonce = state["nonce"]
        return EarnTaskCard(
            task_id=task.id,
            campaign_id=campaign.id,
            category=category,
            title=_target_label(task, campaign),
            instructions=task.instructions,
            reward_points=reward,
            gross_points=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
            retention_days=task.retention_days or campaign.retention_days,
            premium_only=campaign.premium_only,
            countries=tuple(countries),
            target_url=target_url,
            task_status=task.status.value,
            campaign_status=campaign.status.value,
            existing_attempt_id=attempt.id if attempt is not None else None,
            can_start=can_start,
            view_delay_seconds=view_delay,
            confirm_after=attempt.confirm_after if attempt is not None else None,
            view_remaining_seconds=view_remaining,
            attempt_nonce=str(attempt.nonce) if attempt is not None else None,
            attempt_user_id=attempt.user_id if attempt is not None else None,
            attempt_expires_at=attempt.expires_at if attempt is not None else None,
            verifier_mode=task.verifier_mode.value,
            target_bot_username=task.target_bot_username,
            web_app_nonce=web_app_nonce,
            attempt_status=attempt.status.value if attempt is not None else None,
            submission_status=submission_status,
        )

    async def _latest_submission_statuses(self, attempt_ids: list[int]) -> dict[int, str]:
        if not attempt_ids:
            return {}
        rows = (
            await self.session.execute(
                select(
                    TaskSubmission.attempt_id,
                    TaskSubmission.review_status,
                )
                .where(TaskSubmission.attempt_id.in_(attempt_ids))
                .order_by(TaskSubmission.attempt_id, TaskSubmission.sequence_no.desc())
            )
        ).all()
        latest: dict[int, str] = {}
        for attempt_id, status in rows:
            latest.setdefault(attempt_id, status.value)
        return latest

    async def get_card(self, user_id: int, task_id: int) -> EarnTaskCard:
        user = await self._get_user(user_id)
        row = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(Task.id == task_id)
            )
        ).one_or_none()
        if row is None:
            raise TaskNotFoundError()
        task, campaign = row
        if task.task_type not in set(CATEGORY_TASK_TYPES.values()):
            raise TaskNotAvailableError()
        attempt = await self.load_active_attempt(user.id, task.id)
        countries = list(
            (
                await self.session.execute(
                    select(CampaignCountry.country_code)
                    .where(CampaignCountry.campaign_id == campaign.id)
                    .order_by(CampaignCountry.country_code)
                )
            ).scalars()
        )
        submissions = await self._latest_submission_statuses(
            [attempt.id] if attempt is not None else []
        )
        current = await self.clock.now(self.session)
        source = (
            await self._auto_source_for_campaign(campaign.id)
            if task.source_post_id is not None
            else None
        )
        return self._card(
            task,
            campaign,
            countries,
            attempt,
            current,
            submissions.get(attempt.id) if attempt is not None else None,
            source_safe=self._auto_task_identity_safe(task, source),
            source_ready=(task.source_post_id is None or self._auto_source_ready(source)),
        )

    async def _validate_common(
        self,
        user: User,
        task: Task,
        campaign: Campaign,
        category: str,
        now: datetime,
        *,
        check_capacity: bool,
        auto_campaign: AutoCampaign | None = None,
        route_anomaly: bool = False,
    ) -> int | None:
        if user.status is not UserStatus.ACTIVE:
            raise UserNotEligibleError("user cannot start new attempts")
        if task.status is not TaskStatus.ACTIVE or campaign.status is not CampaignStatus.ACTIVE:
            raise TaskNotAvailableError("task is not active")
        if category == "view_post" and self.view_confirm_secret is None:
            raise TaskNotAvailableError("view confirmation is not configured")
        if campaign.owner_id == user.id:
            raise UserNotEligibleError("owner cannot perform own task")
        if campaign.expires_at is not None and campaign.expires_at <= now:
            raise TaskNotAvailableError("campaign expired")
        source: AutoSourceConnection | None = None
        if task.source_post_id is not None:
            source = await self._auto_source_for_campaign(campaign.id)
            if not self._auto_source_ready(source):
                raise TaskNotAvailableError("source is unavailable")
            if not self._auto_task_identity_safe(task, source):
                raise TaskNotAvailableError("source username is not verified")
        if check_capacity:
            completed_total: int | None = None
            active_reservations: int | None = None
            if task.source_post_id is not None:
                completed_total, active_reservations = await self._auto_campaign_usage(campaign)
                anomaly = await detect_auto_escrow_anomaly(
                    self.session,
                    campaign,
                    completed_total=completed_total,
                    active_reservations=active_reservations,
                    flush=False,
                )
                if anomaly is not None:
                    # Missing/negative escrow or an unexplained shortfall with
                    # C < M outside reservation pressure is an invariant
                    # anomaly, never ordinary budget exhaustion. A locked
                    # Start transition routes the campaign to policy review
                    # and must persist even though Start itself is rejected;
                    # preflight remains strictly read-only.
                    if route_anomaly:
                        if auto_campaign is None:
                            raise TaskNotAvailableError("auto campaign is missing")
                        await route_auto_campaign_to_policy_review(
                            self.session,
                            campaign,
                            auto_campaign=auto_campaign,
                            anomaly=anomaly,
                        )
                    error = CampaignExhaustedError("campaign escrow anomaly requires policy review")
                    if route_anomaly:
                        error.commit_on_raise = True
                    raise error
            active = (
                await self.session.execute(
                    select(func.count(TaskAttempt.id)).where(
                        TaskAttempt.task_id == task.id,
                        TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                    )
                )
            ).scalar_one()
            if task.completed_count + active >= task.max_completions:
                raise CampaignExhaustedError("task capacity reached")
            if task.source_post_id is not None:
                assert completed_total is not None and active_reservations is not None
                if completed_total >= campaign.max_completions:
                    raise CampaignExhaustedError("campaign capacity reached")
                if (
                    completed_total < campaign.max_completions
                    and completed_total + active_reservations >= campaign.max_completions
                ):
                    # Temporary reservation pressure: every remaining slot is
                    # already reserved by a live attempt. Reject this new Start
                    # without declaring permanent exhaustion or mutating state.
                    raise TaskNotAvailableError("reservation pressure")
            else:
                escrow_balance = (
                    await self.session.execute(
                        select(func.coalesce(WalletAccount.balance, 0)).where(
                            WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                            WalletAccount.owner_id == campaign.id,
                            WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                            WalletAccount.currency == "PTS",
                        )
                    )
                ).scalar_one_or_none() or 0
                if escrow_balance < campaign.gross_cost_per_completion:
                    raise CampaignExhaustedError("campaign escrow cannot cover one completion")
        if campaign.premium_only and not user.is_premium:
            raise UserNotEligibleError("premium is required")
        if await self._has_completion(user.id, task.id):
            raise AlreadyCompletedError()
        country_codes = list(
            (
                await self.session.execute(
                    select(CampaignCountry.country_code).where(
                        CampaignCountry.campaign_id == campaign.id
                    )
                )
            ).scalars()
        )
        if country_codes and user.country_code not in country_codes:
            raise UserNotEligibleError("country does not match")
        chat_id = campaign.target_chat_id or task.target_chat_id
        if campaign.target_type is not CATEGORY_TARGET_TYPES[category]:
            raise TaskNotAvailableError("target type mismatch")
        if category == "view_post":
            if safe_post_url(task.target_url or campaign.target_url) is None:
                raise TaskNotAvailableError("post url is invalid")
            if campaign.verification_mode is not VerifierMode.TIMED_CONFIRMATION:
                raise TaskNotAvailableError("post task is not timed confirmation")
            if task.verifier_mode is not VerifierMode.TIMED_CONFIRMATION:
                raise TaskNotAvailableError("post task is not timed confirmation")
            expected = post_message_id(task.target_url or campaign.target_url)
            declared = campaign.target_message_id or task.target_message_id
            if declared is not None and expected is not None and declared != expected:
                raise TaskNotAvailableError("post url and message id disagree")
            return chat_id
        if category == "reaction":
            if chat_id is None:
                raise TaskNotAvailableError("target chat is missing")
            if (campaign.target_message_id or task.target_message_id) is None and post_message_id(
                campaign.target_url
            ) is None:
                raise TaskNotAvailableError("target message is missing")
            try:
                requirement_from_config(task.verifier_config)
            except ReactionConfigError as exc:
                raise TaskNotAvailableError("reaction configuration is invalid") from exc
            if task.verifier_mode not in {VerifierMode.AUTOMATIC, VerifierMode.MANUAL}:
                raise TaskNotAvailableError("reaction mode is not supported")
            if task.verifier_mode is VerifierMode.AUTOMATIC and not self.reaction_updates_enabled:
                raise TaskNotAvailableError("reaction updates are not requested by this deployment")
            return chat_id
        if category == "bot_action":
            if task.verifier_mode is not VerifierMode.MANUAL:
                raise TaskNotAvailableError("bot action integration is not supported")
            if category_target_url(task, campaign, category) is None:
                raise TaskNotAvailableError("bot target is missing")
            return None
        if category == "web_app":
            if category_target_url(task, campaign, category) is None:
                raise TaskNotAvailableError("web app url is invalid")
            if task.verifier_mode is VerifierMode.WEB_APP:
                if not self.web_app_enabled:
                    raise TaskNotAvailableError("web app confirmation is not enabled")
                if not self.web_app_bot_token_configured:
                    raise TaskNotAvailableError("web app signature secret is not configured")
                if not self.web_app_attestation_configured:
                    raise TaskNotAvailableError("web app attestation is not configured")
            elif task.verifier_mode is not VerifierMode.MANUAL:
                raise TaskNotAvailableError("web app mode is not supported")
            return None
        if category == "premium_boost":
            if chat_id is None:
                raise TaskNotAvailableError("target chat is missing")
            if not user.is_premium:
                raise UserNotEligibleError("premium is required")
            if task.verifier_mode not in {VerifierMode.AUTOMATIC, VerifierMode.MANUAL}:
                raise TaskNotAvailableError("boost mode is not supported")
            return chat_id
        if chat_id is None:
            raise TaskNotAvailableError("target chat is missing")
        return chat_id

    async def preflight(self, user_id: int, task_id: int) -> StartContext:
        """Read-only validation before any membership API call or reservation."""
        user = await self._get_user(user_id)
        current = await self.clock.now(self.session)
        row = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(Task.id == task_id)
            )
        ).one_or_none()
        if row is None:
            raise TaskNotFoundError()
        task, campaign = row
        category = category_for(task.task_type)
        existing = await self.load_active_attempt(user.id, task.id)
        if existing is not None:
            raise AlreadyActiveError(existing.id, existing.expires_at)
        chat_id = await self._validate_common(
            user, task, campaign, category, current, check_capacity=True
        )
        message_id = campaign.target_message_id or task.target_message_id
        if category in {"view_post", "reaction"} and message_id is None:
            message_id = post_message_id(task.target_url or campaign.target_url)
        return StartContext(
            task_id=task.id,
            campaign_id=campaign.id,
            task_type=task.task_type.value,
            category=category,
            chat_id=chat_id,
            title=_target_label(task, campaign),
            target_url=category_target_url(task, campaign, category),
            gross_points=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
            target_message_id=message_id,
            view_delay_seconds=(
                self._view_delay_seconds(task) if category == "view_post" else None
            ),
            verifier_mode=task.verifier_mode.value,
        )

    async def _has_completion(self, user_id: int, task_id: int) -> bool:
        return bool(
            (
                await self.session.execute(
                    select(TaskCompletion.id).where(
                        TaskCompletion.task_id == task_id,
                        TaskCompletion.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
        )

    async def load_active_attempt(self, user_id: int, task_id: int) -> TaskAttempt | None:
        return (
            await self.session.execute(
                select(TaskAttempt)
                .where(
                    TaskAttempt.task_id == task_id,
                    TaskAttempt.user_id == user_id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
                .order_by(TaskAttempt.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def load_attempt_context(self, user_id: int, task_id: int) -> AttemptContext:
        row = (
            await self.session.execute(
                select(TaskAttempt, Task, Campaign)
                .join(Task, Task.id == TaskAttempt.task_id)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(
                    TaskAttempt.task_id == task_id,
                    TaskAttempt.user_id == user_id,
                )
                .order_by(TaskAttempt.id.desc())
                .limit(1)
            )
        ).one_or_none()
        if row is None:
            raise AttemptNotFoundError("attempt does not exist")
        attempt, task, campaign = row
        if attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            raise AttemptNotActiveError(f"attempt is {attempt.status.value}")
        category = category_for(task.task_type)
        chat_id = campaign.target_chat_id or task.target_chat_id
        if chat_id is None and category in CHAT_CATEGORIES:
            raise TaskNotAvailableError("target chat is missing")
        view_delay = None
        if category == "view_post":
            snapshot = (attempt.verifier_payload or {}).get("required_delay_seconds")
            view_delay = int(snapshot) if snapshot is not None else None
        web_app_nonce = None
        if category == "web_app":
            state = (attempt.verifier_payload or {}).get("web_app")
            if isinstance(state, dict) and isinstance(state.get("nonce"), str):
                web_app_nonce = state["nonce"]
        source = (
            await self._auto_source_for_campaign(campaign.id)
            if task.source_post_id is not None
            else None
        )
        identity_safe = self._auto_task_identity_safe(task, source)
        return AttemptContext(
            attempt_id=attempt.id,
            task_id=task.id,
            campaign_id=campaign.id,
            task_type=task.task_type.value,
            category=category,
            chat_id=chat_id,
            title=_target_label(task, campaign),
            target_url=(category_target_url(task, campaign, category) if identity_safe else None),
            expires_at=attempt.expires_at,
            status=attempt.status.value,
            confirm_after=attempt.confirm_after,
            view_delay_seconds=view_delay,
            verifier_mode=task.verifier_mode.value,
            target_bot_username=task.target_bot_username,
            web_app_nonce=web_app_nonce,
        )

    async def _discard_pending_attempt(self, attempt: TaskAttempt, escrow: WalletAccount) -> None:
        """Remove freshly flushed Start rows before a fail-closed commit.

        The anomaly transition is persisted with ``commit_on_raise``; partial
        attempt/escrow rows from this rejected Start must never commit with it.
        """
        await self.session.delete(attempt)
        await self.session.flush()
        await self.session.delete(escrow)
        await self.session.flush()

    async def _create_attempt_escrow(self) -> WalletAccount:
        """Create an unowned attempt escrow before the attempt row exists."""
        # The attempt PK is GENERATED ALWAYS, so the attempt cannot be inserted
        # first. Reserve a sequence value for the account owner and replace it
        # with the real attempt id immediately after the insert.
        temporary_owner = (
            await self.session.execute(text("SELECT nextval('task_attempts_id_seq')"))
        ).scalar_one()
        escrow = WalletAccount(
            owner_type=WalletOwnerType.ATTEMPT,
            owner_id=int(temporary_owner),
            account_type=WalletAccountType.ATTEMPT_ESCROW,
            balance=0,
            status=WalletAccountStatus.ACTIVE,
        )
        self.session.add(escrow)
        await self.session.flush()
        return escrow

    async def _auto_capacity_reached(self, campaign: Campaign) -> bool:
        """Permanent auto-campaign exhaustion: ``C >= M``.

        Temporary reservation pressure (``C < M`` and ``C + A >= M``) is not
        exhaustion; callers use ``_auto_campaign_usage`` to distinguish them.
        """
        completed_total, _active = await self._auto_campaign_usage(campaign)
        return completed_total >= campaign.max_completions

    async def _auto_campaign_usage(self, campaign: Campaign) -> tuple[int, int]:
        """Return campaign-wide ``(C, A)``: completions and live reservations."""
        completed_total = (
            await self.session.execute(
                select(func.coalesce(func.sum(Task.completed_count), 0)).where(
                    Task.campaign_id == campaign.id
                )
            )
        ).scalar_one()
        active_reservations = (
            await self.session.execute(
                select(func.count(TaskAttempt.id))
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(
                    Task.campaign_id == campaign.id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
            )
        ).scalar_one()
        return int(completed_total), int(active_reservations)

    async def _auto_sources_for_campaigns(
        self, campaign_ids: list[int]
    ) -> dict[int, AutoSourceConnection]:
        if not campaign_ids:
            return {}
        rows = (
            await self.session.execute(
                select(AutoCampaign.campaign_id, AutoSourceConnection)
                .join(
                    AutoSourceConnection,
                    AutoSourceConnection.id == AutoCampaign.source_connection_id,
                )
                .where(AutoCampaign.campaign_id.in_(campaign_ids))
            )
        ).all()
        return {int(campaign_id): source for campaign_id, source in rows}

    async def _auto_source_for_campaign(self, campaign_id: int) -> AutoSourceConnection | None:
        return (await self._auto_sources_for_campaigns([campaign_id])).get(campaign_id)

    @staticmethod
    def _auto_source_ready(source: AutoSourceConnection | None) -> bool:
        return bool(
            source is not None
            and source.status is AutoSourceStatus.ACTIVE
            and source.ingestion_enabled
            and source.bot_is_member
            and not source.username_stale
        )

    @staticmethod
    def _auto_task_identity_safe(task: Task, source: AutoSourceConnection | None) -> bool:
        """True when a task URL still matches the verified source identity.

        Manual tasks have no source identity. For auto tasks the URL snapshot's
        username must equal the owner-verified snapshot and the current stored
        username; a rename never silently rewrites or reuses an old task URL.
        """
        if task.source_post_id is None:
            return True
        if source is None:
            return False
        task_username = post_url_username(task.target_url)
        if task_username is None:
            return False
        return source_username_is_safe(source, task_username=task_username)

    async def _lock_auto_start_context(
        self, task_id: int, campaign_id: int
    ) -> tuple[Task, Campaign, AutoCampaign]:
        """Lock an auto task in the global lock order before validation.

        Order: ``AutoSourceConnection -> AutoCampaign -> AutoSourcePost ->
        AutoCampaignWork -> Campaign -> Task``. A start that arrived just before
        a pause, edit, capacity change, or membership loss observes the latest
        committed state after the locks are acquired and fails closed.
        """
        auto_campaign = (
            await self.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one_or_none()
        if auto_campaign is None:
            raise TaskNotAvailableError("auto campaign is missing")
        source: AutoSourceConnection | None = None
        if auto_campaign.source_connection_id is not None:
            source = (
                await self.session.execute(
                    select(AutoSourceConnection)
                    .where(AutoSourceConnection.id == auto_campaign.source_connection_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
        locked_auto = (
            await self.session.execute(
                select(AutoCampaign)
                .where(AutoCampaign.id == auto_campaign.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        source_post_id = (
            await self.session.execute(select(Task.source_post_id).where(Task.id == task_id))
        ).scalar_one_or_none()
        post = (
            await self.session.execute(
                select(AutoSourcePost).where(AutoSourcePost.id == source_post_id).with_for_update()
            )
        ).scalar_one_or_none()
        work = (
            await self.session.execute(
                select(AutoCampaignWork)
                .where(
                    AutoCampaignWork.auto_campaign_id == locked_auto.id,
                    AutoCampaignWork.source_post_id == source_post_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        campaign = (
            await self.session.execute(
                select(Campaign)
                .where(Campaign.id == campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        task = (
            await self.session.execute(
                select(Task)
                .where(Task.id == task_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()

        if campaign.status in AUTO_REVIEW_ELIGIBLE_STATUSES and not is_policy_review_campaign(
            campaign
        ):
            completed_total, active_reservations = await self._auto_campaign_usage(campaign)
            anomaly = await detect_auto_escrow_anomaly(
                self.session,
                campaign,
                completed_total=completed_total,
                active_reservations=active_reservations,
                flush=False,
            )
            if anomaly is not None:
                # A legacy or raced drain/pause with an unexplained escrow
                # discrepancy is an invariant anomaly: fail closed to policy
                # review even though the campaign is no longer ACTIVE.
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=locked_auto,
                    anomaly=anomaly,
                )
                error = CampaignExhaustedError("campaign escrow anomaly requires policy review")
                error.commit_on_raise = True
                raise error
        if not locked_auto.is_active:
            raise TaskNotAvailableError("auto campaign is not active")
        if (
            work is None
            or work.task_id != task.id
            or work.status is not AutoWorkStatus.TASK_CREATED
            or work.queue_epoch != locked_auto.queue_epoch
        ):
            raise TaskNotAvailableError("auto work is no longer current")
        if post is None or post.revision != task.source_revision:
            raise TaskNotAvailableError("source post was edited")
        if task.source_chat_id != post.source_chat_id:
            raise TaskNotAvailableError("source identity mismatch")
        if locked_auto.source_connection_id is not None:
            if not self._auto_source_ready(source):
                raise TaskNotAvailableError("source is unavailable")
            if not self._auto_task_identity_safe(task, source):
                raise TaskNotAvailableError("source username is not verified")
        elif task.source_post_id is not None:
            raise TaskNotAvailableError("source is unavailable")
        if campaign.status is not CampaignStatus.ACTIVE:
            raise TaskNotAvailableError("campaign is not active")
        return task, campaign, locked_auto

    async def create_attempt(
        self,
        user_id: int,
        task_id: int,
        *,
        ttl_minutes: int = 60,
        preflight_member_status: str | None = None,
    ) -> StartResult:
        """Create the attempt and reserve gross budget in one transaction.

        For ``view_post`` the confirmation gate is persisted as
        ``confirm_after``; it is calculated from the authoritative PostgreSQL
        clock after the task and campaign are locked, never from a client
        timestamp.
        """
        user = await self._get_user(user_id)
        row = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(Task.id == task_id)
            )
        ).one_or_none()
        if row is None:
            raise TaskNotFoundError()
        task, campaign = row
        auto_campaign: AutoCampaign | None = None
        if task.source_post_id is not None:
            task, campaign, auto_campaign = await self._lock_auto_start_context(
                task.id, campaign.id
            )
        else:
            locked = (
                await self.session.execute(
                    select(Campaign, Task)
                    .join(Task, Task.campaign_id == Campaign.id)
                    .where(Task.id == task_id)
                    .with_for_update(of=[Campaign, Task])
                    .execution_options(populate_existing=True)
                )
            ).one()
            campaign, task = locked
        category = category_for(task.task_type)
        existing = await self.load_active_attempt(user.id, task.id)
        if existing is not None:
            return StartResult(
                attempt_id=existing.id,
                task_id=task.id,
                expires_at=existing.expires_at,
                already_active=True,
            )
        current = await self.clock.now(self.session)
        chat_id = await self._validate_common(
            user,
            task,
            campaign,
            category,
            current,
            check_capacity=True,
            auto_campaign=auto_campaign,
            route_anomaly=auto_campaign is not None,
        )
        confirm_after = None
        web_app_nonce = None
        payload: dict[str, object] = {
            "verifier": task.task_type.value,
            "target_chat_id": chat_id,
            "preflight_member_status": preflight_member_status,
        }
        if category == "view_post":
            delay = self._view_delay_seconds(task)
            if delay >= ttl_minutes * 60:
                raise TaskNotAvailableError(
                    "view confirmation delay must end before the attempt expires"
                )
            confirm_after = current + timedelta(seconds=delay)
            payload.update(
                {
                    "method": "timed_confirmation",
                    "required_delay_seconds": delay,
                    "target_message_id": (
                        campaign.target_message_id
                        or task.target_message_id
                        or post_message_id(task.target_url or campaign.target_url)
                    ),
                }
            )
        elif category == "reaction":
            requirement = requirement_from_config(task.verifier_config)
            payload.update(
                {
                    "method": (
                        "message_reaction"
                        if task.verifier_mode is VerifierMode.AUTOMATIC
                        else "manual_review"
                    ),
                    "target_message_id": (
                        campaign.target_message_id
                        or task.target_message_id
                        or post_message_id(task.target_url or campaign.target_url)
                    ),
                    "reaction_requirement": requirement.as_payload(),
                }
            )
        elif category == "premium_boost":
            payload["method"] = (
                "get_user_chat_boosts"
                if task.verifier_mode is VerifierMode.AUTOMATIC
                else "manual_review"
            )
        elif category == "bot_action":
            payload["method"] = "manual_review"
        elif category == "web_app":
            if task.verifier_mode is VerifierMode.WEB_APP:
                web_app_nonce = new_web_app_nonce()
                payload["method"] = "web_app_init_data"
                payload["web_app"] = {
                    "nonce": web_app_nonce,
                    "issued_at_epoch": int(current.timestamp()),
                }
            else:
                payload["method"] = "manual_review"

        escrow = await self._create_attempt_escrow()
        attempt = TaskAttempt(
            task_id=task.id,
            user_id=user.id,
            reserved_amount=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
            performer_share_bps=campaign.performer_share_bps,
            fee_policy_snapshot={
                **dict(campaign.fee_policy_snapshot or {}),
                "fee_rate_bps": campaign.fee_rate_bps,
                "performer_share_bps": campaign.performer_share_bps,
                "waiver_policy": "settlement_time",
            },
            escrow_account_id=escrow.id,
            started_at=current,
            confirm_after=confirm_after,
            expires_at=current + timedelta(minutes=ttl_minutes),
            verifier_payload=payload,
        )
        self.session.add(attempt)
        await self.session.flush()
        escrow.owner_id = attempt.id
        await self.session.flush()

        if auto_campaign is not None:
            campaign_escrow = await load_existing_campaign_escrow(self.session, campaign.id)
            if campaign_escrow is None:
                await self._discard_pending_attempt(attempt, escrow)
                anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=False)
                if anomaly is not None:
                    await route_auto_campaign_to_policy_review(
                        self.session,
                        campaign,
                        auto_campaign=auto_campaign,
                        anomaly=anomaly,
                    )
                error = CampaignExhaustedError("campaign escrow anomaly requires policy review")
                error.commit_on_raise = True
                raise error
            locked = await self.ledger.lock_accounts([campaign_escrow.id, escrow.id])
            if locked[campaign_escrow.id].balance < campaign.gross_cost_per_completion:
                await self._discard_pending_attempt(attempt, escrow)
                anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=False)
                if anomaly is not None:
                    await route_auto_campaign_to_policy_review(
                        self.session,
                        campaign,
                        auto_campaign=auto_campaign,
                        anomaly=anomaly,
                    )
                error = CampaignExhaustedError("campaign escrow anomaly requires policy review")
                error.commit_on_raise = True
                raise error
        else:
            campaign_escrow = await self.ledger.get_or_create_account(
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign.id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
            locked = await self.ledger.lock_accounts([campaign_escrow.id, escrow.id])
            if locked[campaign_escrow.id].balance < campaign.gross_cost_per_completion:
                raise CampaignExhaustedError("campaign escrow cannot cover one completion")

        await self.ledger.post(
            operation_type=LedgerOperationType.ATTEMPT_RESERVE,
            idempotency_key=attempt_reserve_key(attempt.id),
            reference_type="task_attempt",
            reference_id=attempt.id,
            description_code="task.attempt.reserve",
            entries=(
                EntrySpec(
                    account_id=campaign_escrow.id,
                    amount=-campaign.gross_cost_per_completion,
                ),
                EntrySpec(
                    account_id=escrow.id,
                    amount=campaign.gross_cost_per_completion,
                ),
            ),
            actor_user_id=user.id,
            metadata={"task_id": task.id, "campaign_id": campaign.id},
            accounts_locked=True,
        )
        return StartResult(
            attempt_id=attempt.id,
            task_id=task.id,
            expires_at=attempt.expires_at,
            already_active=False,
            web_app_nonce=web_app_nonce,
        )

    async def hide_task(self, user_id: int, task_id: int) -> bool:
        task_exists = (
            await self.session.execute(select(Task.id).where(Task.id == task_id))
        ).scalar_one_or_none()
        if task_exists is None:
            raise TaskNotFoundError()
        active = (
            await self.session.execute(
                select(TaskAttempt.id, TaskAttempt.expires_at)
                .where(
                    TaskAttempt.task_id == task_id,
                    TaskAttempt.user_id == user_id,
                    TaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
                )
                .limit(1)
            )
        ).one_or_none()
        if active is not None:
            # Hiding the only route to an active attempt would strand a funded
            # reservation; the user may hide it after the attempt closes.
            raise HideBlockedError(int(active[0]), active[1])
        result = await self.session.execute(
            pg_insert(UserHiddenTask)
            .values(
                user_id=user_id,
                task_id=task_id,
                hidden_at=await self.clock.now(self.session),
            )
            .on_conflict_do_nothing(index_elements=["user_id", "task_id"])
            .returning(UserHiddenTask.task_id)
        )
        return result.scalar_one_or_none() is not None

    async def report_task(
        self,
        user_id: int,
        task_id: int,
        *,
        reason_code: str,
        comment: str | None = None,
        max_comment_length: int = 500,
        duplicate_window_minutes: int = 60,
        now: datetime | None = None,
    ) -> int:
        if reason_code not in REPORT_REASONS:
            raise UserNotEligibleError("unknown report reason")
        task_exists = (
            await self.session.execute(select(Task.id).where(Task.id == task_id))
        ).scalar_one_or_none()
        if task_exists is None:
            raise TaskNotFoundError()
        clean_comment = (comment or "").strip() or None
        if clean_comment is not None and len(clean_comment) > max_comment_length:
            raise UserNotEligibleError("comment is too long")
        current = now or datetime.now(UTC)
        if duplicate_window_minutes > 0:
            since = current - timedelta(minutes=duplicate_window_minutes)
            duplicate = (
                await self.session.execute(
                    select(Report.id).where(
                        Report.reporter_id == user_id,
                        Report.target_type == ReportTargetType.TASK,
                        Report.target_id == task_id,
                        Report.status.in_(
                            [
                                ReportStatus.OPEN,
                                ReportStatus.IN_REVIEW,
                                ReportStatus.ESCALATED,
                            ]
                        ),
                        Report.created_at >= since,
                    )
                )
            ).scalar_one_or_none()
            if duplicate is not None:
                raise DuplicateReportError()
        report = Report(
            reporter_id=user_id,
            target_type=ReportTargetType.TASK,
            target_id=task_id,
            reason_code=reason_code,
            comment=clean_comment,
            status=ReportStatus.OPEN,
        )
        self.session.add(report)
        await self.session.flush()
        return report.id

    async def set_country(self, user_id: int, code: str) -> User:
        normalized = code.strip().upper()
        if normalized not in COUNTRY_CHOICES:
            raise UserNotEligibleError("unsupported country")
        user = await self._get_user(user_id)
        user.country_code = normalized
        user.country_selected_at = datetime.now(UTC)
        await self.session.flush()
        return user

    async def record_verification(
        self,
        attempt_id: int,
        *,
        result: str,
        member_status: str | None,
        detail: str | None = None,
        now: datetime | None = None,
    ) -> None:
        attempt = (
            await self.session.execute(
                select(TaskAttempt)
                .where(TaskAttempt.id == attempt_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if attempt is None or attempt.status not in ACTIVE_ATTEMPT_STATUSES:
            return
        payload = dict(attempt.verifier_payload or {})
        payload["last_check"] = {
            "result": result,
            "member_status": member_status,
            "detail": detail,
            "checked_at": (now or datetime.now(UTC)).isoformat(),
        }
        attempt.verifier_payload = payload
        await self.session.flush()
