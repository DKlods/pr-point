# Phase 7 — Advertiser Campaign Management: audit and implementation plan

## 1. Scope and invariants

Phase 7 adds advertiser campaign creation, funding, management, pause/resume,
cancellation/refund, statistics, localization, notifications, tests, and docs.
It does not add Stars integration, cheques, payment providers, withdrawals,
referral redesign, an admin dashboard, new verifiers, a production Mini App
frontend, a new queue/notification subsystem, or Phase 8 work.

The phase keeps the modular monolith, aiogram 3, SQLAlchemy 2 async,
PostgreSQL, Redis, Alembic, Babel, the existing outbox, and the existing
wallet/ledger/settlement architecture. PostgreSQL remains authoritative for
money and lifecycle state; Redis is never a financial source of truth.

## 2. Repository audit

### 2.1 What already exists

- `campaigns`, `tasks`, `campaign_countries`, `campaign_funding_operations`, and
  `campaign_refund_operations` already model the required campaign lifecycle,
  task types, verifier modes, budgets, fee snapshots, capacity, targeting, and
  funding/refund audit rows.
- `CampaignStatus` already contains `draft`, `validating`, `active`, `draining`,
  `paused`, `completed`, `rejected`, `cancelled`, and `expired`.
- `PauseReason` already contains owner/admin/bot/report/budget/cancellation
  reasons.
- `TaskType` already contains all seven supported types:
  `subscribe_channel`, `subscribe_group`, `view_post`, `reaction`,
  `bot_action`, `web_app`, and `premium_boost`.
- `SettlementService` already performs exactly-once settlement/release, updates
  task/campaign counters, moves a campaign to `draining`/`completed`, records
  referral rewards, and writes outbox notifications.
- `EarnService` already lists only active/eligible tasks, excludes drafts, checks
  capacity, escrow, owner, Premium, country, prior completion, and target type,
  and creates the attempt plus the gross reservation atomically.
- The outbox worker already retries notifications after commit; a delivery
  failure never rolls back financial work.
- Babel catalogs already cover the existing menu, Earn, status, and
  notification strings.

### 2.2 Gaps found

1. No application service creates a campaign or task from advertiser input.
2. No draft or final confirmation path exists; nothing funds campaign escrow.
3. No pause/resume/cancel/refund application service exists.
4. No advertiser list/detail/statistics query exists.
5. No advertiser bot screens, wizard FSM, or callbacks exist; `menu.advertise`
   is deliberately unavailable.
6. `SettlementService._release_locked()` always returns a released reservation
   to `campaign_escrow`. A cancelled campaign therefore needs an explicit
   refund/finalization step so released funds reach the owner exactly once.
7. Duplicate final confirmation has no persisted idempotency key.
8. Cancellation with active reservations needs a persisted "cancellation
   requested" marker so the campaign stays `draining` until reservations
   resolve.
9. No tests cover campaign funding, refunds, pause/resume, or the required
   races.

### 2.3 Reconciliation issue and resolution

The existing release path returns funds to campaign escrow. That is correct
while a campaign may still accept or settle work. For a cancellation-pending
campaign, released funds must then be refunded to the owner. Phase 7 adds a
small shared finance helper used by both the campaign service and the
settlement service:

- cancellation refunds only the current unreserved campaign-escrow balance;
- active attempt reservations stay untouched;
- the campaign stays `draining` while any active attempt exists;
- when the last reservation resolves, the helper refunds the newly unreserved
  balance once and closes the campaign as `cancelled`.

This preserves the existing settlement contract and avoids a second balance
model.

## 3. Safe-default decisions

- **Wizard input is gross cost per completion**, matching `PRODUCT_SPEC` 6.1
  and 6.2. The preview separately shows the performer reward
  (`gross - gross * fee_bps / 10000`) and never labels gross as reward.
- **Budget must be an exact multiple of gross cost.** This satisfies the
  existing `max_completions = budget_total / gross_cost_per_completion`
  constraint without stranding a remainder that can never be earned.
- **Fee policy snapshot:** 10% platform fee, 90% performer share, 10% referral
  rate funded from marketing budget/accrual by the existing settlement path.
- **Chat-id requirement:** channel, group, reaction, and Premium Boost targets
  require the numeric Telegram chat id that the bot already uses for membership
  and boost checks. A public `t.me` URL may be supplied alongside it. This is
  honest: the bot cannot safely invent a chat id from a username without a
  live Telegram lookup.
- **Web App automatic mode** is selectable only when the deployment has
  `WEB_APP_ENABLED`, a bot token, and an attestation secret. Otherwise the
  wizard offers manual screenshot review as an explicit choice; it never
  silently downgrades.
