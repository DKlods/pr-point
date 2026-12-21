"""Advertiser campaign preview, funding, lifecycle, and statistics services.

The service owns business rules only. Handlers validate input, call these
methods inside a unit of work, and render localized screens. Money always moves
through :class:`WalletLedgerService`; this module never edits a balance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.auto_sources import source_username_is_safe
from pr_point.application.campaign_anomaly import (
    detect_auto_escrow_anomaly,
    is_policy_review_campaign,
    load_existing_campaign_escrow,
    route_auto_campaign_to_policy_review,
)
from pr_point.application.campaign_finance import (
    CANCELLATION_PENDING,
    active_attempt_count,
    maybe_finalize_cancellation,
    refund_unreserved_escrow,
)
from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import (
    ACTIVE_ATTEMPT_STATUSES,
    COUNTRY_CHOICES,
    category_for,
    post_message_id,
    safe_post_url,
    safe_web_app_url,
)
from pr_point.application.economy import load_referral_rates
from pr_point.application.outbox import enqueue_notification
from pr_point.application.target_preflight import (
    PREFLIGHT_CLOCK_SKEW_SECONDS,
    TARGET_PREFLIGHT_TTL_SECONDS,
    TargetPreflightApproval,
    requires_chat_admin,
    requires_target_preflight,
)
from pr_point.domain.enums import (
    AttemptStatus,
    AutoSourceStatus,
    CampaignStatus,
    CampaignTargetType,
    CompletionStatus,
    LedgerOperationType,
    PauseReason,
    SubmissionStatus,
    TaskSourceKind,
    TaskStatus,
    TaskType,
    UserStatus,
    VerifierMode,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec, campaign_fund_key
from pr_point.domain.policies import (
    CAMPAIGN_PAGE_SIZE,
    MAX_CAMPAIGN_BUDGET_POINTS,
    MAX_CAMPAIGN_COUNTRIES,
    MAX_CAMPAIGN_INSTRUCTIONS_LENGTH,
    MAX_CAMPAIGN_TITLE_LENGTH,
    MAX_GROSS_COST_POINTS,
    MIN_GROSS_COST_POINTS,
    PERFORMER_SHARE_BPS,
    PLATFORM_FEE_BPS,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoSourceConnection,
    Campaign,
    CampaignCountry,
    CampaignFundingOperation,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    TaskSubmission,
)
from pr_point.infrastructure.db.models.wallet import WalletAccount
from pr_point.infrastructure.telegram import ADMIN_STATUSES

TARGET_TYPES: dict[TaskType, CampaignTargetType] = {
    TaskType.SUBSCRIBE_CHANNEL: CampaignTargetType.CHANNEL,
    TaskType.SUBSCRIBE_GROUP: CampaignTargetType.GROUP,
    TaskType.VIEW_POST: CampaignTargetType.POST,
    TaskType.REACTION: CampaignTargetType.CHANNEL,
    TaskType.BOT_ACTION: CampaignTargetType.BOT,
    TaskType.WEB_APP: CampaignTargetType.WEB_APP,
    TaskType.PREMIUM_BOOST: CampaignTargetType.CHANNEL,
}
CHAT_TASK_TYPES = frozenset(
    {
        TaskType.SUBSCRIBE_CHANNEL,
        TaskType.SUBSCRIBE_GROUP,
        TaskType.REACTION,
        TaskType.PREMIUM_BOOST,
    }
)
SUPPORTED_TASK_TYPES: tuple[TaskType, ...] = (
    TaskType.SUBSCRIBE_CHANNEL,
    TaskType.SUBSCRIBE_GROUP,
    TaskType.VIEW_POST,
    TaskType.REACTION,
    TaskType.BOT_ACTION,
    TaskType.WEB_APP,
    TaskType.PREMIUM_BOOST,
)
TERMINAL_CAMPAIGN_STATUSES = frozenset(
    {
        CampaignStatus.COMPLETED,
        CampaignStatus.CANCELLED,
        CampaignStatus.REJECTED,
        CampaignStatus.EXPIRED,
    }
)
EXPIRY_PENDING = "expiry_pending"
_ACTIVE_ATTEMPT_STATUSES = ACTIVE_ATTEMPT_STATUSES
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")
_NUMERIC_RE = re.compile(r"^-?[0-9]{4,20}$")
_TELEGRAM_HOSTS = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me"})
_RESERVED_TELEGRAM_PATHS = frozenset(
    {
        "addstickers",
        "addemoji",
        "c",
        "iv",
        "joinchat",
        "proxy",
        "s",
        "share",
        "socks",
        "setlanguage",
    }
)


class CampaignError(Exception):
    """A safe, localized advertiser-facing error."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TargetSpec:
    target_type: CampaignTargetType
    target_chat_id: int | None = None
    target_message_id: int | None = None
    target_url: str | None = None
    target_bot_username: str | None = None
    web_app_url: str | None = None


@dataclass(frozen=True, slots=True)
class CampaignDraft:
    task_type: TaskType
    target_raw: str
    instructions: str
    content_locale: str
    gross_cost_per_completion: int
    budget_total: int
    title: str | None = None
    premium_only: bool = False
    countries: tuple[str, ...] = ()
    retention_days: int | None = None
    verification_mode: VerifierMode | None = None


@dataclass(frozen=True, slots=True)
class CampaignPreview:
    task_type: TaskType
    target_type: CampaignTargetType
    verification_mode: VerifierMode
    target_chat_id: int | None
    target_message_id: int | None
    target_url: str | None
    target_bot_username: str | None
    web_app_url: str | None
    title: str
    instructions: str
    content_locale: str
    gross_cost_per_completion: int
    performer_reward: int
    platform_fee: int
    completions: int
    budget_total: int
    platform_fee_total: int
    reserve_total: int
    premium_only: bool
    countries: tuple[str, ...]
    retention_days: int | None
    limitations: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class CampaignActionResult:
    campaign_id: int
    status: str
    changed: bool
    refunded: int = 0
    pending: bool = False


@dataclass(frozen=True, slots=True)
class CampaignStats:
    """PostgreSQL-derived campaign counters.

    Every count is computed from persisted rows. No Redis or in-memory counter is
    used. ``rejected_attempts`` is a subset of ``failed_attempts``: it counts
    attempts whose failure code starts with ``manual_reject:``.
    """

    escrow_available: int = 0
    reserved: int = 0
    spent: int = 0
    refunded: int = 0
    completed_count: int = 0
    pending_reviews: int = 0
    total_attempts: int = 0
    active_attempts: int = 0
    failed_attempts: int = 0
    rejected_attempts: int = 0
    expired_attempts: int = 0
    cancelled_attempts: int = 0
    remaining_capacity: int = 0
    funded_total: int = 0


