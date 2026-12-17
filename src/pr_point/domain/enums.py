"""Stable, language-neutral enums shared by the domain and the database.

These are Python ``StrEnum`` classes so the same values are used in SQLAlchemy
native PostgreSQL enums, service code, and tests. They contain no framework
imports and remain part of the pure domain layer.
"""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    USER = "user"
    MODERATOR = "moderator"
    ADMIN = "admin"


class UserStatus(StrEnum):
    ACTIVE = "active"
    RESTRICTED = "restricted"
    SUSPENDED = "suspended"
    ANONYMIZED = "anonymized"


class LocaleSource(StrEnum):
    MANUAL = "manual"
    TELEGRAM = "telegram"
    FALLBACK = "fallback"


class WalletOwnerType(StrEnum):
    USER = "user"
    CAMPAIGN = "campaign"
    ATTEMPT = "attempt"
    CHEQUE = "cheque"
    STAR_ORDER = "star_order"
    SYSTEM = "system"


class WalletAccountType(StrEnum):
    USER_AVAILABLE = "user_available"
    CAMPAIGN_ESCROW = "campaign_escrow"
    ATTEMPT_ESCROW = "attempt_escrow"
    CHEQUE_ESCROW = "cheque_escrow"
    REFUND_ESCROW = "refund_escrow"
    PLATFORM_FEE_REVENUE = "platform_fee_revenue"
    MARKETING_BUDGET = "marketing_budget"
    REFERRAL_PAYABLE = "referral_payable"
    REFERRAL_EXPENSE = "referral_expense"
    PLATFORM_ADJUSTMENT = "platform_adjustment"
    PAYMENT_CLEARING = "payment_clearing"


class WalletAccountStatus(StrEnum):
    ACTIVE = "active"
    FROZEN = "frozen"
    CLOSED = "closed"


class LedgerTransactionStatus(StrEnum):
    DRAFT = "draft"
    POSTED = "posted"


class LedgerOperationType(StrEnum):
    CAMPAIGN_FUND = "campaign_fund"
    ATTEMPT_RESERVE = "attempt_reserve"
    ATTEMPT_SETTLE = "attempt_settle"
    ATTEMPT_RELEASE = "attempt_release"
    CAMPAIGN_REFUND = "campaign_refund"
    CHEQUE_CREATE = "cheque_create"
    CHEQUE_CLAIM = "cheque_claim"
    CHEQUE_REFUND = "cheque_refund"
    STARS_TOPUP = "stars_topup"
    STARS_REFUND = "stars_refund"
    REFUND_RESERVE = "refund_reserve"
    REFUND_RELEASE = "refund_release"
    REFERRAL_REWARD = "referral_reward"
    REFERRAL_ACCRUAL = "referral_accrual"
    REFERRAL_SETTLEMENT = "referral_settlement"
    MARKETING_ALLOCATION = "marketing_allocation"
    ADMIN_ADJUSTMENT = "admin_adjustment"
    REVERSAL = "reversal"


class CampaignTargetType(StrEnum):
    CHANNEL = "channel"
    GROUP = "group"
    POST = "post"
    BOT = "bot"
    WEB_APP = "web_app"


class CampaignStatus(StrEnum):
    DRAFT = "draft"
    VALIDATING = "validating"
    ACTIVE = "active"
    DRAINING = "draining"
    PAUSED = "paused"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class PauseReason(StrEnum):
    OWNER_PAUSED = "owner_paused"
    BOT_LOST_ADMIN = "bot_lost_admin"
    TARGET_UNAVAILABLE = "target_unavailable"
    BUDGET_EXHAUSTED = "budget_exhausted"
    POLICY_REVIEW = "policy_review"
    REPORT_REVIEW = "report_review"
    ADMIN_PAUSED = "admin_paused"
    CANCELLATION_PENDING = "cancellation_pending"


class TaskType(StrEnum):
    SUBSCRIBE_CHANNEL = "subscribe_channel"
    SUBSCRIBE_GROUP = "subscribe_group"
    VIEW_POST = "view_post"
    REACTION = "reaction"
    BOT_ACTION = "bot_action"
    WEB_APP = "web_app"
    PREMIUM_BOOST = "premium_boost"


