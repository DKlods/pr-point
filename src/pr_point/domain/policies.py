"""Small, shared product policy constants.

Values that affect more than one layer live here so configuration defaults,
services, and tests cannot drift apart. They are not secrets and carry no
runtime state.
"""

from __future__ import annotations

# Telegram provides no reading receipt. A view-post task is a timed
# confirmation interaction; this delay only prevents an instant confirmation.
DEFAULT_VIEW_CONFIRM_DELAY_SECONDS = 10
MIN_VIEW_CONFIRM_DELAY_SECONDS = 1
MAX_VIEW_CONFIRM_DELAY_SECONDS = 300

# Advertiser campaign economics (Phase 7). The settings table carries the same
# defaults; services use these constants until a settings loader exists.
PLATFORM_FEE_BPS = 1000
PERFORMER_SHARE_BPS = 9000
MIN_GROSS_COST_POINTS = 1
MAX_GROSS_COST_POINTS = 1000
MAX_CAMPAIGN_BUDGET_POINTS = 1_000_000
CAMPAIGN_PAGE_SIZE = 5
MAX_CAMPAIGN_TITLE_LENGTH = 120
MAX_CAMPAIGN_INSTRUCTIONS_LENGTH = 1000
MAX_CAMPAIGN_COUNTRIES = 20

# Account transaction history (Phase 9). Referral rates are not constants: they
# are operator settings loaded through ``application.economy``.
HISTORY_PAGE_SIZE = 5

# Cheques (Phase 8). The canonical product rule is a minimum of 10 Points and
# exact division by the activation count. The upper bounds are safety limits,
# not product promises: they keep one request from creating an unreasonable
# number of rows or an unbounded escrow. The v1 UI fixes expiry at 30 days
# (ADR-093); the service keeps a validated override for tests and future admin
# tooling.
MIN_CHEQUE_POINTS = 10
MAX_CHEQUE_TOTAL_POINTS = 1_000_000
MAX_CHEQUE_ACTIVATIONS = 1000
DEFAULT_CHEQUE_EXPIRY_DAYS = 30
MAX_CHEQUE_EXPIRY_DAYS = 90
CHEQUE_PAGE_SIZE = 5

# Telegram Stars top-ups (Phase 10). An invoice is short lived; a payment that
# arrives after the invoice expiry is still credited so Telegram never takes
# Stars without delivering Points. The grace window bounds how long such a
# late payment remains creditable before the order is failed by the worker.
STAR_ORDER_TTL_MINUTES = 30
STAR_PAYMENT_GRACE_HOURS = 24

# Refunds are reconciled, never blindly retried. The worker checks uncertain
# refunds after this delay and alerts after the attempt bound is reached.
STAR_REFUND_RECONCILE_SECONDS = 15 * 60
STAR_REFUND_MAX_RECONCILE_ATTEMPTS = 8
STAR_REFUND_RECONCILE_PAGE_SIZE = 100
STAR_REFUND_RECONCILE_MAX_PAGES = 3

# A refund operation is written as ``reserved`` and then promoted to ``sent``
# before the external call. The worker only recovers a reservation older than
# this grace window so it cannot race a live request that is between those two
# transactions. ``reserved`` means no external call was initiated; ``sent``
# means a call may have happened and must be reconciled, never repeated blindly.
STAR_REFUND_RESERVED_GRACE_SECONDS = 60

# Every inline callback carries an issue time. The bot uses these bounds for a
# cheap early rejection, and the application service re-checks them against the
# authoritative database clock before any financial or lifecycle mutation.
STALE_CALLBACK_SECONDS = 900
MAX_CALLBACK_FUTURE_SKEW_SECONDS = 60

# Telegram Mini App ``initData`` is accepted for a short window and its nonce
# is single use. Both limits are enforced against the authoritative database
# clock, never a client-supplied timestamp.
WEB_APP_AUTH_MAX_AGE_SECONDS = 300
WEB_APP_AUTH_MAX_FUTURE_SKEW_SECONDS = 60
WEB_APP_NONCE_TTL_SECONDS = 900

# A trusted server-to-server completion attestation is short lived and signed
# with the integration secret. The Mini App client never produces or signs it.
WEB_APP_ATTESTATION_TTL_SECONDS = 300
WEB_APP_ATTESTATION_MAX_FUTURE_SKEW_SECONDS = 60
MAX_WEB_APP_ATTESTATION_LENGTH = 4096

# Bounds for advertiser-selected reaction sets and manual evidence captions.
MAX_ALLOWED_REACTIONS = 8
MAX_MANUAL_CAPTION_LENGTH = 500

# Manual evidence is reviewed while the attempt is still active. The attempt
# TTL is at most 24 hours, so review buttons must remain usable for that long;
# the review service still rejects an attempt that has already expired.
SUBMISSION_REVIEW_CALLBACK_SECONDS = 24 * 60 * 60