@dataclass(frozen=True, slots=True)
class CampaignSummary:
    campaign_id: int
    title: str
    task_type: TaskType
    status: CampaignStatus
    budget_total: int
    gross_cost_per_completion: int
    fee_rate_bps: int
    max_completions: int
    completed_count: int
    escrow_available: int
    reserved: int
    spent: int
    refunded: int
    pending_reviews: int
    created_at: datetime
    expires_at: datetime | None
    cancellation_requested_at: datetime | None
    total_attempts: int = 0
    active_attempts: int = 0
    failed_attempts: int = 0
    rejected_attempts: int = 0
    expired_attempts: int = 0
    cancelled_attempts: int = 0
    remaining_capacity: int = 0
    funded_total: int = 0


@dataclass(frozen=True, slots=True)
class CampaignTaskView:
    task_id: int
    status: TaskStatus
    completed_count: int
    max_completions: int


@dataclass(frozen=True, slots=True)
class CampaignDetail:
    summary: CampaignSummary
    instructions: str
    target_label: str
    target_url: str | None
    countries: tuple[str, ...]
    pause_reason: str | None
    tasks: tuple[CampaignTaskView, ...]
    verification_mode: VerifierMode = VerifierMode.AUTOMATIC
    retention_days: int | None = None
    premium_only: bool = False


@dataclass(frozen=True, slots=True)
class CampaignPage:
    page: int
    page_size: int
    total: int
    items: tuple[CampaignSummary, ...]

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def has_previous(self) -> bool:
        return self.page > 1


def _public_chat_url(value: str) -> str | None:
    """Return a public Telegram channel/group URL, or ``None``.

    The advertiser wizard must never persist an invite link, a credential-bearing
    URL, a non-Telegram host, a short ``/c/`` link, or a URL with extra path
    segments. Those forms either leak a private secret or cannot be matched to a
    numeric chat id during preflight.
    """
    if not value or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or host not in _TELEGRAM_HOSTS:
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
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) != 1:
        return None
    candidate = segments[0]
    if candidate.lower() in _RESERVED_TELEGRAM_PATHS:
        return None
    if _USERNAME_RE.match(candidate) is None:
        return None
    return value


def _chat_username_from_url(value: str) -> str | None:
    safe = _public_chat_url(value)
    if safe is None:
        return None
    segments = [segment for segment in urlsplit(safe).path.split("/") if segment]
    return segments[0] if len(segments) == 1 else None


def _bot_username_from(raw: str) -> str | None:
    """Return a valid public Telegram bot username, never a generic link."""
    value = raw.strip()
    candidate = value[1:] if value.startswith("@") else _chat_username_from_url(value)
    if candidate is None or _USERNAME_RE.match(candidate) is None:
        return None
    if not candidate.lower().endswith("bot"):
        return None
    return candidate


def _split_chat_target(raw: str) -> tuple[int | None, str | None]:
    tokens = raw.replace("|", " ").split()
    chat_id = None
    remainder: list[str] = []
    for token in tokens:
        if chat_id is None and _NUMERIC_RE.match(token):
            chat_id = int(token)
        else:
            remainder.append(token)
    return chat_id, " ".join(remainder).strip() or None


def parse_target(task_type: TaskType, raw: str) -> TargetSpec:
    """Normalize advertiser target input without any live Telegram call."""
    value = (raw or "").strip()
    if not value or len(value) > 2048:
        raise CampaignError("invalid_target")
    target_type = TARGET_TYPES[task_type]
    if task_type is TaskType.VIEW_POST:
        url = safe_post_url(value)
        if url is None:
            raise CampaignError("invalid_target")
        return TargetSpec(
            target_type=target_type,
            target_url=url,
            target_message_id=post_message_id(url),
        )
    if task_type is TaskType.BOT_ACTION:
        username = _bot_username_from(value)
        if username is None:
            raise CampaignError("invalid_target")
        return TargetSpec(
            target_type=target_type,
            target_bot_username=username,
            target_url=f"https://t.me/{username}",
        )
    if task_type is TaskType.WEB_APP:
        url = safe_web_app_url(value)
        if url is None:
            raise CampaignError("invalid_target")
        return TargetSpec(target_type=target_type, target_url=url, web_app_url=url)
    if task_type in CHAT_TASK_TYPES:
        chat_id, remainder = _split_chat_target(value)
        if chat_id is None:
            raise CampaignError("invalid_target")
        if task_type is TaskType.REACTION:
            if remainder is None:
                raise CampaignError("invalid_target")
            url = safe_post_url(remainder)
            if url is None:
                raise CampaignError("invalid_target")
            return TargetSpec(
                target_type=target_type,
                target_chat_id=chat_id,
                target_url=url,
                target_message_id=post_message_id(url),
            )
        url = _public_chat_url(remainder) if remainder else None
        if remainder and url is None:
            raise CampaignError("invalid_target")
        return TargetSpec(target_type=target_type, target_chat_id=chat_id, target_url=url)
    raise CampaignError("invalid_task_type")


def verifier_mode_for(
    task_type: TaskType,
    *,
    reaction_updates_enabled: bool,
    web_app_auto_enabled: bool,
    requested: VerifierMode | None = None,
) -> VerifierMode:
    """Resolve the effective verifier mode without silently downgrading.

    A deployment capability may make automatic verification impossible. In that
    case the advertiser must explicitly choose manual verification (the wizard
    renders a separate choice); an implicit downgrade is rejected instead of
    quietly turning an automatic task into a screenshot-review task.
    """
    if task_type in {TaskType.SUBSCRIBE_CHANNEL, TaskType.SUBSCRIBE_GROUP}:
        return VerifierMode.AUTOMATIC
    if task_type is TaskType.VIEW_POST:
        return VerifierMode.TIMED_CONFIRMATION
    if task_type is TaskType.REACTION:
        if requested is VerifierMode.MANUAL:
            return VerifierMode.MANUAL
        if not reaction_updates_enabled:
            raise CampaignError("verification_unavailable")
        return VerifierMode.AUTOMATIC
    if task_type is TaskType.BOT_ACTION:
        return VerifierMode.MANUAL
    if task_type is TaskType.WEB_APP:
        if requested is VerifierMode.MANUAL:
            return VerifierMode.MANUAL
        if not web_app_auto_enabled:
            raise CampaignError("verification_unavailable")
        return VerifierMode.WEB_APP
    if task_type is TaskType.PREMIUM_BOOST:
        if requested is None or requested is VerifierMode.AUTOMATIC:
            return VerifierMode.AUTOMATIC
        if requested is VerifierMode.MANUAL:
            return VerifierMode.MANUAL
        raise CampaignError("invalid_verification_mode")
    raise CampaignError("invalid_task_type")