class TaskSourceKind(StrEnum):
    MANUAL = "manual"
    AUTO = "auto"


class TaskStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"


class VerifierMode(StrEnum):
    AUTOMATIC = "automatic"
    TIMED_CONFIRMATION = "timed_confirmation"
    MANUAL = "manual"
    WEB_APP = "web_app"
    INTEGRATION = "integration"


class AttemptStatus(StrEnum):
    STARTED = "started"
    WAITING = "waiting"
    SUBMITTED = "submitted"
    PENDING_RETENTION = "pending_retention"
    SETTLED = "settled"
    FAILED = "failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class SubmissionStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    NEEDS_RESUBMISSION = "needs_resubmission"
    ESCALATED = "escalated"
    EXPIRED = "expired"


class CompletionStatus(StrEnum):
    SETTLED = "settled"
    REVERSED = "reversed"


class ChequeStatus(StrEnum):
    ACTIVE = "active"
    PARTIALLY_CLAIMED = "partially_claimed"
    FULLY_CLAIMED = "fully_claimed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class StarOrderStatus(StrEnum):
    CREATED = "created"
    INVOICE_SENT = "invoice_sent"
    PRE_CHECKOUT_PASSED = "pre_checkout_passed"
    PAID = "paid"
    FAILED = "failed"
    REFUND_PENDING = "refund_pending"
    RECONCILING = "reconciling"
    REFUNDED = "refunded"
    SUPPORT_REVIEW = "support_review"


class ReferralRewardStatus(StrEnum):
    CALCULATED = "calculated"
    ACCRUED = "accrued"
    PAID = "paid"
    REVERSED = "reversed"


class WaiverStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class ReportTargetType(StrEnum):
    TASK = "task"
    CAMPAIGN = "campaign"
    USER = "user"
    CHEQUE = "cheque"
    MESSAGE = "message"


class ReportStatus(StrEnum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    REJECTED = "rejected"


class SupportStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING_USER = "waiting_user"
    RESOLVED = "resolved"
    CLOSED = "closed"


class CompletionReviewResult(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"


class AutoPostStatus(StrEnum):
    DISCOVERED = "discovered"
    TASK_CREATED = "task_created"
    SKIPPED = "skipped"
    FAILED = "failed"
    SUPPORT_REVIEW = "support_review"


class AutoSourceStatus(StrEnum):
    """Lifecycle of an owner-verified channel connection.

    ``pending`` means a request was issued but the owner has not selected the
    channel yet. ``active`` means the connection was authenticated through a
    ``ChatShared`` update. Membership loss is tracked separately by
    ``ingestion_enabled`` and the bot member status, so a restored membership
    never silently reactivates ingestion. ``disabled`` is a permanent owner
    action; it keeps the source identity so post ids are never recycled.
    """

    PENDING = "pending"
    ACTIVE = "active"
    DISABLED = "disabled"


class AutoWorkStatus(StrEnum):
    """Per-campaign work item state.

    ``deferred_queue_full`` is terminal: the compact source identity is kept as
    a tombstone, but the item never becomes a task. ``pending`` with a future
    ``next_attempt_at`` is the bounded deferral state.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    TASK_CREATED = "task_created"
    DEFERRED_QUEUE_FULL = "deferred_queue_full"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    SKIPPED = "skipped"
    FAILED = "failed"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    DEAD = "dead"


class ProcessedUpdateStatus(StrEnum):
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class ManagedChatAccessState(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    MISSING_RIGHTS = "missing_rights"
    CHAT_NOT_FOUND = "chat_not_found"
    KICKED = "kicked"
    PAUSED = "paused"


class CampaignStatusTrigger(StrEnum):
    ACTIVATED = "activated"
    CAPACITY_REACHED = "capacity_reached"
    BUDGET_EXHAUSTED = "budget_exhausted"
    EXPIRED = "expired"
    OWNER_PAUSED = "owner_paused"
    OWNER_RESUMED = "owner_resumed"
    ADMIN_PAUSED = "admin_paused"
    ADMIN_RESUMED = "admin_resumed"
    TARGET_UNAVAILABLE = "target_unavailable"
    ATTEMPT_RESOLVED = "attempt_resolved"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    REJECTED = "rejected"