- **Reaction automatic mode** is selectable only when the deployment explicitly
  requests `message_reaction` updates. Otherwise the wizard offers manual review
  as an explicit choice; it never silently downgrades.
- **Premium Boost verification** always offers both choices explicitly:
  automatic (`getUserChatBoosts`, which requires the bot to be a chat
  administrator) and manual screenshot review (which needs an accessible target
  but no administrator rights). `verifier_mode_for` honors an explicit `manual`
  choice and rejects unsupported modes. If automatic is chosen but preflight
  reports the bot is not an administrator, the campaign is neither funded nor
  published and the advertiser is returned to the verification step to choose
  manual explicitly; the bot never silently downgrades.
- **Retention is Option A (informational only).** The requested period is stored
  and shown to performers, and both advertiser and performer copy state that the
  bot does not enforce it or hold a reservation for it. A multi-day hold remains
  a separate future phase.
- **Draft persistence:** a draft row is created in the same transaction as
  final confirmation. If funding fails, the transaction rolls back. The bot
  wizard keeps pre-confirmation values in FSM storage and does not reserve
  funds or publish a task.
- **Resume checks** are structural and financial (stored target, expiry,
  escrow, task state). A live Telegram permission re-check is not available in
  this environment and is documented as a limitation.

## 4. Implementation plan

1. Add two nullable campaign columns: `creation_key` for idempotent
   confirmation and `cancellation_requested_at` for cancellation-in-progress.
2. Add `application/campaign_finance.py` for refund/finalization helpers.
3. Add `application/campaigns.py` for preview, draft, funding, pause, resume,
   cancel, list, detail, and statistics.
4. Wire cancellation finalization into settlement release/settle paths.
5. Add localized advertiser screens, callbacks, FSM wizard, list/detail, and
   owner-only actions.
6. Add unit, integration, financial, concurrency, and regression tests.
7. Update `PROGRESS.md`, `docs/DECISIONS.md`, `docs/ECONOMY.md`,
   `docs/DATA_MODEL.md`, `docs/STATE_FLOWS.md`, `docs/SECURITY.md`, and
   `docs/TEST_PLAN.md`.

## 5. Required concurrency cases

- duplicate final confirmation;
- last-capacity attempt start;
- pause vs start;
- cancellation vs start;
- duplicate cancellation;
- settlement vs completion;
- duplicate/stale/forged advertiser callbacks.

## 6. Verification gates

`uv lock --check`, `uv sync --frozen --all-extras`, Ruff check/format, Babel
RU/EN compilation, Alembic upgrade/check, full pytest, and repeated
concurrency tests.

## 7. Correction pass (3 December 2026)

The first Phase 7 implementation was audited against the live requirement set
and corrected additively:

- **Statistics** now use a `CampaignStats` value object and expose total,
  completed, active, pending-review, failed, rejected, expired, and cancelled
  counts, remaining capacity, initial funded budget, unreserved escrow, active
  reservations, spent, and refunded. Rejected attempts are a distinct subset of
  failed attempts, and pending reviews count distinct attempts even when one
  attempt has several submissions.
- **Telegram preflight** was added in `application/target_preflight.py` and is
  enforced in `confirm_draft`/`create_and_fund` after the Telegram calls have
  completed but before the ledger transaction. The approval binds task type,
  chat id, public URL, verifier mode, chat type, and a short time window; the
  funding transaction revalidates it. A failed or missing preflight leaves the
  campaign as an unfunded draft.
- **Target validation** is task-type-specific: channel/group URLs must be public
  Telegram URLs, invite/credential/non-Telegram/short `/c/` forms are rejected,
  `view_post` keeps strict public-post rules, `bot_action` requires a public bot
  username, and Web App HTTPS origins are preserved.
- **Preview accuracy** now shows the actual target, title, instructions,
  verification method, per-completion fee, total fee, capacity, budget, reserve,
  countries, Premium flag, retention status, limitations, and a "not verified
  until preflight" note.
- **Verification choice** is an explicit wizard step for reaction, Web App, and
  Premium Boost, and `verifier_mode_for` fails closed with
  `verification_unavailable`/`invalid_verification_mode` instead of silently
  switching to manual. Premium Boost honors both automatic and manual choices.
- **Localization** adds the required RU/EN keys and replaces the previously
  garbled Russian pause-reason and extra-cost strings. Performer retention copy
  no longer implies enforcement.

Live Telegram target preflight (real channel/group admin checks, reaction
updates, and boost prerequisites) was not executed; unit tests use a fake
adapter and the real `getMe` call only proved token validity.
