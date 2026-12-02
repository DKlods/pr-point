"""Advertiser campaign preview, funding, lifecycle, and statistics services.

The service owns business rules only. Handlers validate input, call these
methods inside a unit of work, and render localized screens. Money always moves
through :class:`WalletLedgerService`; this module never edits a balance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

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
    safe_target_url,
    safe_web_app_url,
)
from pr_point.application.outbox import enqueue_notification
from pr_point.domain.enums import (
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
    REFERRAL_RATE_BPS,
)
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import (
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
_ACTIVE_ATTEMPT_STATUSES = ACTIVE_ATTEMPT_STATUSES
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")
_NUMERIC_RE = re.compile(r"^-?[0-9]{4,20}$")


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


def _username_from(raw: str) -> str | None:
    value = raw.strip()
    if value.startswith("@"):
        candidate = value[1:]
        return candidate if _USERNAME_RE.match(candidate) else None
    safe = safe_target_url(value)
    if safe is None:
        return None
    host = (urlsplit(safe).hostname or "").lower()
    if host not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
        return None
    parts = urlsplit(safe).path.strip("/").split("/")
    if len(parts) != 1:
        return None
    candidate = parts[0]
    return candidate if _USERNAME_RE.match(candidate) else None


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
        username = _username_from(value)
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
        url = safe_target_url(remainder) if remainder else None
        if remainder and url is None:
            raise CampaignError("invalid_target")
        return TargetSpec(target_type=target_type, target_chat_id=chat_id, target_url=url)
    raise CampaignError("invalid_task_type")


def verifier_mode_for(
    task_type: TaskType,
    *,
    reaction_updates_enabled: bool,
    web_app_auto_enabled: bool,
) -> VerifierMode:
    if task_type in {TaskType.SUBSCRIBE_CHANNEL, TaskType.SUBSCRIBE_GROUP}:
        return VerifierMode.AUTOMATIC
    if task_type is TaskType.VIEW_POST:
        return VerifierMode.TIMED_CONFIRMATION
    if task_type is TaskType.REACTION:
        return VerifierMode.AUTOMATIC if reaction_updates_enabled else VerifierMode.MANUAL
    if task_type is TaskType.BOT_ACTION:
        return VerifierMode.MANUAL
    if task_type is TaskType.WEB_APP:
        return VerifierMode.WEB_APP if web_app_auto_enabled else VerifierMode.MANUAL
    if task_type is TaskType.PREMIUM_BOOST:
        return VerifierMode.AUTOMATIC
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
        if draft.task_type in CHAT_TASK_TYPES:
            limitations.append("bot_admin_required")
        if draft.premium_only:
            limitations.append("premium_only")
        if draft.task_type is TaskType.REACTION and mode is VerifierMode.AUTOMATIC:
            limitations.append("reaction_updates")
        if draft.task_type is TaskType.PREMIUM_BOOST:
            limitations.append("premium_boost_api")
        if draft.task_type is TaskType.WEB_APP and mode is VerifierMode.WEB_APP:
            limitations.append("web_app_attestation")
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
                "referral_rate_bps": REFERRAL_RATE_BPS,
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

    async def confirm_draft(self, owner_id: int, campaign_id: int) -> Campaign:
        """Fund a draft atomically and publish its task."""
        await self._lock_tasks(campaign_id)
        campaign = await self._lock_campaign(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.ACTIVE:
            return campaign
        if campaign.status is not CampaignStatus.DRAFT:
            raise CampaignError("campaign_not_fundable")
        if campaign.funding_seq != 0:
            raise CampaignError("campaign_not_fundable")
        owner = await self.session.get(User, owner_id)
        if owner is None or owner.status is not UserStatus.ACTIVE:
            raise CampaignError("owner_not_active")
        now = await self.clock.now(self.session)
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
        self, owner_id: int, draft: CampaignDraft, *, creation_key: str
    ) -> Campaign:
        campaign = await self.create_draft(owner_id, draft, creation_key=creation_key)
        return await self.confirm_draft(owner_id, campaign.id)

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
        # Lock order matches settlement: attempt -> task -> campaign.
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
        await self._lock_tasks(campaign_id)
        campaign = await self._lock_campaign(campaign_id)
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
        for task in await self._tasks(campaign.id):
            if task.status is TaskStatus.ACTIVE:
                task.status = TaskStatus.PAUSED
                task.pause_reason = PauseReason.OWNER_PAUSED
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
        await self._lock_tasks(campaign_id)
        campaign = await self._lock_campaign(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        if campaign.status is CampaignStatus.ACTIVE:
            return CampaignActionResult(campaign.id, campaign.status.value, changed=False)
        if campaign.status is not CampaignStatus.PAUSED:
            raise CampaignError("campaign_not_resumable")
        # Only an owner pause can be lifted by the owner. Admin, policy, report,
        # bot-permission, and cancellation pauses need the relevant subsystem.
        if campaign.pause_reason is not PauseReason.OWNER_PAUSED:
            raise CampaignError("campaign_not_resumable")
        now = await self.clock.now(self.session)
        if campaign.expires_at is not None and campaign.expires_at <= now:
            raise CampaignError("campaign_expired")
        escrow = await self.ledger.get_or_create_account(
            owner_type=WalletOwnerType.CAMPAIGN,
            owner_id=campaign.id,
            account_type=WalletAccountType.CAMPAIGN_ESCROW,
        )
        locked = await self.ledger.lock_accounts([escrow.id])
        if locked[escrow.id].balance < campaign.gross_cost_per_completion:
            raise CampaignError("insufficient_budget")
        tasks = await self._tasks(campaign.id)
        if not tasks:
            raise CampaignError("campaign_not_resumable")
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
            if task.status is TaskStatus.PAUSED:
                task.status = TaskStatus.ACTIVE
                task.pause_reason = None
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

    def _target_ready(self, task: Task, campaign: Campaign) -> bool:
        category = category_for(task.task_type)
        if (
            category in {"channel", "group", "reaction", "premium_boost"}
            and (task.target_chat_id or campaign.target_chat_id) is None
        ):
            return False
        if category == "reaction":
            return safe_post_url(campaign.target_url) is not None
        if category == "view_post":
            return safe_post_url(campaign.target_url) is not None
        if category == "bot_action":
            return task.target_bot_username is not None
        if category == "web_app":
            return safe_web_app_url(task.web_app_url or campaign.target_url) is not None
        return True

    async def cancel(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        await self._lock_active_attempts(campaign_id)
        await self._lock_tasks(campaign_id)
        campaign = await self._lock_campaign(campaign_id)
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
        now = await self.clock.now(self.session)
        tasks = await self._tasks(campaign.id)
        if campaign.status is CampaignStatus.DRAFT:
            campaign.status = CampaignStatus.CANCELLED
            campaign.closed_at = now
            for task in tasks:
                if task.status is TaskStatus.DRAFT:
                    task.status = TaskStatus.CANCELLED
                    task.closed_at = now
            await self.session.flush()
            return CampaignActionResult(campaign.id, campaign.status.value, changed=True)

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
                task.closed_at = now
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
        await self._lock_active_attempts(campaign_id)
        await self._lock_tasks(campaign_id)
        campaign = await self._lock_campaign(campaign_id)
        if campaign.owner_id != owner_id:
            raise CampaignError("campaign_not_found")
        now = await self.clock.now(self.session)
        return await maybe_finalize_cancellation(self.session, campaign, now=now)

    # ------------------------------------------------------------- statistics

    async def _stats(
        self, campaign_ids: list[int]
    ) -> dict[int, tuple[int, int, int, int, int, int]]:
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
        spent_rows = (
            await self.session.execute(
                select(Task.campaign_id, func.coalesce(func.sum(TaskCompletion.gross_cost), 0))
                .join(TaskCompletion, TaskCompletion.task_id == Task.id)
                .where(
                    Task.campaign_id.in_(campaign_ids),
                    TaskCompletion.status == CompletionStatus.SETTLED,
                )
                .group_by(Task.campaign_id)
            )
        ).all()
        spent = {int(cid): int(total) for cid, total in spent_rows}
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
        completed_rows = (
            await self.session.execute(
                select(Task.campaign_id, func.coalesce(func.sum(Task.completed_count), 0))
                .where(Task.campaign_id.in_(campaign_ids))
                .group_by(Task.campaign_id)
            )
        ).all()
        completed = {int(cid): int(total) for cid, total in completed_rows}
        pending_rows = (
            await self.session.execute(
                select(Task.campaign_id, func.count(TaskSubmission.id))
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
        return {
            cid: (
                escrow.get(cid, 0),
                reserved.get(cid, 0),
                spent.get(cid, 0),
                refunded.get(cid, 0),
                completed.get(cid, 0),
                pending.get(cid, 0),
            )
            for cid in campaign_ids
        }

    def _summary(
        self,
        campaign: Campaign,
        stats: tuple[int, int, int, int, int, int],
    ) -> CampaignSummary:
        escrow, reserved, spent, refunded, completed, pending = stats
        return CampaignSummary(
            campaign_id=campaign.id,
            title=campaign.title or f"#{campaign.id}",
            task_type=campaign.task_type,
            status=campaign.status,
            budget_total=campaign.budget_total,
            gross_cost_per_completion=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
            max_completions=campaign.max_completions,
            completed_count=completed,
            escrow_available=escrow,
            reserved=reserved,
            spent=spent,
            refunded=refunded,
            pending_reviews=pending,
            created_at=campaign.created_at,
            expires_at=campaign.expires_at,
            cancellation_requested_at=campaign.cancellation_requested_at,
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
