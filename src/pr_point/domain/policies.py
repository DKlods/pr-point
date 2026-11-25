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

# Every inline callback carries an issue time. The bot uses these bounds for a
# cheap early rejection, and the application service re-checks them against the
# authoritative database clock before any financial or lifecycle mutation.
STALE_CALLBACK_SECONDS = 900
MAX_CALLBACK_FUTURE_SKEW_SECONDS = 60
