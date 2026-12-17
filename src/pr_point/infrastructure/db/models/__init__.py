"""Approved Phase 2 schema. Importing this package registers all tables."""

from pr_point.infrastructure.db.models.campaign import (
    AutoCampaign,
    AutoCampaignPost,
    AutoCampaignWork,
    AutoSourceConnection,
    AutoSourcePost,
    AutoSourceRequest,
    Campaign,
    CampaignCountry,
    CampaignFundingOperation,
    CampaignRefundOperation,
    Task,
)
from pr_point.infrastructure.db.models.cheque import Cheque, ChequeClaim
from pr_point.infrastructure.db.models.identity import Level, User, UserPreference
from pr_point.infrastructure.db.models.mandatory import (
    ManagedChat,
    MandatorySubscriptionCheckRun,
    MandatorySubscriptionConfig,
    MandatorySubscriptionItem,
)
from pr_point.infrastructure.db.models.payment import (
    FeeWaiver,
    PaymentEvent,
    StarOrder,
    StarPackage,
    StarRefundOperation,
)
from pr_point.infrastructure.db.models.platform_tables import (
    NotificationOutbox,
    ProcessedUpdate,
    Setting,
    SettingHistory,
    TelegramUpdateInbox,
)
from pr_point.infrastructure.db.models.referral import ReferralCarry, ReferralReward
from pr_point.infrastructure.db.models.task_execution import (
    TaskAttempt,
    TaskCompletion,
    TaskSubmission,
    UserHiddenTask,
)
from pr_point.infrastructure.db.models.trust import (
    AdminAuditLog,
    AdminOperation,
    Report,
    SupportTicket,
)
from pr_point.infrastructure.db.models.wallet import (
    LedgerEntry,
    LedgerTransaction,
    WalletAccount,
)

__all__ = [
    "AdminAuditLog",
    "AdminOperation",
    "AutoCampaign",
    "AutoCampaignPost",
    "AutoCampaignWork",
    "AutoSourceConnection",
    "AutoSourcePost",
    "AutoSourceRequest",
    "Campaign",
    "CampaignCountry",
    "CampaignFundingOperation",
    "CampaignRefundOperation",
    "Cheque",
    "ChequeClaim",
    "FeeWaiver",
    "LedgerEntry",
    "LedgerTransaction",
    "Level",
    "ManagedChat",
    "MandatorySubscriptionCheckRun",
    "MandatorySubscriptionConfig",
    "MandatorySubscriptionItem",
    "NotificationOutbox",
    "PaymentEvent",
    "ProcessedUpdate",
    "ReferralCarry",
    "ReferralReward",
    "Report",
    "Setting",
    "SettingHistory",
    "StarOrder",
    "StarPackage",
    "StarRefundOperation",
    "SupportTicket",
    "Task",
    "TaskAttempt",
    "TaskCompletion",
    "TaskSubmission",
    "TelegramUpdateInbox",
    "User",
    "UserHiddenTask",
    "UserPreference",
    "WalletAccount",
]
