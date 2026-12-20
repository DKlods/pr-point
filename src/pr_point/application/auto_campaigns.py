"""Auto campaign creation and lifecycle on top of the manual campaign core.

D3/D5 v1 surface: an owner connects a public channel, then creates one auto
campaign per source. Configuration is intentionally minimal: title, budget,
gross cost per completion, optional expiry, and the existing Premium/country
filters. Every new source post becomes one ``view_post`` task.

Replacing an active auto campaign is an explicit owner action: the owner must
pause or cancel the current campaign first. The database also enforces at most
one active auto campaign per ``source_chat_id`` with a partial unique index.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.application.auto_sources import source_username_is_safe
from pr_point.application.campaigns import (
    CampaignActionResult,
    CampaignService,
)
from pr_point.application.clock import Clock, DatabaseClock
from pr_point.application.earn import COUNTRY_CHOICES
from pr_point.application.economy import load_referral_rates
from pr_point.domain.enums import (
    AutoSourceStatus,
    CampaignStatus,
    CampaignTargetType,
    TaskType,
    UserStatus,
    VerifierMode,
)
from pr_point.domain.policies import (
    MAX_CAMPAIGN_BUDGET_POINTS,
    MAX_CAMPAIGN_COUNTRIES,
    MAX_CAMPAIGN_INSTRUCTIONS_LENGTH,
    MAX_CAMPAIGN_TITLE_LENGTH,
    MAX_GROSS_COST_POINTS,
    MIN_GROSS_COST_POINTS,
    PERFORMER_SHARE_BPS,
    PLATFORM_FEE_BPS,
)
from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoSourceConnection,
    Campaign,
    CampaignCountry,
    Task,
)
from pr_point.infrastructure.db.models.identity import User

logger = logging.getLogger(__name__)


class AutoCampaignError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class AutoCampaignDraft:
    title: str
    budget_total: int
    gross_cost_per_completion: int
    instructions: str
    content_locale: str
    premium_only: bool = False
    countries: tuple[str, ...] = ()
    retention_days: int | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AutoCampaignView:
    campaign_id: int
    source_connection_id: int | None
    source_chat_id: int
    title: str
    status: CampaignStatus
    is_active: bool
    budget_total: int
    gross_cost_per_completion: int
    max_completions: int
    expires_at: datetime | None
    queue_epoch: int


def _view(auto: AutoCampaign, campaign: Campaign) -> AutoCampaignView:
    return AutoCampaignView(
        campaign_id=campaign.id,
        source_connection_id=auto.source_connection_id,
        source_chat_id=auto.source_chat_id,
        title=campaign.title or f"#{campaign.id}",
        status=campaign.status,
        is_active=auto.is_active,
        budget_total=campaign.budget_total,
        gross_cost_per_completion=campaign.gross_cost_per_completion,
        max_completions=campaign.max_completions,
        expires_at=campaign.expires_at,
        queue_epoch=auto.queue_epoch,
    )


class AutoCampaignService:
    def __init__(self, session: AsyncSession, *, clock: Clock | None = None) -> None:
        self.session = session
        self.clock = clock or DatabaseClock()
        self.campaigns = CampaignService(session, clock=self.clock)

    # ---------------------------------------------------------------- creation

    def _validate(self, draft: AutoCampaignDraft) -> tuple[int, int, str, str, tuple[str, ...]]:
        gross = draft.gross_cost_per_completion
        if not MIN_GROSS_COST_POINTS <= gross <= MAX_GROSS_COST_POINTS:
            raise AutoCampaignError("invalid_gross")
        budget = draft.budget_total
        if budget < gross or budget > MAX_CAMPAIGN_BUDGET_POINTS:
            raise AutoCampaignError("invalid_budget")
        completions = budget // gross
        if completions < 1:
            raise AutoCampaignError("invalid_budget")
        instructions = (draft.instructions or "").strip()
        if not instructions or len(instructions) > MAX_CAMPAIGN_INSTRUCTIONS_LENGTH:
            raise AutoCampaignError("invalid_instructions")
        title = (draft.title or "").strip()
        if not title:
            title = instructions.splitlines()[0][:80] or "Auto campaign"
        if len(title) > MAX_CAMPAIGN_TITLE_LENGTH:
            raise AutoCampaignError("invalid_title")
        if draft.content_locale not in {"ru", "en"}:
            raise AutoCampaignError("invalid_locale")
        if draft.retention_days is not None and not 1 <= draft.retention_days <= 30:
            raise AutoCampaignError("retention_invalid")
        if draft.expires_at is not None and draft.expires_at.tzinfo is None:
            raise AutoCampaignError("invalid_expiry")
        countries = tuple(dict.fromkeys(code.strip().upper() for code in draft.countries if code))
        if len(countries) > MAX_CAMPAIGN_COUNTRIES:
            raise AutoCampaignError("countries_invalid")
        if any(code not in COUNTRY_CHOICES for code in countries):
            raise AutoCampaignError("countries_invalid")
        if gross * PLATFORM_FEE_BPS // 10_000 >= gross:
            raise AutoCampaignError("invalid_gross")
        return budget, completions, title, instructions, countries

    async def create_and_fund(
        self,
        owner_id: int,
        source_connection_id: int,
        draft: AutoCampaignDraft,
        *,
        creation_key: str,
    ) -> Campaign:
        key = (creation_key or "").strip()
        if not key or len(key) > 64:
            raise AutoCampaignError("invalid_creation_key")
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"auto_campaign_create:{key}"},
        )
        existing = (
            await self.session.execute(select(Campaign).where(Campaign.creation_key == key))
        ).scalar_one_or_none()
        if existing is not None:
            if existing.owner_id != owner_id:
                raise AutoCampaignError("campaign_conflict")
            return existing

        source = (
            await self.session.execute(
                select(AutoSourceConnection)
                .where(AutoSourceConnection.id == source_connection_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if source is None or source.owner_id != owner_id:
            raise AutoCampaignError("source_not_found")
        if source.status is not AutoSourceStatus.ACTIVE:
            raise AutoCampaignError("source_not_active")
        if not source_username_is_safe(source):
            raise AutoCampaignError("source_username_stale")
        if not source.ingestion_enabled or not source.bot_is_member:
            raise AutoCampaignError("source_unavailable")

        active = (
            await self.session.execute(
                select(AutoCampaign.id, AutoCampaign.campaign_id).where(
                    AutoCampaign.source_connection_id == source.id,
                    AutoCampaign.is_active.is_(True),
                )
            )
        ).one_or_none()
        if active is not None:
            raise AutoCampaignError(f"active_auto_exists:{active.campaign_id}")

        owner = await self.session.get(User, owner_id)
        if owner is None or owner.status is not UserStatus.ACTIVE:
            raise AutoCampaignError("owner_not_active")

        budget, completions, title, instructions, countries = self._validate(draft)
        referral_rates = await load_referral_rates(self.session)
        campaign = Campaign(
            owner_id=owner_id,
            title=title,
            task_type=TaskType.VIEW_POST,
            target_type=CampaignTargetType.POST,
            target_chat_id=source.telegram_chat_id,
            target_message_id=None,
            target_url=None,
            verification_mode=VerifierMode.TIMED_CONFIRMATION,
            budget_total=budget,
            gross_cost_per_completion=draft.gross_cost_per_completion,
            max_completions=completions,
            fee_rate_bps=PLATFORM_FEE_BPS,
            performer_share_bps=PERFORMER_SHARE_BPS,
            fee_policy_snapshot={
                "fee_rate_bps": PLATFORM_FEE_BPS,
                "performer_share_bps": PERFORMER_SHARE_BPS,
                "referral_standard_bps": referral_rates.standard_bps,
                "referral_premium_bps": referral_rates.premium_bps,
                "referral_funding": "marketing_budget_then_accrual",
                "source": "phase12_auto",
            },
            content_locale=draft.content_locale,
            instructions=instructions,
            premium_only=draft.premium_only,
            retention_days=draft.retention_days,
            auto_enabled=True,
            status=CampaignStatus.DRAFT,
            creation_key=key,
            expires_at=draft.expires_at,
        )
        self.session.add(campaign)
        await self.session.flush()
        for code in countries:
            self.session.add(CampaignCountry(campaign_id=campaign.id, country_code=code))
        auto_campaign = AutoCampaign(
            campaign_id=campaign.id,
            source_connection_id=source.id,
            source_chat_id=source.telegram_chat_id,
            is_active=False,
            queue_epoch=0,
        )
        self.session.add(auto_campaign)
        await self.session.flush()

        await self.campaigns.confirm_draft(owner_id, campaign.id)
        auto_campaign.is_active = True
        await self.session.flush()
        logger.info(
            "auto_campaign.activated campaign_id=%s source_chat_id=%s owner_id=%s",
            campaign.id,
            source.telegram_chat_id,
            owner_id,
        )
        return campaign

    # --------------------------------------------------------------- lifecycle

    async def list_campaigns(self, owner_id: int) -> tuple[AutoCampaignView, ...]:
        rows = (
            await self.session.execute(
                select(AutoCampaign, Campaign)
                .join(Campaign, Campaign.id == AutoCampaign.campaign_id)
                .where(Campaign.owner_id == owner_id)
                .order_by(Campaign.id.desc())
            )
        ).all()
        return tuple(_view(auto, campaign) for auto, campaign in rows)

    async def get_campaign(self, owner_id: int, campaign_id: int) -> AutoCampaignView:
        row = (
            await self.session.execute(
                select(AutoCampaign, Campaign)
                .join(Campaign, Campaign.id == AutoCampaign.campaign_id)
                .where(
                    AutoCampaign.campaign_id == campaign_id,
                    Campaign.owner_id == owner_id,
                )
            )
        ).one_or_none()
        if row is None:
            raise AutoCampaignError("campaign_not_found")
        return _view(*row)

    async def active_for_source(
        self, owner_id: int, source_connection_id: int
    ) -> AutoCampaignView | None:
        row = (
            await self.session.execute(
                select(AutoCampaign, Campaign)
                .join(Campaign, Campaign.id == AutoCampaign.campaign_id)
                .where(
                    AutoCampaign.source_connection_id == source_connection_id,
                    AutoCampaign.is_active.is_(True),
                    Campaign.owner_id == owner_id,
                )
            )
        ).one_or_none()
        return _view(*row) if row is not None else None

    async def pause(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        return await self.campaigns.pause(owner_id, campaign_id)

    async def resume(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        return await self.campaigns.resume(owner_id, campaign_id)

    async def cancel(self, owner_id: int, campaign_id: int) -> CampaignActionResult:
        return await self.campaigns.cancel(owner_id, campaign_id)

    async def counts(self, campaign_id: int) -> dict[str, int]:
        auto = (
            await self.session.execute(
                select(AutoCampaign).where(AutoCampaign.campaign_id == campaign_id)
            )
        ).scalar_one_or_none()
        if auto is None:
            return {}
        tasks = (
            await self.session.execute(select(Task).where(Task.campaign_id == campaign_id))
        ).scalars()
        return {
            "tasks": sum(1 for _ in tasks),
            "queue_epoch": auto.queue_epoch,
            "dropped": auto.capacity_dropped_total,
        }


async def expire_auto_campaigns(session_factory, *, limit: int = 50) -> int:
    """Expire auto campaigns whose ``expires_at`` has passed.

    The campaign enters the normal draining path: unreserved escrow is refunded
    immediately, live reservations settle/release under their existing rules,
    and the final drain finalizes once the last reservation resolves. Manual
    campaign expiry behavior is unchanged.
    """
    from pr_point.infrastructure.db.unit_of_work import UnitOfWork

    clock = DatabaseClock()
    async with session_factory() as session:
        now = await clock.now(session)
        rows = list(
            (
                await session.execute(
                    select(Campaign.id, Campaign.owner_id)
                    .join(AutoCampaign, AutoCampaign.campaign_id == Campaign.id)
                    .where(
                        Campaign.status == CampaignStatus.ACTIVE,
                        Campaign.expires_at.is_not(None),
                        Campaign.expires_at <= now,
                    )
                    .order_by(Campaign.id)
                    .limit(limit)
                )
            ).all()
        )
    expired = 0
    for campaign_id, owner_id in rows:
        async with UnitOfWork(session_factory) as uow:
            try:
                result = await CampaignService(uow.session, clock=clock).expire(
                    int(owner_id), int(campaign_id)
                )
                expired += int(result.changed)
            except Exception:  # pragma: no cover - defensive worker isolation
                logger.exception("auto_campaign.expiry_failed campaign_id=%s", campaign_id)
    return expired