class CampaignService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        clock: Clock | None = None,
        reaction_updates_enabled: bool = True,
        web_app_auto_enabled: bool = False,
    ) -> None:
        self.session = session
        self.clock = clock or DatabaseClock()
        self.reaction_updates_enabled = reaction_updates_enabled
        self.web_app_auto_enabled = web_app_auto_enabled
        self.ledger = WalletLedgerService(session)

    # ------------------------------------------------------------------ preview

    def _resolve(self, draft: CampaignDraft) -> CampaignPreview:
        if draft.task_type not in TARGET_TYPES:
            raise CampaignError("invalid_task_type")
        target = parse_target(draft.task_type, draft.target_raw)
        instructions = (draft.instructions or "").strip()
        if not instructions or len(instructions) > MAX_CAMPAIGN_INSTRUCTIONS_LENGTH:
            raise CampaignError("invalid_instructions")
        gross = draft.gross_cost_per_completion
        if not MIN_GROSS_COST_POINTS <= gross <= MAX_GROSS_COST_POINTS:
            raise CampaignError("invalid_gross")
        budget = draft.budget_total
        if budget < gross or budget > MAX_CAMPAIGN_BUDGET_POINTS:
            raise CampaignError("invalid_budget")
        if budget % gross != 0:
            raise CampaignError("budget_not_multiple")
        completions = budget // gross
        if completions < 1:
            raise CampaignError("invalid_budget")
        countries = tuple(dict.fromkeys(code.strip().upper() for code in draft.countries if code))
        if len(countries) > MAX_CAMPAIGN_COUNTRIES:
            raise CampaignError("countries_invalid")
        if any(code not in COUNTRY_CHOICES for code in countries):
            raise CampaignError("countries_invalid")
        if draft.retention_days is not None and not 1 <= draft.retention_days <= 30:
            raise CampaignError("retention_invalid")
        title = (draft.title or "").strip()
        if not title:
            title = instructions.splitlines()[0][:80] or f"Campaign {draft.task_type.value}"
        if len(title) > MAX_CAMPAIGN_TITLE_LENGTH:
            raise CampaignError("invalid_title")
        mode = verifier_mode_for(
            draft.task_type,
            reaction_updates_enabled=self.reaction_updates_enabled,
            web_app_auto_enabled=self.web_app_auto_enabled,
            requested=draft.verification_mode,
        )
        fee = gross * PLATFORM_FEE_BPS // 10_000
        reward = gross - fee
        if reward <= 0:
            raise CampaignError("invalid_gross")
        limitations: list[str] = []
        if mode is VerifierMode.MANUAL:
            limitations.append("manual_review")
        elif mode is VerifierMode.TIMED_CONFIRMATION:
            limitations.append("timed_confirmation")
        if draft.task_type in CHAT_TASK_TYPES and (
            draft.task_type in {TaskType.SUBSCRIBE_CHANNEL, TaskType.SUBSCRIBE_GROUP}
            or mode is VerifierMode.AUTOMATIC
        ):
            limitations.append("bot_admin_required")
        if draft.premium_only:
            limitations.append("premium_only")
        if draft.task_type is TaskType.REACTION and mode is VerifierMode.AUTOMATIC:
            limitations.append("reaction_updates")
        if draft.task_type is TaskType.PREMIUM_BOOST:
            limitations.append(
                "premium_boost_api" if mode is VerifierMode.AUTOMATIC else "premium_boost_manual"
            )
        if draft.task_type is TaskType.WEB_APP and mode is VerifierMode.WEB_APP:
            limitations.append("web_app_attestation")
        if draft.retention_days is not None:
            # Option A: retention is an advertiser-requested condition shown to
            # performers, not a multi-day hold enforced by this phase.
            limitations.append("retention_informational")
        return CampaignPreview(
            task_type=draft.task_type,
            target_type=target.target_type,
            verification_mode=mode,
            target_chat_id=target.target_chat_id,
            target_message_id=target.target_message_id,
            target_url=target.target_url,
            target_bot_username=target.target_bot_username,
            web_app_url=target.web_app_url,
            title=title,
            instructions=instructions,
            content_locale=draft.content_locale,
            gross_cost_per_completion=gross,
            performer_reward=reward,
            platform_fee=fee,
            completions=completions,
            budget_total=budget,
            platform_fee_total=fee * completions,
            reserve_total=budget,
            premium_only=draft.premium_only,
            countries=countries,
            retention_days=draft.retention_days,
            limitations=tuple(limitations),
        )

    def preview(self, draft: CampaignDraft) -> CampaignPreview:
        if draft.content_locale not in {"ru", "en"}:
            raise CampaignError("invalid_locale")
        return self._resolve(draft)

    # -------------------------------------------------------------- create/fund

    async def _advisory_lock(self, key: str) -> None:
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
        )

    async def create_draft(
        self, owner_id: int, draft: CampaignDraft, *, creation_key: str
    ) -> Campaign:
        """Persist an unpublished draft. No ledger transaction is posted."""
        key = (creation_key or "").strip()
        if not key or len(key) > 64:
            raise CampaignError("invalid_creation_key")
        await self._advisory_lock(f"campaign_create:{key}")
        existing = (
            await self.session.execute(select(Campaign).where(Campaign.creation_key == key))
        ).scalar_one_or_none()
        if existing is not None:
            if existing.owner_id != owner_id:
                raise CampaignError("campaign_conflict")
            return existing
        owner = await self.session.get(User, owner_id)
        if owner is None or owner.status is not UserStatus.ACTIVE:
            raise CampaignError("owner_not_active")
        preview = self.preview(draft)
        referral_rates = await load_referral_rates(self.session)
        campaign = Campaign(
            owner_id=owner_id,
            title=preview.title,
            task_type=preview.task_type,
            target_type=preview.target_type,
            target_chat_id=preview.target_chat_id,
            target_message_id=preview.target_message_id,
            target_url=preview.target_url,
            verification_mode=preview.verification_mode,
            budget_total=preview.budget_total,
            gross_cost_per_completion=preview.gross_cost_per_completion,
            max_completions=preview.completions,
            fee_rate_bps=PLATFORM_FEE_BPS,
            performer_share_bps=PERFORMER_SHARE_BPS,
            fee_policy_snapshot={
                "fee_rate_bps": PLATFORM_FEE_BPS,
                "performer_share_bps": PERFORMER_SHARE_BPS,
                "referral_standard_bps": referral_rates.standard_bps,
                "referral_premium_bps": referral_rates.premium_bps,
                "referral_funding": "marketing_budget_then_accrual",
                "source": "phase7_defaults",
            },
            content_locale=preview.content_locale,
            instructions=preview.instructions,
            premium_only=preview.premium_only,
            retention_days=preview.retention_days,
            status=CampaignStatus.DRAFT,
            creation_key=key,
        )
        self.session.add(campaign)
        await self.session.flush()
        task = Task(
            campaign_id=campaign.id,
            source_kind=TaskSourceKind.MANUAL,
            task_type=preview.task_type,
            target_chat_id=preview.target_chat_id,
            target_message_id=preview.target_message_id,
            target_bot_username=preview.target_bot_username,
            web_app_url=preview.web_app_url,
            verifier_mode=preview.verification_mode,
            instructions=preview.instructions,
            content_locale=preview.content_locale,
            verifier_config={},
            retention_days=preview.retention_days,
            max_completions=preview.completions,
            completed_count=0,
            status=TaskStatus.DRAFT,
        )
        self.session.add(task)
        for code in preview.countries:
            self.session.add(CampaignCountry(campaign_id=campaign.id, country_code=code))
        await self.session.flush()
        # The draft is intentionally never announced.
        return campaign

    def _validate_preflight(
        self,
        campaign: Campaign,
        preflight: TargetPreflightApproval | None,
        *,
        now: datetime,
    ) -> None:
        """Revalidate a live Telegram approval inside the funding transaction.

        The Telegram calls already happened outside this transaction. This check
        binds the approval to the persisted campaign target, verifier mode, task
        type, required bot status, and a short time window, so a stale or
        unrelated approval can never fund a different campaign. The approval is
        an ordinary in-process dataclass, not a signed token; this revalidation
        is the trust boundary.
        """
        if not requires_target_preflight(campaign.task_type):
            return
        if preflight is None:
            raise CampaignError("preflight_required")
        if preflight.task_type is not campaign.task_type:
            raise CampaignError("preflight_mismatch")
        if campaign.target_chat_id is None or preflight.chat_id != campaign.target_chat_id:
            raise CampaignError("preflight_mismatch")
        if preflight.verification_mode is not campaign.verification_mode:
            raise CampaignError("preflight_mismatch")
        if (preflight.target_url or None) != (campaign.target_url or None):
            raise CampaignError("preflight_mismatch")
        expected_types = (
            {"group", "supergroup"}
            if campaign.task_type is TaskType.SUBSCRIBE_GROUP
            else {"channel"}
        )
        if preflight.chat_type not in expected_types:
            raise CampaignError("preflight_mismatch")
        if requires_chat_admin(campaign.task_type, campaign.verification_mode) and (
            preflight.bot_status not in ADMIN_STATUSES
        ):
            # A manual Premium Boost or reaction needs an accessible target, not
            # administrator rights. Automatic modes do, and a fabricated or stale
            # approval must not bypass that.
            raise CampaignError("preflight_mismatch")
        if preflight.checked_at.tzinfo is None:
            raise CampaignError("preflight_invalid")
        if preflight.checked_at > now + timedelta(seconds=PREFLIGHT_CLOCK_SKEW_SECONDS):
            raise CampaignError("preflight_invalid")
        if now - preflight.checked_at > timedelta(seconds=TARGET_PREFLIGHT_TTL_SECONDS):
            raise CampaignError("preflight_expired")

    async def confirm_draft(
        self,
        owner_id: int,
        campaign_id: int,
        *,
        preflight: TargetPreflightApproval | None = None,
    ) -> Campaign:
        """Fund a draft atomically and publish its task."""
        campaign = await self._lock_campaign_scope(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.ACTIVE:
            return campaign
        if campaign.status is not CampaignStatus.DRAFT:
            raise CampaignError("campaign_not_fundable")
        if campaign.funding_seq != 0:
            raise CampaignError("campaign_not_fundable")
        now = await self.clock.now(self.session)
        self._validate_preflight(campaign, preflight, now=now)
        owner = await self.session.get(User, owner_id)
        if owner is None or owner.status is not UserStatus.ACTIVE:
            raise CampaignError("owner_not_active")
        owner_account = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.USER,
            owner_id=owner_id,
            account_type=WalletAccountType.USER_AVAILABLE,
        )
        escrow = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign.id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        locked = await self.ledger.lock_accounts([owner_account.id, escrow.id])
        if locked[owner_account.id].balance < campaign.budget_total:
            raise CampaignError("insufficient_balance")

        operation = CampaignFundingOperation(
            campaign_id=campaign.id,
            seq=1,
            amount=campaign.budget_total,
            status="pending",
            created_by=owner_id,
        )
        self.session.add(operation)
        await self.session.flush()
        posting = await self.ledger.post(
            operation_type=LedgerOperationType.CAMPAIGN_FUND,
            idempotency_key=campaign_fund_key(campaign.id, operation.id),
            reference_type="campaign",
            reference_id=campaign.id,
            description_code="campaign.fund",
            entries=(
                EntrySpec(account_id=owner_account.id, amount=-campaign.budget_total),
                EntrySpec(account_id=escrow.id, amount=campaign.budget_total),
            ),
            actor_user_id=owner_id,
            metadata={"campaign_id": campaign.id, "funding_seq": 1},
            accounts_locked=True,
        )
        operation.status = "confirmed"
        operation.confirmed_at = now
        operation.ledger_transaction_id = posting.transaction_id
        campaign.funding_seq = 1
        campaign.status = CampaignStatus.ACTIVE
        campaign.activated_at = now
        tasks = await self._tasks(campaign.id)
        for task in tasks:
            if task.status is TaskStatus.DRAFT:
                task.status = TaskStatus.ACTIVE
                task.activated_at = now
        await enqueue_notification(
            self.session,
            event_type="campaign.activated",
            template_key="notify.campaign.activated",
            idempotency_key=f"campaign_activated:{campaign.id}",
            locale=owner.locale,
            recipient_user_id=owner.id,
            telegram_chat_id=owner.telegram_id,
            params={"campaign_id": campaign.id, "budget": campaign.budget_total},
        )
        await self.session.flush()
        return campaign

    async def create_and_fund(
        self,
        owner_id: int,
        draft: CampaignDraft,
        *,
        creation_key: str,
        preflight: TargetPreflightApproval | None = None,
    ) -> Campaign:
        campaign = await self.create_draft(owner_id, draft, creation_key=creation_key)
        return await self.confirm_draft(owner_id, campaign.id, preflight=preflight)

    # --------------------------------------------------------------- lifecycle

    async def _lock_tasks(self, campaign_id: int) -> list[Task]:
        return list(
            (
                await self.session.execute(
                    select(Task)
                    .where(Task.campaign_id == campaign_id)
                    .order_by(Task.id)
                    .with_for_update()
                )
            ).scalars()
        )

    async def _lock_campaign_scope(self, campaign_id: int) -> Campaign:
        """Lock campaign-adjacent auto rows before the campaign itself.

        Manual campaigns skip the auto tiers. Auto campaigns lock the source
        connection first, then the AutoCampaign row, then the Campaign row, as
        required by the global lock order. Discovery itself is non-locking.
        """
        auto_campaign = (
            await self.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one_or_none()
        if auto_campaign is not None and auto_campaign.source_connection_id is not None:
            await self.session.execute(
                select(AutoSourceConnection.id)
                .where(AutoSourceConnection.id == auto_campaign.source_connection_id)
                .with_for_update()
            )
        if auto_campaign is not None:
            await self.session.execute(
                select(AutoCampaign.id).where(AutoCampaign.id == auto_campaign.id).with_for_update()
            )
        return await self._lock_campaign(campaign_id)

    async def _lock_campaign(self, campaign_id: int) -> Campaign:
        campaign = (
            await self.session.execute(
                select(Campaign)
                .where(Campaign.id == campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if campaign is None:
            raise CampaignError("campaign_not_found")
        return campaign

    async def _tasks(self, campaign_id: int) -> list[Task]:
        return list(
            (
                await self.session.execute(
                    select(Task).where(Task.campaign_id == campaign_id).order_by(Task.id)
                )
            ).scalars()
        )

    async def _lock_active_attempts(self, campaign_id: int) -> None:
        # Global lock order: Campaign -> Task -> TaskAttempt (tasks are locked
        # before this call by ``_lock_tasks``).
        await self.session.execute(
            select(TaskAttempt.id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                Task.campaign_id == campaign_id,
                TaskAttempt.status.in_(_ACTIVE_ATTEMPT_STATUSES),
            )
            .order_by(TaskAttempt.id)
            .with_for_update(of=TaskAttempt)
        )

    async def pause(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        campaign = await self._lock_campaign_scope(campaign_id)
        tasks = await self._lock_tasks(campaign.id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.PAUSED:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if campaign.status is not CampaignStatus.ACTIVE:
            raise CampaignError("campaign_not_pausable")
        now = await self.clock.now(self.session)
        campaign.status = CampaignStatus.PAUSED
        campaign.pause_reason = PauseReason.OWNER_PAUSED
        campaign.pause_detail = None
        for task in tasks:
            if task.status is TaskStatus.ACTIVE:
                task.status = TaskStatus.PAUSED
                task.pause_reason = PauseReason.OWNER_PAUSED
        await self._disable_auto_campaign(campaign.id)
        owner = await self.session.get(User, owner_id)
        if owner is not None:
            await enqueue_notification(
                self.session,
                event_type="campaign.paused",
                template_key="notify.campaign.paused",
                idempotency_key=f"campaign_paused:{campaign.id}:{int(now.timestamp())}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"campaign_id": campaign.id},
            )
        await self.session.flush()
        return CampaignActionResult(campaign.id, campaign.status.value, changed=True)

    async def resume(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        campaign = await self._lock_campaign_scope(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.ACTIVE:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if campaign.status is not CampaignStatus.PAUSED:
            raise CampaignError("campaign_not_resumable")
        # Only an owner pause can be lifted by the owner. Admin, policy, report,
        # bot-permission, and cancellation pauses need the relevant subsystem.
        # A source-loss pause is the one exception: once the owner has
        # reconnected the same source explicitly, they may resume the paused
        # auto campaign. Nothing here resumes automatically.
        if campaign.pause_reason is not PauseReason.OWNER_PAUSED and not (
            campaign.pause_reason is PauseReason.TARGET_UNAVAILABLE
            and await self._auto_source_reconnected(campaign.id)
        ):
            raise CampaignError("campaign_not_resumable")
        now = await self.clock.now(self.session)
        if campaign.expires_at is not None and campaign.expires_at <= now:
            raise CampaignError("campaign_expired")
        tasks = await self._lock_tasks(campaign.id)
        if not tasks:
            # An auto campaign may have no task yet. It is still resumable when
            # the source is active and a valid target URL can be produced for
            # future posts, but no wallet lock is needed to prove that.
            auto_campaign = await self._auto_campaign(campaign.id)
            if auto_campaign is None:
                raise CampaignError("campaign_not_resumable")
            anomaly = await detect_auto_escrow_anomaly(self.session, campaign)
            if anomaly is not None:
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
                error = CampaignError("insufficient_budget")
                error.commit_on_raise = True
                raise error
            source = await self.session.get(
                AutoSourceConnection, auto_campaign.source_connection_id
            )
            if (
                source is None
                or not source.ingestion_enabled
                or source.status is not AutoSourceStatus.ACTIVE
                or not source_username_is_safe(source)
            ):
                raise CampaignError("campaign_not_resumable")
            escrow = await load_existing_campaign_escrow(self.session, campaign.id)
            if escrow is None:
                anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=False)
                if anomaly is not None:
                    await route_auto_campaign_to_policy_review(
                        self.session,
                        campaign,
                        auto_campaign=auto_campaign,
                        anomaly=anomaly,
                    )
                error = CampaignError("insufficient_budget")
                error.commit_on_raise = True
                raise error
            locked = await self.ledger.lock_accounts([escrow.id])
            if (
                locked[escrow.id].balance < campaign.gross_cost_per_completion
                and not await self._auto_reservation_pressure(campaign)
            ):
                raise CampaignError("insufficient_budget")
            await self._enable_auto_campaign(campaign.id)
            campaign.status = CampaignStatus.ACTIVE
            campaign.pause_reason = None
            campaign.pause_detail = None
            campaign.activated_at = campaign.activated_at or now
            await self.session.flush()
            return CampaignActionResult(campaign.id, campaign.status.value, changed=True)
        auto_campaign = await self._auto_campaign(campaign.id)
        if auto_campaign is not None:
            anomaly = await detect_auto_escrow_anomaly(self.session, campaign)
            if anomaly is not None:
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
                error = CampaignError("insufficient_budget")
                error.commit_on_raise = True
                raise error
        if auto_campaign is not None and not await self._auto_source_reconnected(campaign.id):
            # An explicitly owner-paused auto campaign must still fail closed
            # when its source became stale or lost membership while paused.
            raise CampaignError("campaign_not_resumable")
        if auto_campaign is not None:
            escrow = await load_existing_campaign_escrow(self.session, campaign.id)
            if escrow is None:
                anomaly = await detect_auto_escrow_anomaly(self.session, campaign, flush=False)
                if anomaly is not None:
                    await route_auto_campaign_to_policy_review(
                        self.session,
                        campaign,
                        auto_campaign=auto_campaign,
                        anomaly=anomaly,
                    )
                error = CampaignError("insufficient_budget")
                error.commit_on_raise = True
                raise error
        else:
            escrow = await self.ledger.get_or_create_account(
                owner_type=WalletOwnerType.CAMPAIGN,
                owner_id=campaign.id,
                account_type=WalletAccountType.CAMPAIGN_ESCROW,
            )
        locked = await self.ledger.lock_accounts([escrow.id])
        if locked[escrow.id].balance < campaign.gross_cost_per_completion and (
            auto_campaign is None
            or not await self._auto_reservation_pressure(campaign, auto_campaign)
        ):
            raise CampaignError("insufficient_budget")
        for task in tasks:
            if task.status is TaskStatus.CANCELLED:
                raise CampaignError("campaign_not_resumable")
            if not self._target_ready(task, campaign):
                raise CampaignError("invalid_target")
        campaign.status = CampaignStatus.ACTIVE
        campaign.pause_reason = None
        campaign.pause_detail = None
        campaign.activated_at = campaign.activated_at or now
        for task in tasks:
            if task.status is TaskStatus.PAUSED and task.pause_reason is PauseReason.OWNER_PAUSED:
                task.status = TaskStatus.ACTIVE
                task.pause_reason = None
        await self._enable_auto_campaign(campaign.id)
        owner = await self.session.get(User, owner_id)
        if owner is not None:
            await enqueue_notification(
                self.session,
                event_type="campaign.resumed",
                template_key="notify.campaign.resumed",
                idempotency_key=f"campaign_resumed:{campaign.id}:{int(now.timestamp())}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"campaign_id": campaign.id},
            )
        await self.session.flush()
        return CampaignActionResult(campaign.id, campaign.status.value, changed=True)

    async def _auto_campaign(self, campaign_id: int) -> AutoCampaign | None:
        return (
            await self.session.execute(
                select(AutoCampaign)
                .where(AutoCampaign.campaign_id == campaign_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def _disable_auto_campaign(self, campaign_id: int) -> None:
        auto_campaign = await self._auto_campaign(campaign_id)
        if auto_campaign is None:
            return
        if auto_campaign.is_active:
            auto_campaign.is_active = False
            auto_campaign.queue_epoch += 1

    async def _auto_source_reconnected(self, campaign_id: int) -> bool:
        auto_campaign = await self._auto_campaign(campaign_id)
        if auto_campaign is None or auto_campaign.source_connection_id is None:
            return False
        source = await self.session.get(AutoSourceConnection, auto_campaign.source_connection_id)
        return bool(
            source is not None
            and source.status is AutoSourceStatus.ACTIVE
            and source.ingestion_enabled
            and source.bot_is_member
            and source_username_is_safe(source)
        )

    async def _auto_reservation_pressure(
        self, campaign: Campaign, auto_campaign: AutoCampaign | None = None
    ) -> bool:
        """True when C < M and every remaining slot is already reserved."""
        if auto_campaign is None:
            auto_campaign = await self._auto_campaign(campaign.id)
        if auto_campaign is None:
            return False
        completed = (
            await self.session.execute(
                select(func.coalesce(func.sum(Task.completed_count), 0)).where(
                    Task.campaign_id == campaign.id
                )
            )
        ).scalar_one()
        active = await active_attempt_count(self.session, campaign.id)
        return int(completed) < campaign.max_completions and (
            int(completed) + int(active) >= campaign.max_completions
        )

    async def _enable_auto_campaign(self, campaign_id: int) -> None:
        auto_campaign = await self._auto_campaign(campaign_id)
        if auto_campaign is None:
            return
        if not auto_campaign.is_active:
            competing = (
                await self.session.execute(
                    select(AutoCampaign.id).where(
                        AutoCampaign.source_connection_id == auto_campaign.source_connection_id,
                        AutoCampaign.is_active.is_(True),
                        AutoCampaign.id != auto_campaign.id,
                    )
                )
            ).scalar_one_or_none()
            if competing is not None:
                raise CampaignError("auto_source_busy")
            auto_campaign.is_active = True
            auto_campaign.queue_epoch += 1

    def _target_ready(self, task: Task, campaign: Campaign) -> bool:
        category = category_for(task.task_type)
        if (
            category in {"channel", "group", "reaction", "premium_boost"}
            and (task.target_chat_id or campaign.target_chat_id) is None
        ):
            return False
        if category == "reaction":
            return safe_post_url(task.target_url or campaign.target_url) is not None
        if category == "view_post":
            return safe_post_url(task.target_url or campaign.target_url) is not None
        if category == "bot_action":
            return task.target_bot_username is not None
        if category == "web_app":
            return safe_web_app_url(task.web_app_url or campaign.target_url) is not None
        return True

    async def cancel(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        campaign = await self._lock_campaign_scope(campaign_id)
        tasks = await self._lock_tasks(campaign.id)
        await self._lock_active_attempts(campaign.id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.CANCELLED:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if campaign.status in {
            CampaignStatus.COMPLETED,
            CampaignStatus.REJECTED,
            CampaignStatus.EXPIRED,
        }:
            raise CampaignError("campaign_not_cancellable")
        if is_policy_review_campaign(campaign):
            # Only the privileged policy-review/resolution path may clear a
            # policy-review pause; owner cancellation cannot bypass it.
            raise CampaignError("campaign_not_cancellable")
        now = await self.clock.now(self.session)
        if campaign.status is CampaignStatus.DRAFT:
            campaign.status = CampaignStatus.CANCELLED
            campaign.closed_at = now
            for task in tasks:
                if task.status is TaskStatus.DRAFT:
                    task.status = TaskStatus.CANCELLED
                    task.closed_at = now
            await self._disable_auto_campaign(campaign.id)
            await self.session.flush()
            return CampaignActionResult(campaign.id, campaign.status.value, changed=True)

        auto_campaign = await self._auto_campaign(campaign.id)
        if auto_campaign is not None:
            anomaly = await detect_auto_escrow_anomaly(self.session, campaign)
            if anomaly is not None:
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
                await self.session.flush()
                return CampaignActionResult(
                    campaign.id,
                    campaign.status.value,
                    changed=True,
                    refunded=0,
                    pending=False,
                )

        campaign.cancellation_requested_at = campaign.cancellation_requested_at or now
        campaign.pause_reason = None
        for task in tasks:
            if task.status not in {
                TaskStatus.COMPLETED,
                TaskStatus.CANCELLED,
                TaskStatus.REJECTED,
            }:
                task.status = TaskStatus.CANCELLED
                task.pause_reason = None
                task.pause_detail = None
                task.closed_at = now
        await self._disable_auto_campaign(campaign.id)
        refunded = await refund_unreserved_escrow(
            self.session,
            campaign,
            actor_user_id=owner_id,
            reason_code="cancellation",
        )
        active = await active_attempt_count(self.session, campaign.id)
        if active > 0:
            campaign.status = CampaignStatus.DRAINING
            campaign.draining_started_at = now
            campaign.pause_detail = CANCELLATION_PENDING
            await self.session.flush()
            return CampaignActionResult(
                campaign.id,
                campaign.status.value,
                changed=True,
                refunded=refunded,
                pending=True,
            )
        campaign.status = CampaignStatus.CANCELLED
        campaign.closed_at = now
        campaign.draining_started_at = None
        campaign.pause_detail = None
        owner = await self.session.get(User, owner_id)
        if owner is not None:
            await enqueue_notification(
                self.session,
                event_type="campaign.cancelled",
                template_key="notify.campaign.cancelled",
                idempotency_key=f"campaign_cancelled:{campaign.id}",
                locale=owner.locale,
                recipient_user_id=owner.id,
                telegram_chat_id=owner.telegram_id,
                params={"campaign_id": campaign.id, "amount": refunded},
            )
        await self.session.flush()
        return CampaignActionResult(
            campaign.id,
            campaign.status.value,
            changed=True,
            refunded=refunded,
            pending=False,
        )

    async def finalize_cancellation(self, owner_id: int, campaign_id: int) -> int:
        campaign = await self._lock_campaign_scope(campaign_id)
        await self._lock_tasks(campaign.id)
        await self._lock_active_attempts(campaign.id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        now = await self.clock.now(self.session)
        return await maybe_finalize_cancellation(self.session, campaign, now=now)

    async def expire(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        """Drain a campaign whose expiry has passed.

        The unreserved escrow is refunded immediately; live reservations keep
        the normal settlement/release rules and the campaign finalizes once the
        last reservation resolves.
        """
        campaign = await self._lock_campaign_scope(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.EXPIRED:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if is_policy_review_campaign(campaign):
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if campaign.status is not CampaignStatus.ACTIVE:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        tasks = await self._lock_tasks(campaign.id)
        await self._lock_active_attempts(campaign.id)
        auto_campaign = await self._auto_campaign(campaign.id)
        if auto_campaign is not None:
            anomaly = await detect_auto_escrow_anomaly(self.session, campaign)
            if anomaly is not None:
                await route_auto_campaign_to_policy_review(
                    self.session,
                    campaign,
                    auto_campaign=auto_campaign,
                    anomaly=anomaly,
                )
                await self.session.flush()
                return CampaignActionResult(
                    campaign.id,
                    campaign.status.value,
                    changed=True,
                    refunded=0,
                    pending=False,
                )
        now = await self.clock.now(self.session)
        campaign.cancellation_requested_at = campaign.cancellation_requested_at or now
        campaign.pause_reason = None
        campaign.pause_detail = EXPIRY_PENDING
        for task in tasks:
            if task.status not in {
                TaskStatus.COMPLETED,
                TaskStatus.CANCELLED,
                TaskStatus.REJECTED,
            }:
                task.status = TaskStatus.CANCELLED
                task.pause_reason = None
                task.pause_detail = None
                task.closed_at = now
        await self._disable_auto_campaign(campaign.id)
        refunded = await refund_unreserved_escrow(
            self.session,
            campaign,
            actor_user_id=owner_id,
            reason_code="expired",
        )
        active = await active_attempt_count(self.session, campaign.id)
        if active > 0:
            campaign.status = CampaignStatus.DRAINING
            campaign.draining_started_at = now
        else:
            campaign.status = CampaignStatus.EXPIRED
            campaign.closed_at = now
            campaign.draining_started_at = None
            campaign.pause_detail = None
        await self.session.flush()
        return CampaignActionResult(
            campaign.id,
            campaign.status.value,
            changed=True,
            refunded=refunded,
            pending=active > 0,
        )

    # ------------------------------------------------------------- statistics

    async def _stats(self, campaign_ids: list[int]) -> dict[int, CampaignStats]:
        if not campaign_ids:
            return {}
        escrow_rows = (
            await self.session.execute(
                select(WalletAccount.owner_id, WalletAccount.balance).where(
                    WalletAccount.owner_type == WalletOwnerType.CAMPAIGN,
                    WalletAccount.owner_id.in_(campaign_ids),
                    WalletAccount.account_type == WalletAccountType.CAMPAIGN_ESCROW,
                    WalletAccount.currency == "PTS",
                )
            )
        ).all()
        escrow = {int(owner_id): int(balance) for owner_id, balance in escrow_rows}

        reserved_rows = (
            await self.session.execute(
                select(Task.campaign_id, func.coalesce(func.sum(TaskAttempt.reserved_amount), 0))
                .join(TaskAttempt, TaskAttempt.task_id == Task.id)
                .where(
                    Task.campaign_id.in_(campaign_ids),
                    TaskAttempt.status.in_(_ACTIVE_ATTEMPT_STATUSES),
                )
                .group_by(Task.campaign_id)
            )
        ).all()
        reserved = {int(cid): int(total) for cid, total in reserved_rows}

        completion_rows = (
            await self.session.execute(
                select(
                    Task.campaign_id,
                    func.count(TaskCompletion.id),
                    func.coalesce(func.sum(TaskCompletion.gross_cost), 0),
                )
                .join(TaskCompletion, TaskCompletion.task_id == Task.id)
                .where(
                    Task.campaign_id.in_(campaign_ids),
                    TaskCompletion.status == CompletionStatus.SETTLED,
                )
                .group_by(Task.campaign_id)
            )
        ).all()
        completed = {int(cid): int(count) for cid, count, _ in completion_rows}
        spent = {int(cid): int(total) for cid, _, total in completion_rows}

        refunded_rows = (
            await self.session.execute(
                select(
                    CampaignRefundOperation.campaign_id,
                    func.coalesce(func.sum(CampaignRefundOperation.amount), 0),
                )
                .where(CampaignRefundOperation.campaign_id.in_(campaign_ids))
                .group_by(CampaignRefundOperation.campaign_id)
            )
        ).all()
        refunded = {int(cid): int(total) for cid, total in refunded_rows}

        funding_rows = (
            await self.session.execute(
                select(
                    CampaignFundingOperation.campaign_id,
                    func.coalesce(func.sum(CampaignFundingOperation.amount), 0),
                )
                .where(
                    CampaignFundingOperation.campaign_id.in_(campaign_ids),
                    CampaignFundingOperation.status == "confirmed",
                )
                .group_by(CampaignFundingOperation.campaign_id)
            )
        ).all()
        funded = {int(cid): int(total) for cid, total in funding_rows}

        attempt_rows = (
            await self.session.execute(
                select(
                    Task.campaign_id,
                    func.count(TaskAttempt.id),
                    func.count(TaskAttempt.id).filter(
                        TaskAttempt.status.in_(_ACTIVE_ATTEMPT_STATUSES)
                    ),
                    func.count(TaskAttempt.id).filter(TaskAttempt.status == AttemptStatus.FAILED),
                    func.count(TaskAttempt.id).filter(
                        and_(
                            TaskAttempt.status == AttemptStatus.FAILED,
                            TaskAttempt.failure_code.like("manual_reject:%"),
                        )
                    ),
                    func.count(TaskAttempt.id).filter(TaskAttempt.status == AttemptStatus.EXPIRED),
                    func.count(TaskAttempt.id).filter(
                        TaskAttempt.status == AttemptStatus.CANCELLED
                    ),
                )
                .join(TaskAttempt, TaskAttempt.task_id == Task.id)
                .where(Task.campaign_id.in_(campaign_ids))
                .group_by(Task.campaign_id)
            )
        ).all()
        attempts = {
            int(cid): (
                int(total),
                int(active),
                int(failed),
                int(rejected),
                int(expired),
                int(cancelled),
            )
            for cid, total, active, failed, rejected, expired, cancelled in attempt_rows
        }

        pending_rows = (
            await self.session.execute(
                select(Task.campaign_id, func.count(func.distinct(TaskAttempt.id)))
                .select_from(TaskSubmission)
                .join(TaskAttempt, TaskAttempt.id == TaskSubmission.attempt_id)
                .join(Task, Task.id == TaskAttempt.task_id)
                .where(
                    Task.campaign_id.in_(campaign_ids),
                    TaskSubmission.review_status == SubmissionStatus.PENDING_REVIEW,
                )
                .group_by(Task.campaign_id)
            )
        ).all()
        pending = {int(cid): int(total) for cid, total in pending_rows}

        result: dict[int, CampaignStats] = {}
        for cid in campaign_ids:
            total, active, failed, rejected, expired, cancelled = attempts.get(
                cid, (0, 0, 0, 0, 0, 0)
            )
            result[cid] = CampaignStats(
                escrow_available=escrow.get(cid, 0),
                reserved=reserved.get(cid, 0),
                spent=spent.get(cid, 0),
                refunded=refunded.get(cid, 0),
                completed_count=completed.get(cid, 0),
                pending_reviews=pending.get(cid, 0),
                total_attempts=total,
                active_attempts=active,
                failed_attempts=failed,
                rejected_attempts=rejected,
                expired_attempts=expired,
                cancelled_attempts=cancelled,
                funded_total=funded.get(cid, 0),
            )
        return result

    def _summary(self, campaign: Campaign, stats: CampaignStats) -> CampaignSummary:
        remaining = max(
            0,
            campaign.max_completions - stats.completed_count - stats.active_attempts,
        )
        return CampaignSummary(
            campaign_id=campaign.id,
            title=campaign.title or f"#{campaign.id}",
            task_type=campaign.task_type,
            status=campaign.status,
            budget_total=campaign.budget_total,
            gross_cost_per_completion=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
            max_completions=campaign.max_completions,
            completed_count=stats.completed_count,
            escrow_available=stats.escrow_available,
            reserved=stats.reserved,
            spent=stats.spent,
            refunded=stats.refunded,
            pending_reviews=stats.pending_reviews,
            created_at=campaign.created_at,
            expires_at=campaign.expires_at,
            cancellation_requested_at=campaign.cancellation_requested_at,
            total_attempts=stats.total_attempts,
            active_attempts=stats.active_attempts,
            failed_attempts=stats.failed_attempts,
            rejected_attempts=stats.rejected_attempts,
            expired_attempts=stats.expired_attempts,
            cancelled_attempts=stats.cancelled_attempts,
            remaining_capacity=remaining,
            funded_total=stats.funded_total,
        )

    async def list_campaigns(
        self,
        owner_id: int,
        *,
        page: int = 1,
        page_size: int = CAMPAIGN_PAGE_SIZE,
    ) -> CampaignPage:
        page_size = min(max(1, page_size), 20)
        base = select(Campaign).where(Campaign.owner_id == owner_id)
        total = (
            await self.session.execute(
                select(func.count()).select_from(base.with_only_columns(Campaign.id).subquery())
            )
        ).scalar_one()
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, page), pages)
        campaigns = list(
            (
                await self.session.execute(
                    base.order_by(Campaign.created_at.desc(), Campaign.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars()
        )
        stats = await self._stats([campaign.id for campaign in campaigns])
        return CampaignPage(
            page=page,
            page_size=page_size,
            total=total,
            items=tuple(self._summary(campaign, stats[campaign.id]) for campaign in campaigns),
        )

    async def get_campaign(self, owner_id: int, campaign_id: int) -> CampaignDetail:
        campaign = (
            await self.session.execute(
                select(Campaign).where(
                    Campaign.id == campaign_id,
                    Campaign.owner_id == owner_id,
                )
            )
        ).scalar_one_or_none()
        if campaign is None:
            raise CampaignError("campaign_not_found")
        stats = await self._stats([campaign.id])
        tasks = await self._tasks(campaign.id)
        countries = tuple(
            (
                await self.session.execute(
                    select(CampaignCountry.country_code)
                    .where(CampaignCountry.campaign_id == campaign.id)
                    .order_by(CampaignCountry.country_code)
                )
            ).scalars()
        )
        target_label = campaign.target_url
        if target_label is None and campaign.target_chat_id is not None:
            target_label = str(campaign.target_chat_id)
        if target_label is None:
            target_label = campaign.title or f"#{campaign.id}"
        return CampaignDetail(
            summary=self._summary(campaign, stats[campaign.id]),
            instructions=campaign.instructions,
            target_label=target_label,
            target_url=campaign.target_url,
            countries=countries,
            pause_reason=campaign.pause_reason.value if campaign.pause_reason else None,
            tasks=tuple(
                CampaignTaskView(
                    task_id=task.id,
                    status=task.status,
                    completed_count=task.completed_count,
                    max_completions=task.max_completions,
                )
                for task in tasks
            ),
            verification_mode=campaign.verification_mode,
            retention_days=campaign.retention_days,
            premium_only=campaign.premium_only,
        )


async def finalize_pending_cancellations(session_factory, *, limit: int = 100) -> int:
    """Worker entry point: close cancellation-pending campaigns with no holds."""
    from pr_point.infrastructure.db.unit_of_work import UnitOfWork

    async with session_factory() as session:
        rows = (
            await session.execute(
                select(Campaign.id, Campaign.owner_id)
                .where(
                    Campaign.status == CampaignStatus.DRAINING,
                    Campaign.cancellation_requested_at.is_not(None),
                )
                .order_by(Campaign.id)
                .limit(limit)
            )
        ).all()
    finalized = 0
    for campaign_id, owner_id in rows:
        async with UnitOfWork(session_factory) as uow:
            await CampaignService(uow.session).finalize_cancellation(
                int(owner_id), int(campaign_id)
            )
            campaign = await uow.session.get(Campaign, campaign_id)
            if campaign is not None and campaign.status is CampaignStatus.CANCELLED:
                finalized += 1
    return finalized
