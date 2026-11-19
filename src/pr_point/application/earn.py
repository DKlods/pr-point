"""Earn listing, eligibility, explicit start, hide, and report services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, false, func, or_, select, text, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.domain.enums import (
    AttemptStatus,
    CampaignStatus,
    CampaignTargetType,
    LedgerOperationType,
    ReportStatus,
    ReportTargetType,
    TaskStatus,
    TaskType,
    UserStatus,
    WalletAccountStatus,
    WalletAccountType,
    WalletOwnerType,
)
from pr_point.domain.ledger import EntrySpec, attempt_reserve_key
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.models.campaign import Campaign, CampaignCountry, Task
from pr_point.infrastructure.db.models.identity import User
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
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
}
CATEGORY_TARGET_TYPES = {
    "channel": CampaignTargetType.CHANNEL,
    "group": CampaignTargetType.GROUP,
}
REPORT_REASONS = ("spam", "misleading", "prohibited", "broken_target", "other")
EARN_PAGE_SIZE = 5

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


@dataclass(frozen=True, slots=True)
class StartContext:
    task_id: int
    campaign_id: int
    task_type: str
    category: str
    chat_id: int
    title: str
    target_url: str | None
    gross_points: int
    fee_rate_bps: int


@dataclass(frozen=True, slots=True)
class StartResult:
    attempt_id: int
    task_id: int
    expires_at: datetime
    already_active: bool


@dataclass(frozen=True, slots=True)
class AttemptContext:
    attempt_id: int
    task_id: int
    campaign_id: int
    task_type: str
    category: str
    chat_id: int
    title: str
    target_url: str | None
    expires_at: datetime
    status: str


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


def category_for(task_type: TaskType) -> str:
    if task_type is TaskType.SUBSCRIBE_CHANNEL:
        return "channel"
    if task_type is TaskType.SUBSCRIBE_GROUP:
        return "group"
    raise TaskNotAvailableError(f"unsupported task type: {task_type}")


def _target_label(task: Task, campaign: Campaign) -> str:
    if campaign.title:
        return campaign.title
    first_line = task.instructions.strip().splitlines()[0] if task.instructions.strip() else ""
    return first_line[:80] or f"Task {task.id}"


def reward_for(gross: int, fee_rate_bps: int) -> int:
    return gross - (gross * fee_rate_bps // 10_000)


class EarnService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.ledger = WalletLedgerService(session)

    async def _get_user(self, user_id: int) -> User:
        user = await self.session.get(User, user_id)
        if user is None:
            raise UserNotEligibleError("user does not exist")
        return user

    def _eligible_conditions(self, user: User, category: str) -> list[object]:
        task_type = CATEGORY_TASK_TYPES[category]
        target_type = CATEGORY_TARGET_TYPES[category]
        now = datetime.now(UTC)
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
        return [
            Task.task_type == task_type,
            Task.status == TaskStatus.ACTIVE,
            Campaign.target_type == target_type,
            Campaign.status == CampaignStatus.ACTIVE,
            Campaign.owner_id != user.id,
            true() if user.is_premium else Campaign.premium_only.is_(False),
            Campaign.expires_at.is_(None) | (Campaign.expires_at > now),
            Task.completed_count + active_attempt_count < Task.max_completions,
            func.coalesce(Task.target_chat_id, Campaign.target_chat_id).is_not(None),
            escrow_balance >= Campaign.gross_cost_per_completion,
            or_(~has_countries, country_matches),
        ]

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
        cards = tuple(
            self._card(task, campaign, countries.get(campaign.id, []), attempts.get(task.id))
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
        channel = await self.list_page(user_id, "channel", page=1, page_size=1)
        group = await self.list_page(user_id, "group", page=1, page_size=1)
        return EarnCounts(channel=channel.total, group=group.total)

    def _card(
        self,
        task: Task,
        campaign: Campaign,
        countries: list[str],
        attempt: TaskAttempt | None,
    ) -> EarnTaskCard:
        category = category_for(task.task_type)
        reward = reward_for(campaign.gross_cost_per_completion, campaign.fee_rate_bps)
        can_start = (
            task.status is TaskStatus.ACTIVE
            and campaign.status is CampaignStatus.ACTIVE
            and attempt is None
        )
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
            target_url=safe_target_url(campaign.target_url),
            task_status=task.status.value,
            campaign_status=campaign.status.value,
            existing_attempt_id=attempt.id if attempt is not None else None,
            can_start=can_start,
        )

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
        if task.task_type not in {TaskType.SUBSCRIBE_CHANNEL, TaskType.SUBSCRIBE_GROUP}:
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
        return self._card(task, campaign, countries, attempt)

    async def _validate_common(
        self,
        user: User,
        task: Task,
        campaign: Campaign,
        category: str,
        now: datetime,
        *,
        check_capacity: bool,
    ) -> int:
        if user.status is not UserStatus.ACTIVE:
            raise UserNotEligibleError("user cannot start new attempts")
        if task.status is not TaskStatus.ACTIVE or campaign.status is not CampaignStatus.ACTIVE:
            raise TaskNotAvailableError("task is not active")
        if campaign.owner_id == user.id:
            raise UserNotEligibleError("owner cannot perform own task")
        if campaign.expires_at is not None and campaign.expires_at <= now:
            raise TaskNotAvailableError("campaign expired")
        if check_capacity:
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
        if chat_id is None:
            raise TaskNotAvailableError("target chat is missing")
        if campaign.target_type is not CATEGORY_TARGET_TYPES[category]:
            raise TaskNotAvailableError("target type mismatch")
        return chat_id

    async def preflight(self, user_id: int, task_id: int) -> StartContext:
        """Read-only validation before any membership API call or reservation."""
        user = await self._get_user(user_id)
        now = datetime.now(UTC)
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
            user, task, campaign, category, now, check_capacity=True
        )
        return StartContext(
            task_id=task.id,
            campaign_id=campaign.id,
            task_type=task.task_type.value,
            category=category,
            chat_id=chat_id,
            title=_target_label(task, campaign),
            target_url=safe_target_url(campaign.target_url),
            gross_points=campaign.gross_cost_per_completion,
            fee_rate_bps=campaign.fee_rate_bps,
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
        chat_id = campaign.target_chat_id or task.target_chat_id
        if chat_id is None:
            raise TaskNotAvailableError("target chat is missing")
        return AttemptContext(
            attempt_id=attempt.id,
            task_id=task.id,
            campaign_id=campaign.id,
            task_type=task.task_type.value,
            category=category_for(task.task_type),
            chat_id=chat_id,
            title=_target_label(task, campaign),
            target_url=safe_target_url(campaign.target_url),
            expires_at=attempt.expires_at,
            status=attempt.status.value,
        )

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

    async def create_attempt(
        self,
        user_id: int,
        task_id: int,
        *,
        ttl_minutes: int = 60,
        preflight_member_status: str | None = None,
        now: datetime | None = None,
    ) -> StartResult:
        """Create the attempt and reserve gross budget in one transaction."""
        current = now or datetime.now(UTC)
        user = await self._get_user(user_id)
        row = (
            await self.session.execute(
                select(Task, Campaign)
                .join(Campaign, Campaign.id == Task.campaign_id)
                .where(Task.id == task_id)
                .with_for_update(of=[Task, Campaign])
            )
        ).one_or_none()
        if row is None:
            raise TaskNotFoundError()
        task, campaign = row
        category = category_for(task.task_type)
        existing = await self.load_active_attempt(user.id, task.id)
        if existing is not None:
            return StartResult(
                attempt_id=existing.id,
                task_id=task.id,
                expires_at=existing.expires_at,
                already_active=True,
            )
        chat_id = await self._validate_common(
            user, task, campaign, category, current, check_capacity=True
        )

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
            expires_at=current + timedelta(minutes=ttl_minutes),
            verifier_payload={
                "verifier": task.task_type.value,
                "target_chat_id": chat_id,
                "preflight_member_status": preflight_member_status,
            },
        )
        self.session.add(attempt)
        await self.session.flush()
        escrow.owner_id = attempt.id
        await self.session.flush()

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
        )

    async def hide_task(self, user_id: int, task_id: int) -> bool:
        task_exists = (
            await self.session.execute(select(Task.id).where(Task.id == task_id))
        ).scalar_one_or_none()
        if task_exists is None:
            raise TaskNotFoundError()
        result = await self.session.execute(
            pg_insert(UserHiddenTask)
            .values(user_id=user_id, task_id=task_id, hidden_at=datetime.now(UTC))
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
