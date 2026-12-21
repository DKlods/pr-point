# PR Point — Decisions and Open Items (Phase 0)

**Status:** Draft for owner review — Phase 0 artifact  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)

> This file records engineering decisions and safe defaults for owner decisions that are not fully specified. Changing a decision requires an explicit update here; do not silently diverge in code.

---

## 1. Accepted engineering decisions

### ADR-001 — Python 3.14.10

**Decision:** Target Python **3.14.10** (latest 3.14 patch verified on 19 Nov 2026).  
**Why:** The canonical spec requires Python 3.14.x. 3.14.10 is the current patch and is supported by every pinned dependency. Python 3.15 exists but is outside the approved baseline.  
**Consequences:** Do not use 3.15-only syntax/features. Re-evaluate after owner approval.  
**Verification:** Import/live tests ran on `python:3.14.10-slim`.

### ADR-002 — aiogram 3.34.0 / Bot API 10.5

**Decision:** Pin aiogram **3.34.0**, which declares `__api_version__ = "10.5"`.  
**Why:** Phase 6 requires the current Bot API surface for reactions, boosts, and Mini App support. Verified by actual import (`3.34.0`, `10.5`) and a frozen lock/sync.  
**Consequences:** Use only Bot API 10.5 methods that exist. `get_me()` now returns `BotFullInfo`; the fields used by `app.py` remain compatible. `pydantic<2.15` is still required. Do not use aiogram 2.x patterns.  
**Fallback:** If a regression is found, pin the previous stable 3.x and re-run the capability tests; record the change.

### ADR-003 — PostgreSQL 18.7

**Decision:** Use PostgreSQL **18.7** (current stable minor at verification).  
**Why:** Current supported major, tested with asyncpg 0.32.0.  
**Consequences:** Production image pinned to `postgres:18.7` digest. Migrations tested on 18.7.

### ADR-004 — SQLAlchemy 2.1.9 async + asyncpg 0.32.0 + Alembic 1.20.1

**Decision:** Pin these exact versions.  
**Why:** SQLAlchemy 2.1.9 is current, asyncpg 0.32.0 supports Python 3.14, Alembic 1.20.1 supports SQLAlchemy 2.x.  
**Consequences:** Use SQLAlchemy 2.x async style; no `create_all()` in production. Test migrations on a clean DB in Phase 2.

### ADR-005 — Redis 8.10.3 server, redis-py 7.4.1 client

**Decision:** Server image `redis:8.10.3`; Python client `redis==7.4.1`.  
**Why:** aiogram's `redis` extra constrains `redis[hiredis]<8,>=6.2.0`. 7.4.1 is the newest 7.x client and was tested with aiogram `RedisStorage` against Redis 8.10.3.  
**Consequences:** Do not install `aiogram[redis]` (it would constrain Redis client <8 and may pull hiredis). Install aiogram core + redis 7.4.1.  
**Verification:** Live aiogram `RedisStorage` set/get state and data passed.  
**Alternative:** If a needed Redis 8 client feature appears, evaluate `redis==8.1.0` with an explicit compatibility test and record it.

### ADR-006 — pydantic 2.14.3 + pydantic-settings 2.16.3

**Decision:** Pin these versions.  
**Why:** aiogram 3.32.0 requires `pydantic>=2.7,<2.15`; 2.14.3 is the latest compatible. pydantic-settings 2.16.3 requires pydantic ≥2.7.  
**Consequences:** Do not upgrade pydantic past 2.14.x until aiogram raises its upper bound.

### ADR-007 — FastAPI 0.165.0 + uvicorn 0.54.0 (later phase)

**Decision:** Pin for the Web App/integration phase.  
**Why:** Current stable; supports Python 3.14; compatible with pydantic 2.14.3.  
**Consequences:** FastAPI 0.165.0 introduces `opentelemetry-api` as a dependency; accept it. Do not add a web dashboard in v1.

### ADR-008 — Babel 2.18.0

**Decision:** Pin Babel 2.18.0 for gettext extraction/compilation and locale formatting.  
**Why:** Current stable; aiogram I18n integrates with Babel; supports Python 3.14.

### ADR-009 — Test/quality tooling

**Decision:** pytest 9.2.0, pytest-asyncio 1.5.0, httpx 0.28.1, Ruff 0.17.5; mypy 2.4.1 optional.  
**Why:** Current stable, Python 3.14 compatible.  
**Consequences:** Use `pytest-asyncio` strict mode; use an injectable clock. Do not add Hypothesis unless a concrete property-test need justifies the dependency.

### ADR-010 — uv 0.13.9

**Decision:** Pin uv 0.13.9 for local/CI dependency management and `uv.lock`.  
**Why:** Current stable at verification.  
**Consequences:** CI uses `uv sync --frozen`; no pip-only installs in production.

### ADR-011 — Container image digests

**Decision:** Pin production images by digest, not floating tags:

| Image | Digest verified 19 Nov 2026 |
|---|---|
| `python:3.14.10-slim` | `sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f` |
| `postgres:18.7` | `sha256:2ea8630df176ad090ec92136dee850397c5af8781e4bcf2e4162593691c61bbc` |
| `redis:8.10.3` | `sha256:1f88291b4c57bdf249f02eb085a8669889b2d2954e91d4de5118a5da6b78dd53` |

**Why:** Reproducible builds; avoids silent tag drift.  
**Consequences:** Re-verify digests in Phase 1; update deliberately with a test run.

### ADR-012 — Long polling first, webhook later

**Decision:** Start with long polling on one bot instance; move to webhook only when HTTPS/throughput needs justify it.  
**Why:** Simpler local/dev and single-VPS operation; exactly one poller avoids lost updates.  
**Consequences:** Never run multiple polling receivers for one token. If webhook replicas are added, deduplicate `update_id` and make handlers idempotent.

### ADR-013 — BIGINT identity primary keys

**Decision:** Use `BIGINT GENERATED ALWAYS AS IDENTITY` for internal entity IDs; use opaque random codes for bearer-style public links.  
**Why:** Efficient joins/indexes; Telegram IDs are 64-bit; no sequential bearer secrets.  
**Consequences:** Do not expose numeric IDs as cheque/referral bearer secrets. Referral codes are opaque.

### ADR-014 — Escrow account per attempt

**Decision:** Create one `attempt_escrow` wallet account per attempt, not one shared task-level pool.  
**Why:** Makes reservation/settlement/release auditable and simple; avoids a second reservation subledger.  
**Consequences:** Higher account count; acceptable for v1. Index by owner. Close zero-balance accounts, never delete.

### ADR-015 — Materialized balance + immutable ledger + deferred trigger

**Decision:** Keep `wallet_accounts.balance` for locking/fast checks, with immutable `ledger_entries` as truth; enforce transaction sum zero with a deferred constraint trigger; reconcile nightly.  
**Why:** Row-level CHECK cannot enforce a cross-row sum; materialized balance simplifies locking.  
**Consequences:** Every balance update must be paired with entries in one transaction. Reconciliation drift is an incident.

### ADR-016 — Semantic message IDs

**Decision:** Use stable semantic keys as gettext `msgid` (e.g. `menu.earn`), with English and Russian translations in catalogs.  
**Why:** Changing copy does not break keys; language-neutral IDs; no hardcoded UI text.  
**Consequences:** Translators need context comments; Babel extraction uses literal keys. See `docs/LOCALIZATION.md`.

### ADR-017 — Locale cache in Redis, PostgreSQL truth

**Decision:** Cache `users.locale` in Redis; on miss read PostgreSQL; manual change updates DB then cache.  
**Why:** Avoid a DB read on every update; Redis loss is harmless.  
**Consequences:** Redis is not the source of truth. Cache failure must not fail the user action.

### ADR-018 — UTC display default

**Decision:** Store UTC; display UTC by default and label it. A user-selected timezone is a later feature.  
**Why:** Telegram does not provide a trustworthy timezone.  
**Consequences:** Some users may see an unfamiliar timezone; document it. Revisit after launch.

### ADR-019 — Screenshot retention 90 days

**Decision:** Purge screenshot file IDs/captions 90 days after final decision, unless an open dispute/support ticket requires retention. Keep financial metadata.  
**Why:** Balances privacy with dispute needs.  
**Consequences:** Must be disclosed in the privacy policy; purge job and audit. Owner may change.

### ADR-020 — Review escalation, no auto-approve

**Decision:** 24-hour review target; reminder at 24h; escalate to moderator/admin; never auto-approve solely because time elapsed.  
**Why:** Owner must not hold performer funds indefinitely, and time passing is not evidence.  
**Consequences:** Moderator queue and SLA required. Admin may approve/reject/close with reason.

### ADR-021 — Cheque expiry 30 days (global config in v1)

**Decision:** Default 30 days; global configurable; creator cannot choose per cheque in v1.  
**Why:** Safe default; avoids an extra wizard step; owner can expose choice later.  
**Consequences:** UI must state expiry clearly. Owner may request per-cheque choice.

### ADR-022 — Country list and cooldown

**Decision:** Support all ISO 3166-1 alpha-2 codes; default country-change cooldown 30 days.  
**Why:** Avoids an arbitrary incomplete list; cooldown reduces targeting abuse.  
**Consequences:** Country is user-declared, not verified. Owner may restrict the list.

### ADR-023 — Provisional levels

**Decision:** Five levels at 0/10/50/200/1,000 completed tasks, display-only in v1; no financial benefits.  
**Why:** Data-driven schema; avoids promising benefits before owner decides.  
**Consequences:** Names/thresholds/benefits are owner-configurable; localized by message key.

### ADR-024 — Equal referral rates by default

**Decision:** Standard and Premium referral rates both 10%, stored separately; carry buckets per rate.  
**Why:** Spec default; schema ready for different future rates.  
**Consequences:** Do not silently change rates; snapshot `rate_bps` on rewards.

### ADR-025 — Gross-cost pricing, no creator surcharge

**Decision:** The entered per-completion amount is gross advertiser cost; performer gets gross minus fee. No additional creator surcharge in v1.  
**Why:** Canonical baseline; simpler preview.  
**Consequences:** If the owner wants a surcharge, it requires a new pricing model and UI.

### ADR-026 — Retention limited to channel/group/reaction

**Decision:** Offer retention for `subscribe_channel`, `subscribe_group`, and `reaction`; default off; 1–30 days.  
**Why:** These are the types with a plausible re-check API. View/bot_action/Web App/boost retention is not reliably checkable.  
**Consequences:** If a condition cannot be checked, declare manual or do not offer it.

### ADR-027 — Stars refund is a reserved saga

**Decision:** Automatic refund only after the refundable Points are reserved in `refund_escrow` and committed; the Telegram call happens outside the transaction. Confirm → compensate; definitive reject → release; unknown outcome → `reconciling` and `getStarTransactions`. Insufficient/partially spent balances go to `support_review`. Never create a negative user balance.  
**Why:** Financial integrity, fraud resistance, and avoidance of a race between spending and an external refund.  
**Consequences:** More states (`refund_pending`, `reconciling`), a reconciliation worker, and no blind retries; some refunds require manual support.

### ADR-028 — Bot-first admin panel

**Decision:** v1 admin control plane is a protected Telegram panel; architecture leaves room for a web admin later.  
**Why:** Canonical baseline; faster to ship; fewer attack surfaces.  
**Consequences:** Admin UX is constrained by Telegram; large tables/statistics may need a later web view.

### ADR-029 — Our Projects directory is data-driven and empty

**Decision:** Data-driven settings/links; no hardcoded partner bots; empty by default.  
**Why:** Avoid code changes per link; owner controls content.

### ADR-030 — No third-party bot-token input in ОП

**Decision:** Do not implement a generic "paste your bot token" field until the owner defines protocol, scopes, authentication, revocation, and security model.  
**Why:** A token field is a credential-theft and abuse risk with no defined integration.  
**Consequences:** ОП uses only PR Point bot admin rights and `getChatMember` in v1.

### ADR-031 — Outbox retention

**Decision:** Purge `sent` after 90 days, `dead` after 180 days; never purge unsent financial notifications without an audit decision.  
**Why:** Operational hygiene with auditability.

### ADR-032 — Anonymization, not hard delete

**Decision:** Anonymize users when privacy requires it; retain pseudonymous financial/audit records. Block anonymization until balances/active records/disputes are resolved.  
**Why:** Accounting/fraud/legal retention; avoids broken FKs.  
**Consequences:** Legal review required; exact fields to retain/hash must be approved.

### ADR-033 — Default rate limits

**Decision:** Use the limits in `docs/SECURITY.md` (callbacks 60/min, cheque claims 5/min + 20/hour, campaign creation 5/hour, etc.), configurable.  
**Why:** Concrete starting point; prevents trivial abuse.  
**Consequences:** Tune after launch metrics; Redis outage fails closed for sensitive actions.

### ADR-034 — Web App freshness and replay

**Decision:** `auth_date` max age 5 minutes with 60 seconds of permitted future skew; nonce single-use TTL 15 minutes. The nonce is random, bound to one attempt, stored in `task_attempts.verifier_payload.web_app`, compared in constant time, and marked used before settlement. A settled attempt returns its existing completion.  
**Why:** Limits stolen/replayed `initData` without adding a parallel replay table that could drift from the attempt state. The attempt row is already the financial unit of record.  
**Consequences:** Clock skew is handled against the PostgreSQL clock; a user may need to reopen the Mini App if stale. A valid `initData` proves identity and payload integrity, not an arbitrary business action, so the verifier result records `business_action_attested=false`. Automatic Web App confirmation requires a live integrator endpoint; without one, `WEB_APP_ENABLED` stays `false`.

### ADR-035 — Explicit referral accounts; no negative treasury

**Decision:** Replace `platform_treasury` with `platform_fee_revenue`, `marketing_budget`, `referral_payable`, `referral_expense`, and `platform_adjustment`. A referral is paid from `marketing_budget` when funded; otherwise it is accrued as a non-spendable `referral_payable` against `referral_expense`, and settled later with a separate balanced transaction. No account except audited clearing accounts may go negative.  
**Why:** A generic negative treasury hides an unfunded obligation and effectively finances rewards from nothing. Explicit accounts make the liability, the funding decision, and the expense visible and reconcilable. The 10% referral policy is unchanged.  
**Consequences:** Admin metrics and alerts for `marketing_budget` and `referral_payable`; funding is an explicit audited operation; referrals may be delayed but are never silently skipped.

### ADR-036 — Fee policy snapshot includes rounding version

**Decision:** Snapshot `fee_rate_bps`, performer share, waiver policy, and a `rounding_version` in `fee_policy_snapshot`; snapshot effective rate/waiver on each completion.  
**Why:** Future changes must not rewrite history; audits can reproduce calculations.

### ADR-037 — No generic idempotency table

**Decision:** Use domain unique constraints plus `ledger_transactions.idempotency_key`; do not add a generic key-value idempotency table in v1.  
**Why:** Each operation has a natural unique key; fewer moving parts.  
**Consequences:** Every new financial operation must define its key and unique constraint.

### ADR-038 — Update dedupe is best effort; domain idempotency is primary

**Decision:** Use `processed_updates(source, update_id)` for short-term duplicate delivery only, purge after 30 days, and rely on domain idempotency for money.  
**Why:** Telegram may reset `update_id` after a long gap; a crash between dedupe insert and business commit can lose work if dedupe is treated as authoritative.  
**Consequences:** Handlers must be idempotent even if the update guard is bypassed. No ledger row, claim, settlement, or refund references `update_id`.

### ADR-039 — Scheduler inside worker with advisory lock

**Decision:** Run periodic scheduling inside `worker` in v1, guarded by a PostgreSQL advisory lock so only one scheduler is active.  
**Why:** Simpler deployment; avoids a fourth process.  
**Consequences:** If worker scales horizontally, the lock prevents duplicate schedules; jobs still idempotent.

### ADR-040 — One manual task per campaign; auto campaigns many

**Decision:** Enforce one manual task per campaign via partial unique index; auto campaigns may create one task per post.  
**Why:** Matches the product model and prevents accidental duplicate manual tasks.

### ADR-041 — Capacity derived from budget

**Decision:** `max_completions = floor(budget_total / gross_cost_per_completion)`; budget increases recalculate capacity. Escrow is the hard limit.  
**Why:** Avoids mismatched budget/capacity; remainder refunded.

### ADR-042 — Accounts are closed, never deleted

**Decision:** Set `wallet_accounts.status='closed'` only after zero balance and no pending entries; never delete accounts with ledger entries.  
**Why:** Auditability and FK integrity.

### ADR-043 — Audit retention at least 1 year

**Decision:** Retain admin audit logs at least 1 year; longer for financial actions.  
**Why:** Investigation and accountability.  
**Consequences:** Privacy policy and storage planning.

### ADR-044 — Least-privilege database roles

**Decision:** Separate migration, app, and read-only analytics roles; app is not superuser.  
**Why:** Limits blast radius and accidental DDL.

### ADR-045 — Injectable clock

**Decision:** All time-dependent business logic uses a `Clock` port; tests advance time.  
**Why:** Deterministic timer/expiry/waiver tests without sleeps.

### ADR-046 — No Hypothesis in the initial stack

**Decision:** Use deterministic randomized tests with fixed seeds; add Hypothesis only if a concrete property-test need is approved.  
**Why:** Keep the dependency surface small; property tests can be added later.

### ADR-047 — API authentication

**Decision:** Web App uses Telegram `initData`; integrations use scoped hashed keys plus timestamp/nonce/signature; admin API (future) uses a separate authenticated mechanism.  
**Why:** Different trust models; no shared static token across surfaces.

### ADR-048 — Country-change cooldown 30 days

**Decision:** Default 30 days; configurable.  
**Why:** Reduces targeting abuse.  
**Consequences:** User copy must explain the cooldown; owner may change.

### ADR-049 — Cheque code encryption

**Decision:** Store keyed lookup hash + AES-GCM ciphertext; decrypt only for the creator's own cheque screen.  
**Why:** Allows re-display of the link without storing plaintext; protects bearer codes.  
**Consequences:** Key versioning/rotation; no logging.

### ADR-050 — Fee floors to zero at small gross amounts

**Decision:** Use `floor(G * fee_bps / 10000)`; at G<10 with 10% fee, fee is zero and performer receives full G.  
**Why:** Canonical rule; guarantees positive payout.  
**Consequences:** Platform may earn no fee on tiny tasks; document.

### ADR-051 — Campaign `draining` before completion

**Decision:** Add an explicit `draining` status. No new attempts are accepted, but outstanding attempts settle/release; `completed` is allowed only when no reservation remains.  
**Why:** A campaign can hit its target while valid attempts are still running; marking it `completed` then would contradict the escrow and completion records.  
**Consequences:** One extra status, a `draining_started_at` field, and a completion guard checked inside the transaction and by reconciliation. Automatic `draining → active` recovery is allowed only when the trigger was not a human pause/cancel.

### ADR-052 — Reserve budget on explicit Start only

**Decision:** Opening a task card reserves nothing. An explicit Start/Continue creates the attempt and reserves the gross cost in one transaction, with a campaign row lock and a fee-policy snapshot.  
**Why:** Prevent accidental reservations, overselling the last slot, and retroactive price changes.  
**Consequences:** Every verifier uses the same reserve/settle/release contract; viewing and starting are separate UX states.

### ADR-053 — Operation rows for funding/refund keys

**Decision:** `campaign_funding_operations`, `campaign_refund_operations`, `star_refund_operations`, and `admin_operations` hold server-generated UUIDs used in idempotency keys. Sequence numbers remain display-only.  
**Why:** A retry must reuse its original key, while a genuinely new funding/refund must get a new one. A counter alone cannot distinguish the two, and a timestamp is not stable.  
**Consequences:** One extra insert before confirmation; the key survives UI retries and worker restarts.

### ADR-054 — Ledger validates transaction shape at commit

**Decision:** `draft → posted`, deferred triggers on both `ledger_transactions` and `ledger_entries`, minimum two non-zero entries, zero sum, one currency, immutable posted rows.  
**Why:** An entry-level trigger cannot detect a transaction with no entries; application checks can be bypassed.  
**Consequences:** Posting code must insert entries before setting `posted`; negative tests are mandatory in Phase 2.

### ADR-055 — Attempt/completion cardinality is 0..1

**Decision:** `task_completions.attempt_id` is `NOT NULL UNIQUE`; an attempt may end without a completion. Reversal is a status plus a compensating transaction.  
**Why:** Forcing a completion row for a failed/expired attempt would corrupt counts and audit.  
**Consequences:** Reporting must count attempts and completions separately.

### ADR-056 — Retention range 1–30 days in v1

**Decision:** One canonical range (1–30 days) in the UI, domain validation, database check, diagrams, tests, and docs.  
**Why:** Remove the previous 1–365 inconsistency; longer periods need an explicit policy decision about evidence, refunds, and abuse.  
**Consequences:** A future increase requires an owner decision and a migration, not a silent UI change.

### ADR-057 — Private invite links encrypted and masked

**Decision:** Store AES-GCM ciphertext plus a keyed fingerprint; reveal only to the owner/admin with an audit; mask in UI; never log; provide replacement/revocation.  
**Why:** Invite links are bearer secrets; a log or support export leak grants channel access.  
**Consequences:** A dedicated key with rotation; an admin reveal action; an incident procedure for leaks.

### ADR-058 — The whole approved schema ships in one initial migration

**Decision:** Phase 2 creates all 38 tables from the `DATA_MODEL.md` catalogue in a single initial Alembic revision, in the documented order, rather than only the wallet/ledger subset.  
**Why:** The catalogue is already approved and internally consistent; partial schemas would force cross-table migrations and re-review in almost every later phase.  
**Consequences:** One large migration to review now, but later phases add only additive revisions. Tables without behaviour yet are unreachable from handlers until their phase ships.

### ADR-059 — Native enum types are created once and never re-created per column

**Decision:** The initial migration issues explicit `CREATE TYPE` statements for every native enum; ORM columns use `postgresql.ENUM(..., create_type=False)`.  
**Why:** SQLAlchemy otherwise emits duplicate `CREATE TYPE` attempts during table creation and fails.  
**Consequences:** New enum values require explicit `ALTER TYPE ... ADD VALUE` revisions; autogenerate cannot manage enum value changes.

### ADR-060 — Balance sign rules live in the database and in the service

**Decision:** A `signed_balance_rule` check constraint enforces non-negative `user_available`, campaign/attempt/cheque/refund escrow, `platform_fee_revenue`, `marketing_budget`, and `referral_payable`; `referral_expense <= 0`; `platform_adjustment` and `payment_clearing` are unrestricted. The ledger service pre-checks the same rule under row locks.  
**Why:** The database is the last line of defence, the service supplies a clean domain error instead of a raw constraint violation.  
**Consequences:** A balance-changing migration must update both definitions; direct SQL that would create a negative spendable balance fails at commit.

### ADR-061 — Idempotency conflicts compare the stored entry plan

**Decision:** Posting inserts the transaction with `ON CONFLICT DO NOTHING` on `idempotency_key`; an existing key returns the stored transaction only when its operation type, reference, and sorted `(account_id, amount)` plan match, otherwise `IdempotencyConflictError`.  
**Why:** A silent "return existing" would hide a bug where the same key is reused for a different financial intent; a raise would break legitimate retries.  
**Consequences:** Callers must build keys from persisted operation IDs (ADR-053); the duplicate path costs one extra read but never posts twice.

### ADR-062 — Posting services never commit

**Decision:** `WalletLedgerService`, `ReferralService`, and future financial services mutate the session only; `UnitOfWork` owns commit and rollback, and deferred ledger triggers therefore validate the entire unit at commit.  
**Why:** A service-level commit would let a caller persist half of a multi-step financial operation and would fire shape triggers before the caller finishes.  
**Consequences:** Every caller must use a unit of work; tests assert rollback on injected failures.

### ADR-063 — `campaign_status_events` is deferred

**Decision:** `DATA_MODEL.md` and `STATE_FLOWS.md` mention a `campaign_status_events` audit trail, but the table catalogue does not define it. Phase 2 does not create it.  
**Why:** Inventing columns for an unspecified table would silently diverge from the approved model.  
**Consequences:** Campaign status auditing stays in `admin_audit_logs` for now; a dedicated table needs a schema decision and an additive migration before advertiser history screens ship. Automatic lifecycle transitions are recorded in structured logs only and are **not** persisted as separate audit rows.

### ADR-064 — Fee waiver is resolved at settlement, not at attempt creation

**Decision:** The attempt snapshots the campaign's base fee policy (`fee_rate_bps`, performer share, rounding version, waiver policy). Waiver eligibility is evaluated only inside the settlement transaction, against `settled_at` and the user's active `fee_waivers` rows. The completion stores the applied `fee_rate_bps`, at most one effective `fee_waiver_id`, `platform_fee`, and `performer_reward`. With overlapping waiver rows the stored reference is the earliest `ends_at`, then the lowest `id`.  
**Why:** A waiver is a time-based entitlement, so deciding at attempt creation would either lock a waiver for an attempt that never settles or silently deny a waiver granted while the task was in progress. Storing the result on the completion keeps history reproducible without recalculation.  
**Consequences:** Settlement code must read waivers under the same transaction that posts the fee. A default waiver is a window and may cover several settlements; it is not a single-use token, and "consumed twice" means the same completion/fee decision recorded twice, which `UNIQUE(attempt_id)` and the `task_attempt_settlement:{attempt_id}` key prevent. A future capped entitlement requires an explicit counter and migration.

### ADR-065 — Registration only on `/start`; deep links are parsed, never executed

**Decision:** No middleware creates users. `/start` calls one registration service that inserts by `telegram_id` with `ON CONFLICT DO NOTHING`, refreshes profile fields on later starts, writes locale only on first registration, and binds a `ref_<code>` payload only then. A `cheque_<code>` payload is recognized but not claimed. Inline callback data contains only a screen ID, the owner's Telegram ID, and an issue timestamp; handlers load the account from the authenticated update and reject foreign or older-than-15-minute callbacks.  
**Why:** Creating rows on arbitrary updates makes a random message look like consent, loses the one-time deep-link context, and lets duplicate deliveries race. Executing referral payouts or cheque claims in Phase 3 would ship financial flows before their controls. Callback ownership/staleness checks prevent a forwarded or replayed button from opening another user's screen or triggering an old action.  
**Consequences:** Every handler except `/start` must tolerate `user is None` and ask for `/start`. The referral binding is a single nullable FK; rewards remain a later settlement concern. Callback screens need a re-issue path after 15 minutes. Locale reads hit PostgreSQL on every update until the planned Redis cache exists.

### ADR-066 — Attempt escrow owner IDs are reserved before the attempt insert

**Decision:** `task_attempts.id` is `GENERATED ALWAYS`. To create the per-attempt escrow account in the same transaction as the attempt, the service reserves the next sequence value, creates the escrow account with that temporary owner ID, inserts the attempt, then replaces the escrow owner with the real attempt ID before any posting.  
**Why:** The approved schema requires `wallet_accounts.owner_id` to be non-negative and to match the attempt owner type. Creating a wallet account with a random or reused owner could collide with another attempt's escrow or violate ownership integrity.  
**Consequences:** Sequence values may have gaps when a Start transaction rolls back; gaps carry no financial meaning. The transaction, not the sequence, remains authoritative for whether an attempt/escrow exists.

### ADR-067 — Temporary Telegram failures never pause, release, or reward

**Decision:** Verification failures are classified by method and Bot API message. `429`, network errors, and 5xx are temporary: the attempt stays open, `verifier_payload.last_check` records the failure, and the user is asked to retry. Only confirmed access loss (`chat_not_found`, `bot_removed`, explicit rights failure) pauses campaigns/tasks. Only a permanent verifier failure or expiry releases the reservation.  
**Why:** Conflating a transient Telegram outage with permission loss would pause healthy campaigns and release funded reservations; treating it as success would pay for unverified work. The specification forbids both.  
**Consequences:** A temporary outage can delay a completion until the operator/user retries or the attempt expires. No attempt is punished for a failure outside the user's control. A generic 400/403 is not assumed to mean permission loss.

### ADR-068 — Earn traffic uses configurable Redis fixed windows that fail closed

**Decision:** Start, Check/verification, report, hide, and callback actions call a Redis fixed-window limiter whose limits and windows are settings. Missing or failed Redis returns `unavailable` and the action is refused with a retry message. PostgreSQL still owns all financial and task state.  
**Why:** Telegram updates and user taps are bursty and untrusted; a dedicated limiter protects both Telegram API quota and the database. Failing open would let an outage amplify uncontrolled Telegram traffic.  
**Consequences:** A Redis outage temporarily blocks these Earn actions even though financial invariants remain intact. Limits are per scope and subject; tests can inject `DisabledRateLimiter` explicitly. No scattered hardcoded limits are allowed.

### ADR-069 — Active attempts remain listed; completed and hidden tasks do not

**Decision:** The Earn catalogue excludes tasks the user completed or hid, but includes a task with the user's active attempt, marked with `existing_attempt_id` and a Check button. Viewing it does not reserve.  
**Why:** Hiding an in-progress attempt's card would strand a reservation until expiry and make Check unreachable. Showing completed tasks would invite a second reward that the database correctly rejects.  
**Consequences:** Listing eligibility and attempt-state rendering must be computed together. A hidden task is excluded even if an old attempt exists; the expiry worker still closes that attempt and releases its reservation.

### ADR-070 — Private invite links are never exposed or generated in Phase 4

**Decision:** Target URLs are rendered only when they are public `http(s)` URLs and are not `/+…`, `/joinchat/…`, or invite-query links. Phase 4 does not call `createChatInviteLink`, does not log full links, and does not add a private-invite management flow.  
**Why:** Invite links are secrets; leaking one grants chat access. Generating links inside task delivery would also create an unbounded, unrevocable credential flow before the owner/admin controls exist.  
**Consequences:** A private target without a public username shows no Open button in this phase and is effectively not usable as an Earn target until a later approved private-link flow exists.

### ADR-071 — `view_post` is a persisted timed confirmation, not a reading receipt

**Decision:** Store `confirm_after` on the attempt and treat `started_at` + PostgreSQL `clock_timestamp()` as the only timer source. Every delay must be an integer in the 1–300 second range (default 10); an invalid task or deployment value is rejected before creating an attempt or moving funds. The dedicated confirmation callback carries an attempt-bound HMAC token, page, and issue time; the service derives the user from the authenticated update, verifies the token over the attempt, user, stored nonce, and issue time with `hmac.compare_digest()`, and checks active status, expiry, reservation, and `clock_timestamp() >= confirm_after`. A missing `confirm_after` fails closed with `view_gate_missing`. Settlement re-checks the gate and reuses the Phase 4 exactly-once settlement path. No handler sleeps and no client timestamp is trusted. An early press preserves the attempt and shows the remaining whole seconds; expiry uses the existing exactly-once release path.
**Why:** Telegram has no trustworthy read signal. A persisted server timer plus authenticated explicit confirmation is honest, restart-safe, and cannot be gamed by a client clock, an edited callback, or a duplicated tap. Reusing settlement avoids a second money system.
**Consequences:** The user-facing and advertiser-facing copy must always say "timed confirmation", never "verified view". Callback payloads add a `vc` prefix, omit the owner to stay under Telegram's 64-byte limit, and remain short-lived. The attempt stays in `started`; there is no client-driven `waiting` transition. `VIEW_CONFIRM_SECRET` must be configured in production and missing values fail closed.

### ADR-072 — View-post retention is displayed but not enforced in Phase 5

**Decision:** Show an advertiser-requested retention period on a `view_post` card, explicitly labelled as information only, and settle after the timed confirmation. Do not create `retention_until`, do not hold the reservation, and do not claim that the bot checks retention.
**Why:** Retention re-checking is not reliable for views, and implementing an unverified hold would either strand funds or make a false promise. The technical specification requires honest disclosure of unsupported conditions.
**Consequences:** The multi-day retention hold remains a later capability for task types with a verifiable re-check. Cards must not imply enforcement.

### ADR-073 — Hide is blocked while an active attempt exists

**Decision:** `hide_task` refuses to hide a task for a user who has an active attempt and raises `hide_blocked_active`. After the attempt settles, fails, or expires, hide remains idempotent and changes no money.
**Why:** The task card is the only route to the confirmation action. Hiding it during a funded attempt would strand the reservation and leave the user without a visible way to finish or observe expiry.
**Consequences:** A user cannot dismiss a task mid-attempt; the localized message explains the active attempt. The existing list already keeps active attempts visible, so this guard is consistent with that rule.

### ADR-074 — View-post confirmation is HMAC-authenticated and fails closed

**Decision:** `VIEW_CONFIRM_SECRET` (at least 32 characters, required in production) signs a truncated HMAC-SHA256 token over `view_confirm:v1:<attempt_id>:<user_id>:<nonce>:<issued>`. The `vc` payload is `attempt_id`, 16-hex token, page, and issued time; ownership comes from the authenticated update, not the payload. The service checks ownership before the HMAC, compares tokens in constant time, and binds the issue time so edits and replays fail. Callback freshness is an application-layer invariant: after authenticating the token, `ViewPostService.confirm()` compares `issued` with the authoritative PostgreSQL `clock_timestamp()` and accepts only `-60 <= now - issued <= 900` seconds. The bot's `is_valid_view_confirm()` remains a cheap early rejection but is not the boundary. The confirmation keyboard derives its `issued` value from the database clock too, so generation and validation share one time source. A missing secret rejects Start and confirmation. Settlement of a `VIEW_POST` attempt with `confirm_after IS NULL` raises `view_gate_missing` before any completion, reward, fee, referral, ledger, or release mutation; the reservation remains for a separate valid release.
**Why:** The previous nonce truncation was not authentication: a nonce-derived prefix could be recomputed by anyone who saw the nonce, and the payload carried the owner. Cryptographic binding makes a copied or edited callback useless for another attempt, user, or issue time. A handler-only freshness check based on the host clock leaves direct service callers and clock-skewed hosts unprotected, so the same window is re-checked where money is actually moved.
**Consequences:** Callback rotation requires the same server secret for the lifetime of a displayed button; the 900-second freshness window bounds that lifetime. Stale, excessively future-dated, modified, or expired callbacks raise `view_callback_stale` before any status, settlement, or release branch, so they cannot even produce a duplicate or expired result. A missing secret makes view-post tasks non-startable by design. The attempt schema is unchanged; `confirm_after` remains nullable for other task types and is treated as corrupt for `VIEW_POST`. No production caller may pass a `now` override; `DatabaseClock` uses `clock_timestamp()`.

### ADR-075 — Phase 6 automatic modes are capability-gated, never silently downgraded

**Decision:** Each Phase 6 task declares `verifier_mode` explicitly. Automatic mode is listed and startable only when the deployment capability exists: `message_reaction` in `TELEGRAM_ALLOWED_UPDATES` for reactions, `WEB_APP_ENABLED` plus a configured bot token and `WEB_APP_ATTESTATION_SECRET` for automatic Web Apps, and live bot-admin status for boost checks. If the capability is missing, the automatic task is hidden and preflight rejects it. Manual mode is a separate declared mode and is never selected implicitly.
**Why:** A silent downgrade would charge the advertiser for a different verification method than the one promised and would make the UI claim automation that cannot happen.  
**Consequences:** Some tasks may be absent from the catalogue until the deployment is configured correctly. The error is localized and actionable. Invalid JSON configuration is rejected by preflight rather than filtered out of the catalogue query, because JSONB validation happens in Python.

### ADR-076 — Reaction verification requires a personal, fresh, ordered update

**Decision:** Accept only `MessageReactionUpdated` events with a real `user`, a non-empty `new_reaction` containing an allowed reaction, a usable event `date`, and a positive `Update.update_id`. Reject anonymous `actor_chat` updates, aggregate `message_reaction_count` updates, removals, unknown reactions, and mismatches. Resolve the target message from `target_message_id` or a public post URL. Before crediting, row-lock the active attempt and require the event's Telegram second to be at or after the attempt's persisted `started_at` second. Telegram reports whole seconds, so the same-second window is accepted explicitly; a naive, missing, or non-datetime timestamp fails closed. Record a bounded per-attempt watermark (`last_update_id`, `last_event_at`, `last_outcome`) in `verifier_payload` for matched, removed, and mismatched events before returning. An event with a lower or equal `update_id` than the stored watermark can never settle. Settle only through the shared idempotent settlement service.

**Why:** Aggregate and anonymous updates do not identify a performer, and `old_reaction` is not proof that the reaction is still present. A reaction that predates Start cannot prove the task action, and Telegram can deliver duplicates or older updates after a newer removal. The watermark makes that ordering durable without adding a second financial mechanism or a new table.

**Consequences:** Reaction tasks cannot complete from a client-side "check" button. A reaction in the same wall-clock second as Start is accepted by documented policy; the residual ambiguity is bounded to one second and further constrained by `update_id`. If personal updates are unavailable, the task must be manual.

### ADR-077 — `bot_action` is manual-only in Phase 6

**Decision:** Implement only screenshot evidence and owner/moderator review. Do not accept a third-party bot token, read private chat history, treat a link click or bot launch as proof, or invent a destination integration.  
**Why:** The Bot API cannot observe another bot's private chat or button presses without that bot's authenticated cooperation. Claiming otherwise would be dishonest and unverifiable.  
**Consequences:** Automatic bot-action tasks are rejected as unsupported. A future integration must add a documented, authenticated server-to-server callback with scoped secrets.

### ADR-078 — Automatic Web App confirmation requires a trusted action attestation

**Decision:** Implement `WebAppService` with documented HMAC validation, constant-time comparison, PostgreSQL-clock `auth_date` bounds, user/attempt/task/nonce/TTL/replay checks, and single-use nonce consumption. Default `WEB_APP_ENABLED=false`. Treat valid `initData` as identity/integrity only, never as proof of a business action. Automatic settlement additionally requires an HMAC-SHA256 attestation from a server-side integrator, signed with `WEB_APP_ATTESTATION_SECRET` and bound to the attempt, task, Telegram user, nonce, `completed` result, issue/expiry window, and a unique event id. Verify it against the PostgreSQL clock before consuming the nonce or entering any settlement/release branch. Expiry is inclusive: a token is rejected when the current PostgreSQL second equals `expires_at`. Do not deploy a Mini App or an HTTP completion endpoint in Phase 6.

**Why:** A signed `initData` proves who opened the Mini App and that the payload was not modified. It does not prove that the external business action occurred. The client can forward an attestation but cannot mint one without the server secret. Without a trusted integrator and secret, automatic settlement would be a false claim.

**Consequences:** Automatic Web App tasks are hidden and rejected by preflight unless `WEB_APP_ENABLED=true`, a bot token is configured, and `WEB_APP_ATTESTATION_SECRET` is present. Manual Web App tasks remain available and use screenshot review. The verifier result records `business_action_attested=true` only after a valid attestation; replayed settled attempts also require it. A missing, malformed, expired, future-dated, over-long-TTL, tampered, or context-mismatched attestation fails closed without consuming the nonce or posting ledger entries.

### ADR-079 — Premium Boost separates eligibility from proof

**Decision:** Use `users.is_premium` only as an eligibility filter. Call `getUserChatBoosts(chat_id, user_id)` only for automatic tasks after confirming the bot is an administrator. A positive boost settles; an empty result keeps the attempt open; permission, missing-chat, rate-limit, network, server, and unknown errors never settle and never downgrade to manual. Manual mode never calls the API.  
**Why:** Premium status says nothing about whether the user boosted this channel. Conflating the two would pay for an unrelated subscription. Fail-closed error mapping prevents an API outage from becoming a free completion.  
**Consequences:** A user may need to retry after boosting. A permission loss is surfaced honestly instead of being mistaken for "no boost".

### ADR-080 — Manual evidence holds the reservation until review

**Decision:** Store screenshot/document evidence as `task_submissions` with `pending_review`, keep the attempt in `submitted`, and hold the reservation. Insert a `notification_outbox` row in the same transaction, addressed to the campaign owner, with localized submission/task/performer context, the actual Telegram photo/document reference, and approve/reject controls. The existing worker delivers and retries it; never put the Telegram file reference in captions, messages, or logs. On media delivery failure, log the submission id and error type and fail the delivery so the same notification stays in the outbox retry/dead-letter path; never send a text-only prompt with Approve/Reject controls, and never mark the media notification delivered without the evidence. A missing or invalid file reference fails closed the same way. Allow only the campaign owner, admin, or moderator to approve or reject. Approval settles once and links `task_completions.submission_id`; rejection requires a reason code and releases once. Duplicate review returns the stored terminal status.

**Why:** The reservation is the advertiser's funded commitment and must not be released or paid before the declared reviewer decides. Linking the completion to the reviewed submission preserves an audit trail, and sending the evidence itself lets the reviewer make an informed decision without a separate lookup.

**Consequences:** A pending review can hold budget until the attempt expires or a reviewer acts. Review callbacks use a 24-hour freshness window (the maximum attempt TTL) rather than the 15-minute navigation window, so a reviewer can act after seeing the notification; the service still rejects expired attempts and unauthorized reviewers. `needs_resubmission`, automatic escalation, and a full moderator queue remain later work.

### ADR-081 — Wizard uses gross cost per completion and an exact-multiple budget

**Decision:** The advertiser enters the gross cost per completion (1–1,000 Points) and the total budget (up to 1,000,000 Points). The budget must be an exact multiple of the gross cost. The preview shows the gross cost, the performer reward (`gross − 10%`), the platform fee, the expected completions, and the total reserve separately. Capacity is `budget_total / gross_cost_per_completion`.

**Why:** The existing schema and economy define `gross_cost_per_completion` as the advertiser's cost and `max_completions` as the budget divided by it. Letting the advertiser enter a "reward" would silently change the fee base. An exact-multiple budget prevents a stranded remainder that can never be earned and keeps the database capacity check exact.

**Consequences:** Advertisers cannot submit a budget with a remainder; the wizard explains the constraint. A future "top up" feature must add budget in whole gross-cost units.

### ADR-082 — Campaign drafts are private and funded only at final confirmation

**Decision:** The wizard keeps every pre-confirmation value in FSM storage. Final confirmation creates the campaign and task, funds campaign escrow, and activates the task in one transaction. A draft row created before funding is never listed to performers and never reserves money. If the balance is insufficient, the whole transaction rolls back.

**Why:** Funding before the advertiser sees the final cost preview would let an abandoned wizard lock money. Keeping the draft private preserves the rule that only active, funded campaigns are performer-visible.

**Consequences:** A lost FSM state loses the unfinished draft; this is acceptable because nothing was funded. The service also supports an explicit `create_draft`/`confirm_draft` split for future resumable drafts, but the bot uses the atomic `create_and_fund` path.

### ADR-083 — Cancellation refunds unreserved escrow and drains active reservations

**Decision:** Cancellation locks active attempts, then tasks, then the campaign (the same order as settlement), stops new attempts by cancelling the tasks, and refunds the current unreserved campaign-escrow balance exactly once. Active attempt reservations are preserved. If any active attempt remains, the campaign becomes `draining` with `cancellation_requested_at` and `pause_detail="cancellation_pending"`; when the last reservation settles or releases, the shared finance helper refunds the newly unreserved balance once and closes the campaign as `cancelled`. A campaign with no active attempts closes immediately.

**Why:** Releasing a reservation returns money to campaign escrow, not to the owner. Refunding before settlement would strand or double-pay the reserved part. A persisted cancellation marker lets settlement finish normally while guaranteeing a single final refund.

**Consequences:** A cancelled campaign can stay in `draining` until its last attempt resolves. The refund ledger row is the audit record; a zero escrow balance creates no row. The worker also sweeps cancellation-pending campaigns that have no remaining holds.

### ADR-084 — Confirmation idempotency and advertiser callback protection

**Decision:** Each wizard run generates a random `creation_key` stored on the campaign with a unique constraint. A repeated final confirmation with the same key returns the same campaign and never posts a second funding operation. Advertiser and wizard callbacks carry the authenticated Telegram id and an issue time; handlers reject foreign owners and stale callbacks before any service call. Pause, resume, and cancel are idempotent in the service.

**Why:** Telegram can deliver the same callback more than once, and a user can tap Confirm twice. A persisted key is the only reliable guard across processes and retries. Ownership and freshness checks stop forged or replayed callbacks from mutating another advertiser's campaign.

**Consequences:** A key is single-use per advertiser; a conflicting key owned by another user is rejected. Callback data is not a nonce, so idempotent service behavior remains the final safety net.

### ADR-085 — Advertiser statistics are derived from ledger, reservations, and completions

**Decision:** The My Campaigns list and detail compute escrow, reserved, spent, refunded, completed, and pending-review counts from `wallet_accounts`, active `task_attempts`, `task_completions`, `campaign_refund_operations`, and `task_submissions`. No aggregate counters are added to the campaign row, and Redis is never used for financial reporting.

**Why:** Deriving from the authoritative tables keeps the report consistent with the ledger after every settlement, release, and refund, including compensating corrections. New counters would need their own reconciliation and could drift.

**Consequences:** Detail pages issue a few bounded aggregate queries per campaign. Pagination limits the list to a small page, so the cost stays bounded; a future analytics phase can add read models without changing the financial source of truth.

### ADR-086 — Chat targets require a live preflight before funding

**Decision:** For `subscribe_channel`, `subscribe_group`, `reaction`, and `premium_boost`, the wizard calls `TargetPreflightService` after Telegram returns the target and before opening the funding transaction. The service checks target existence/access, numeric chat id, chat type, public URL/username consistency, bot administrator status where required, reaction-update availability, and Premium Boost prerequisites. The resulting short-lived approval is revalidated inside the funding transaction against the persisted task type, chat id, URL, verification mode, and chat type.

**Why:** A campaign that pays performers for an inaccessible target or a bot without the required rights wastes escrow and produces unverifiable work. Telegram calls can block; holding database locks across them risks long transactions and deadlocks.

**Consequences:** A failed preflight, missing adapter, stale approval, or mismatched approval leaves the campaign as an unfunded draft and moves no Points. Duplicate confirmation of an already-active campaign remains idempotent and does not require a new preflight. Approval lifetime is 10 minutes with a 2-minute clock-skew allowance.

### ADR-087 — Target URL validation is task-type-specific

**Decision:** `parse_target` accepts public Telegram channel/group URLs only (no invite links, credentials, non-Telegram hosts, short `/c/` links, or extra path segments). `view_post` keeps strict public-post validation. `bot_action` accepts only public bot usernames. Web App HTTPS URLs are preserved. Channel/group task input still requires the numeric chat id.

**Why:** Arbitrary URLs can leak private invite secrets, cannot be matched to a chat id, or point at content the bot cannot verify. Task-specific rules make the accepted input predictable and safe.

**Consequences:** Invite-only channels/groups cannot be advertised in this phase. A public URL is optional when the chat id is present, but if supplied it must match the chat username during preflight.

### ADR-088 — Verification mode is an explicit choice, never a silent fallback

**Decision:** When reaction updates or Web App attestation are unavailable, `verifier_mode_for` raises `verification_unavailable` unless the advertiser explicitly selected manual review. The wizard renders a separate verification step for reaction and Web App and persists the choice.

**Why:** Silently downgrading an automatic check to screenshot review changes cost, fraud exposure, and the advertiser's expectations without consent.

**Consequences:** A deployment without automatic capability can still advertise those task types, but only through an explicit manual choice that the preview shows. Subscriptions remain automatic-only; Premium Boost supports both automatic and explicit manual verification (ADR-091).

### ADR-089 — Retention is informational only (Option A)

**Decision:** The advertiser-requested retention period is stored and shown to performers, but the bot does not enforce it, does not hold the reservation for it, and does not verify that the subscription/reaction persisted for the period. Both advertiser and performer copy state this.

**Why:** A real multi-day hold needs a separate lifecycle, worker, dispute path, and enforcement evidence. Presenting the period as enforced before that exists would be dishonest and could create financial expectations the system cannot meet.

**Consequences:** Advertisers may get less retention value than a fully enforced product. A future phase can add enforcement without changing the stored field.

### ADR-090 — Statistics distinguish every attempt state

**Decision:** Campaign statistics are PostgreSQL-derived and expose total attempts, settled completions, active attempts, distinct attempts with pending review, failed attempts, rejected attempts, expired, cancelled, remaining capacity, initial funded budget, unreserved escrow, active reservations, spent, and refunded. Rejected attempts are failed attempts whose failure code starts with `manual_reject:` and are shown separately as a subset. Remaining capacity subtracts settled completions and active reservations from maximum completions.

**Why:** Advertisers need to know whether work is complete, still running, waiting for review, failed, rejected, expired, cancelled, or still available. Counting submissions rather than distinct attempts would overstate pending review, and ignoring active reservations would overstate available capacity.

**Consequences:** The list/detail queries use conditional aggregates over attempts and completions. They remain bounded by pagination and never depend on Redis or in-memory counters.

### ADR-091 — Premium Boost supports automatic and explicit manual verification

**Decision:** Premium Boost offers both verification modes as an explicit wizard choice. `verifier_mode_for` returns `manual` when the advertiser selected it, `automatic` for an explicit automatic or absent choice, and rejects any other mode. Automatic mode calls `getUserChatBoosts` and requires the bot to be an administrator (`administrator`/`creator`), enforced by preflight and revalidated inside the funding transaction. Manual mode uses the existing screenshot submission/reviewer/settlement path and requires only an accessible target. If automatic preflight reports the bot is not an administrator, the campaign is not funded or published and the advertiser is returned to the verification step; the bot never silently switches modes. The preflight approval remains an ordinary in-process dataclass, not a signed token, and its trust boundary is the in-transaction revalidation.

**Why:** Some advertisers cannot or will not grant the bot administrator rights on a channel they want boosted. Requiring administrator rights would exclude them, while silently downgrading automatic verification would misrepresent the check. An explicit choice keeps cost and fraud expectations honest and reuses the already-audited manual review path.

**Consequences:** No new service, table, secret, or schema change is needed. Manual boost tasks are labelled in the Earn catalogue and preview and are reviewed by the campaign owner/moderator. The bot makes no `getUserChatBoosts` call for manual tasks, and manual evidence is not cryptographic proof.

### ADR-092 — Cheque deep links open a confirmation screen, never an automatic credit

**Decision:** A `cheque_<code>` start payload resolves the cheque and shows a preview with an explicit Claim button. The button carries a 24-character HMAC token bound to `(cheque_id, user_id, issued)` and the owner's Telegram id; it never contains the bearer code. The claim executes only on that callback, after ownership, freshness, token, and rate-limit checks.

**Why:** Automatically crediting on link open would let a forwarded link or a duplicate Telegram delivery move money without an explicit user action. Keeping the code out of callback data limits replay and log exposure.

**Consequences:** Claiming takes two taps. A stale or forwarded button is rejected with the normal expired-screen notice. The service still enforces self-claim, status, expiry, uniqueness, and capacity, so callback checks are not the only protection.

### ADR-093 — Cheque expiry is fixed at 30 days in v1 and evaluated with the database clock

**Decision:** The v1 UI does not offer a creator-selected expiry. `DEFAULT_CHEQUE_EXPIRY_DAYS = 30`; the service accepts a validated override of 1–90 days for tests and future UI. Claims compare `expires_at` with `DatabaseClock` inside the cheque transaction, and the worker sweeps due cheques with the same clock. A claim that finds an overdue cheque expires it and refunds the remainder instead of paying.

**Why:** A fixed default keeps the first release simple and avoids an unvalidated date picker. The database clock is authoritative across processes and host clock skew.

**Consequences:** Creators cannot shorten or extend a cheque in v1. Expiry can happen lazily during a claim or via the worker; both paths lock the cheque row and are exactly-once.

### ADR-094 — Cheque codes are 160-bit opaque secrets with keyed lookup and reversible encryption

**Decision:** Generate 20 random bytes with `secrets.token_bytes` and render lowercase, unpadded base32 (32 characters). Derive a lookup key, ciphertext key, and claim-token key from `CHEQUE_SECRET` with HKDF-SHA256 and distinct info labels. Store only `HMAC-SHA256(lookup_key, code)` and AES-256-GCM `nonce || ciphertext`. Decrypt only for the creator's own screens. `CHEQUE_SECRET` is at least 32 characters and required in production; without it, cheque operations are unavailable.

**Why:** The code is a bearer secret: anyone with it can claim one activation. A keyed digest prevents offline guessing from a database dump, and ciphertext lets the creator re-open their screen without a plaintext column. `cheque_` plus 32 characters is 39 characters, inside Telegram's 64-character start-payload alphabet.

**Consequences:** The original single-secret format remains version 0 so already-issued links and rows stay valid. Key-versioned rotation was added later in ADR-096; the code hash is still not reversible, so a lost code cannot be recovered except from the creator's encrypted copy.

### ADR-095 — The pre-generated cheque code is also the creation idempotency key

**Decision:** The wizard generates the code when the amount step starts and reuses it on confirmation. Because FSM data lives in Redis, the generated code is stored there sealed with AES-256-GCM (base64 for JSON), never in plaintext. Creation takes a transaction-scoped advisory lock on the code digest, then checks `cheques.code_hash`. If a cheque already exists for the same creator, the call returns that cheque and its decrypted code without posting again; a different creator with the same digest is rejected. The cheque identity value is allocated first so the escrow account can use `owner_id = cheque_id`, then the row is inserted with `OVERRIDING SYSTEM VALUE`.

**Why:** Telegram may deliver the confirm callback twice, and a user may tap twice. A persisted unique key is the only reliable guard across processes. Reusing the generated code avoids a second wizard secret or a new column. Allocating the identity first satisfies the non-null escrow reference without a deferred constraint.

**Consequences:** A duplicate confirm shows the same funded cheque and does not charge again. The advisory lock serializes only duplicate confirms carrying the same code; different cheques remain concurrent. The `code_hash` unique constraint remains the final backstop.

### ADR-096 — Cheque keys are versioned, with version 0 preserving the original format

**Decision:** Keep `CHEQUE_SECRET` as version 0 and derive its lookup, ciphertext, and claim-token keys with the original HKDF labels. Add retained versions through the JSON `CHEQUE_KEYS` map and select new-cheque version with `CHEQUE_ACTIVE_KEY_VERSION`. Versioned derivations include the version in the HKDF `info` and AES-GCM associated data, and use separate domain labels for each purpose. Store the selected version in `cheques.code_key_version`; legacy rows default to 0 through an additive migration. New non-zero deep links add a non-secret `cheque_<version>_<code>` hint; version-0 and pre-existing links keep `cheque_<code>`. Lookup verifies the row's stored version in constant time. Missing versions, failed authentication tags, and wrong keys fail closed without trying another key.

**Why:** Rotating a single `CHEQUE_SECRET` would silently strand every outstanding cheque. Operators need an online, backward-compatible rotation path that does not require rewriting rows or invalidating links. A row-level version also lets decryption use exactly the key that produced the ciphertext, instead of guessing from the active key.

**Consequences:** A new additive migration adds `code_key_version`; a follow-up migration widens it to PostgreSQL `INTEGER` so the documented 0–65535 range fits. Operators must retain every old version while any active or partially-claimed cheque depends on it, and should wait out the 15-minute callback window before retirement. Historical ciphertext is not re-encrypted online; a compromised old key requires reissuing affected cheques after the retention window. Terminal `fully_claimed`, `cancelled`, and `expired` details stay inspectable after retirement without their code or a deep link. Unhinted legacy links cannot report a missing key explicitly because the version is unknowable without the key; they fail closed as not found. The `CHEQUE_KEYS` map is secret material and must never be logged or committed.

### ADR-097 — Reserved Points are the user's own escrow balances

**Decision:** Account `Reserved Points` is the sum of `campaign_escrow` balances for campaigns the user owns, `attempt_escrow` balances for attempts under those campaigns, and `cheque_escrow` balances for cheques the user created. `user_available` is reported separately as Available Points. `referral_payable` and accrued referral rewards are excluded because they are system-owned obligations, not user-owned escrow.

**Why:** The reserved figure must be precise and must not double-count. Each escrow account has exactly one owner type and one owner id, so the three sums are disjoint. Accrued referral rewards are not spendable and are not owned by the referrer until settlement.

**Consequences:** Reserved Points fall when a campaign settles or a cheque is claimed, and rise when a campaign is funded or a cheque is created. No new table or denormalized counter is required; the read model derives the figure from ledger balances.

### ADR-098 — Referral rates are operator settings selected at settlement

**Decision:** Remove the single `REFERRAL_RATE_BPS` constant. Load `economy.referral_standard_bps` and `economy.referral_premium_bps` from the `settings` table, defaulting each missing or invalid value to 1000 bps. At settlement, choose the rate from the referred user's `is_premium` snapshot, pass it to `ReferralService.create_reward`, and store it on the reward row. Carries remain keyed by `(referrer_id, rate_bps)`. Campaign fee snapshots record both configured rates.

**Why:** The rates are product policy, not code. Per-key fallback keeps a bad operator value from breaking settlement. Selecting at settlement preserves the referral rule that only final settled completions create rewards and makes the paid rate auditable.

**Consequences:** Changing a rate affects future settlements only; historical rewards are not recalculated. Standard and Premium rewards can use different rates and therefore different carry buckets without a schema change. No admin UI is added in Phase 9; operators update the settings rows directly.

### ADR-099 — Transaction history is an ownership-aware posted-transaction projection

**Decision:** Build account history from `ledger_transactions` joined to `ledger_entries` on wallet accounts the user owns financially:

- the user's own `user_available` account;
- `campaign_escrow` accounts of campaigns whose `Campaign.owner_id` is the user;
- `attempt_escrow` accounts of attempts whose task belongs to one of those campaigns;
- `cheque_escrow` accounts of cheques whose `Cheque.creator_id` is the user.

Ownership comes from real foreign keys, never from transaction metadata. Include only `posted` transactions, group by transaction so one transaction appears at most once, and order by `posted_at DESC, id DESC`. The amount is a per-operation projection, not a naive sum of every matching entry: when the transaction touches the user's available balance, show the net change to `user_available`; otherwise show the net change to the user's owned escrow. Exclude `attempt_reserve` and `attempt_release`, which only reclassify the advertiser's own escrow between campaign and attempt accounts and would duplicate the funding and settlement lines. Never select or render `metadata`, raw reference payloads, secrets, internal notes, or unnecessary internal ids.

**Why:** A settlement can touch an escrow, the performer, and platform revenue in one transaction. Joining without grouping would duplicate rows; adding both sides of a user's own transfer would double-count it. Funding shows the advertiser's debit, settlement shows the advertiser's consumed escrow or the performer's credit, and the internal reservation is already represented by those two rows. Posted-only filtering hides drafts and construction state. A stable total order and page number make navigation deterministic.

**Consequences:** Accrued referral rewards that touch only system accounts do not appear in the referrer's history until they are settled into the referrer's wallet. The history shows a localized operation label, signed user-perspective amount, status, and a safe reference (campaign title, task campaign title, or `Cheque #<id>`); unknown future operation types fall back to their code. Tests cover funding, settlement, refund, performer earnings, cheque creation/claim/refund on both sides, referral payout, accrual exclusion, internal reclassification, cross-user isolation, deduplication, references, status localization, pagination, and draft exclusion.

### ADR-100 — Levels are data-driven and assigned atomically during settlement

**Decision:** Keep level names, thresholds, and benefits in the existing `levels` table. During settlement, lock the performer's `users` row, increment `completed_tasks_count`, and set `current_level_id` to the highest active level whose threshold is reached. The account read model prefers `current_level_id` and falls back to threshold lookup for legacy rows. A dedicated Levels & Benefits screen lists every active level in `sort_order`/threshold order, resolves each label through `Level.name_message_key` and `Level.description_message_key`, and shows threshold, current level, progress, benefits, and a display-only notice. No code whitelist is used: custom level codes render through their configured keys, falling back to the code only when a key is missing. Next level is the next higher active threshold. Benefits remain display-only.

**Why:** Thresholds are owner-configurable and must not be hardcoded. Locking the user row prevents two concurrent settlements from losing an increment or assigning an inconsistent level. A fallback keeps pre-Phase-9 users visible before their next settlement.

**Consequences:** Changing thresholds affects future settlements; past completions are not recalculated. Deactivating a level does not erase a user's existing `current_level_id`. No financial or eligibility effect is attached to levels in Phase 9.

### ADR-101 — Stars top-ups use immutable orders and an XTR invoice with one price

**Decision:** A top-up order snapshots the user, package reference, Stars amount, Points amount, locale, opaque payload, and expiry before any invoice exists. The invoice is sent in the user's private chat with `currency="XTR"`, exactly one `LabeledPrice`, title/description within Telegram's limits, an opaque payload of at most 128 bytes, and no `provider_token`. Conversion is fixed integer arithmetic: `points_amount = stars_amount * points_per_star`, where `points_per_star` is the operator setting and defaults to 10. Orders expire after 30 minutes; the invoice itself is not reissued automatically.

**Why:** Telegram's `successful_payment` can arrive late, twice, or after the process restarted. Only a durable, immutable order with a unique payload and a unique charge id lets the service prove which payment is being settled. Deriving Points from the live setting at settlement would let a policy change alter an already-issued invoice.

**Consequences:** Changing a package or conversion rate affects new orders only. The payload is a stable lookup key and is never rendered. Package rows can be deactivated but not deleted while referenced. Decimals, fractional Points, withdrawals, peer-to-peer transfers, and direct balance updates are not exposed.

### ADR-102 — Charge-id uniqueness is the hard settlement guard, not `update_id`

**Decision:** `successful_payment` is the only normal credit entry. Settlement locks the order, verifies owner, `XTR`, exact Stars/Points amounts, charge presence, and charge uniqueness, then inserts a `successful_payment` event with a partial unique index on `charge_id` and posts the top-up ledger transaction in the same database transaction. A duplicate update or duplicate charge returns `duplicate=True` with `credited_points=0`. A charge used by another order, a second charge on a paid order, a conflicting amount/currency, an owner mismatch, or a payment arriving on a closed order records an inspectable anomaly and routes the order to `support_review` without crediting.

**Why:** Telegram update ids are diagnostic only and may reset; they cannot identify money. The immutable payload, the unique charge id, the order row lock, and the ledger idempotency key are the real guards. Keeping event insertion, ledger posting, order transition, waiver creation, and outbox enqueue in one transaction makes crash retries atomic rather than compensating.

**Consequences:** A genuinely paid order that arrived after the expiry worker failed it is credited only if it is still in a settlement-eligible state; `failed` and `support_review` are never auto-credited. Late payment inside the allowed states is credited with a durable anomaly so support can see the out-of-order delivery. `payment_clearing` is debited and the user's available balance credited by the exact Points amount.

### ADR-103 — Refunds are a recoverable saga backed by `refund_escrow`

**Decision:** A full refund locks the order, verifies `paid`, a stored charge id, and enough available Points, then posts `user_available −X` / `refund_escrow(order) +X` and records a UUID refund operation before any external call. A committed `sent` marker precedes `refundStarPayment`, which runs outside the database transaction. Confirmed success posts `refund_escrow −X` / `payment_clearing +X`, marks the order `refunded`, and revokes only the unused future waiver. A definitive rejection releases the reservation. A temporary or unknown outcome keeps the reservation and moves the order to `reconciling`; the worker uses `getStarTransactions` negative transactions as the only proof of success. Spent or insufficient Points route to `support_review` with no external call and no negative balance.

**Why:** The external call cannot participate in a database transaction. Reserving first prevents a second refund and prevents spending the Points while the external result is unknown. Evidence-based reconciliation avoids blind retries that could double-refund. Only one non-terminal full-refund operation per order is allowed.

**Consequences:** Unrelated users' escrow is never used to cover a refund. A partial refund is out of scope for Phase 10 and requires an audited adjustment. Uncertain refunds stay `reconciling` until Telegram evidence or manual support review resolves them. No admin refund UI is added in this phase; the saga is exposed as an application service for support tooling and tests.

### ADR-104 — Fee waivers are granted on validated payment and revoked only forward

**Decision:** A successful, validated top-up of at least `economy.waiver_min_stars` (default 50) creates one `fee_waivers` row starting at `paid_at` for `economy.waiver_hours` (default 24). The existing settlement path (ADR-064) resolves the active waiver at settlement; no retroactive rewrite of past settlements occurs. A confirmed refund revokes the waiver's unused future window but does not reverse waiver discounts already applied. If the order is rejected or credited to support review, no waiver is created.

**Why:** The waiver is a marketing benefit tied to a real purchase, not to an invoice or pre-checkout. Granting at `paid_at` keeps the window honest even when the payment arrives late. Forward-only revocation avoids rewriting history and keeps the ledger immutable.

**Consequences:** Multiple qualifying purchases create separate rows whose active windows union. Operators change the threshold and duration through settings. The grant is idempotent through the unique `source_order_id`.

### ADR-105 — Payment support and history expose safe references only

**Decision:** `/paysupport` explains how to report a payment problem, lists at most three recent orders using a non-secret reference such as `PS-<order_id>` and localized status, and tells the user what information to provide. It never asks for a bot token, charge id, payload, or other secret, and it never claims a refund was issued before Telegram confirms it. Transaction history includes top-ups and confirmed refunds once each, with a localized operation label, signed Points, date/time, status, and the same safe order reference; pending or failed orders are not shown as completed.

**Why:** Support conversations are a high-risk place for social engineering and accidental secret leakage. Raw update ids, charge ids, payloads, and provider metadata are unnecessary for the user and unsafe to display. A single posted ledger projection keeps history consistent with the wallet.

**Consequences:** `refund_reserve` and `refund_release` remain internal reclassification and are excluded from history. A confirmed `stars_refund` appears once with the negative amount and the order reference. The history ownership rules from ADR-099 are extended to a user's own `refund_escrow` so the refund leg is attributable without exposing another user's data.

### ADR-106 — Abandoned `reserved` refunds are recovered, `sent` is never blindly retried

**Decision:** A refund operation is written as `reserved` inside the reservation transaction and promoted to a committed `sent` marker before `refundStarPayment`. The worker periodically selects `refund_pending` orders whose open operation is still `reserved` and older than `STAR_REFUND_RESERVED_GRACE_SECONDS` (60 s). For each one it takes the order row lock, re-reads the open operation, verifies that the order is still `refund_pending`, that the stored/reserved Points match the immutable order amount, that the charge snapshot matches, that the escrow account is the order's own funded `refund_escrow`, and that the owner still exists, then atomically changes `reserved → sent` and commits that claim before the external call. Only one claim can win. A broken reservation is escalated to `support_review` in its own durable transaction with no Telegram call. The claim is executed through the same helper as a normal refund, so a definitive rejection releases the escrow, an ambiguous outcome moves to `reconciling`, success finalizes `refunded`, and a finalization failure becomes `unknown`. `sent` and `unknown` operations are only ever resolved from Telegram evidence; they are never re-called blindly.

**Why:** A process can crash after committing the reservation and before committing `sent`. Leaving the order in `refund_pending` forever strands the user's Points, while re-calling a possibly executed refund risks a double refund. The two states carry different proof: `reserved` proves no external request was initiated, and `sent` means one may have been. The grace window keeps a live request that is simply between those two commits out of scope, and the row lock makes concurrent workers safe.

**Consequences:** Recovery is at-most-once per operation and does not create a second open refund. A reservation whose escrow was spent or tampered with, or whose charge no longer matches, is not "repaired" with another user's funds; it stays reserved for support. The recovery pass runs before reconciliation in the worker so an abandoned reservation is claimed rather than misclassified as ambiguous. No schema migration is required; `star_refund_operations.state`, timestamps, and the existing open-operation constraint carry the distinction.

### ADR-107 — Settlement credits the persisted order snapshot, not the live conversion policy

**Decision:** `successful_payment` settlement validates only the Telegram-owned facts (`XTR`, exact `stars_amount`, charge presence/uniqueness, owner, order state) and credits the `star_orders.points_amount` that was stored when the invoice was created. It does not reload the conversion policy to recompute Points. The policy is loaded only to decide the live waiver threshold/hours. `create_order` accepts a package `points_amount` only when it equals the documented seeded baseline (`stars_amount * DEFAULT_POINTS_PER_STAR`) or the current policy result; any other stored value is an operator misconfiguration and fails before an invoice is sent.

**Why:** An invoice is a promise about a specific number of Points. Recomputing at settlement would let an operator setting change alter an already-issued invoice, including one paid seconds before the change. The immutable order is the financial contract; Telegram is authoritative only for how many Stars were paid and under which charge id.

**Consequences:** Changing `economy.points_per_star` affects new orders only. A package edited to an arbitrary Points value is rejected rather than silently honoured. Settlement no longer needs to compare the current policy with the order, so a policy read failure cannot block crediting an already-paid order.

### ADR-108 — A cross-order charge collision becomes a durable anomaly, never a credit

**Decision:** Settlement first performs an explicit charge-lookup collision check and then inserts the `successful_payment` event with `ON CONFLICT DO NOTHING` under the partial unique charge index. When the insert loses the conflict, the service re-reads the winning event. If it belongs to the same order, the delivery is a harmless duplicate and returns `duplicate=True` with zero credited Points. If it belongs to a different order, the losing order records `successful_payment_charge_collision` with the conflicting order id, moves to `support_review`, and credits nothing. The pre-insert collision path uses the same anomaly code.

**Why:** Two orders presenting one Telegram charge is either a client/replay defect or an attack. The first transaction to insert the event is the legitimate winner and must keep its credit. The second must be visible to support without ever double-crediting the same Stars or leaking the winner's order.

**Consequences:** A same-order duplicate update remains a cheap no-op. A cross-order collision leaves both a safe anomaly row and a `support_review` order for manual investigation; it never reverses the winner. The ledger idempotency key derived from the charge id remains the final backstop.

### ADR-109 — One rendered buy action is a durable, database-backed request idempotency key

**Decision:** Every rendered buy button carries an 8-hex `PayCallback.request` token minted per render. `create_order` accepts it, locks the buyer's `users` row for the duration of the short order-creation transaction, and derives an opaque deterministic payload from `(user, package, request)` via SHA-256. The existing unique `star_orders.payload` constraint makes the request durable: repeated or concurrent deliveries of the same rendered action return the same order instead of creating another. A different package, or a new render after completion/expiry, has a new token and creates a new order. A deterministic payload that belongs to a different user/package raises `purchase_request_conflict`. The handler then claims `created → invoice_sent` with a committed status before calling Telegram, so only one invoice is sent for the order; a duplicate sees `invoice_pending`.

**Why:** Telegram may redeliver an update, and a user may double-tap. An in-memory or Redis-only lock would not survive a process restart or a second worker. The order table already has the uniqueness needed to make the request idempotent, and the user row lock serializes two concurrent inserts without a new lock table. Keeping the claim in PostgreSQL means the at-most-once invoice decision is durable.

**Consequences:** If the process crashes after the invoice claim commits but before Telegram returns the message id, the order is `invoice_sent` with a null message id and is handled by expiry/support rather than a blind resend (at-most-once, possibly no invoice). Callbacks without a valid token for `buy` are rejected by `is_valid_pay`. The token is opaque and contains no secret.

### ADR-110 — Invoices carry a non-empty URL-safe opaque `start_parameter`

**Decision:** `send_invoice` always receives a non-empty `start_parameter` matching `^[A-Za-z0-9_-]{1,64}$`. The adapter uses the caller's value when supplied and otherwise reuses the opaque order payload, which contains no user data or secret. The service, payload lookup, and ownership checks are unchanged; the start parameter is not a trust boundary.

**Why:** Telegram does not reliably strip an active Pay button from forwarded copies when the start parameter is empty. A non-empty URL-safe value keeps the invoice openable through the bot's normal start flow while avoiding secrets in a user-visible deep link.

**Consequences:** Forwarded invoices no longer present an independent reusable payment surface, and any start payload is validated again by the normal pre-checkout/order lookup. No schema change is needed.

### ADR-111 — Ambiguous invoice delivery keeps a possibly delivered invoice payable

**Decision:** A definitive Telegram rejection of `sendInvoice` marks the order `failed`, records the existing `invoice_send_failed` anomaly, and shows the localized creation failure. A temporary or unknown error — timeout, network reset, server error, or any unexpected adapter exception — does **not** prove rejection. The handler records `invoice_delivery_unknown` with the failure class, preserves the already-committed `invoice_sent` claim and a null message id, tells the user that delivery could not be confirmed and the invoice may still have arrived, and never retries `sendInvoice` or creates a second invoice. The order stays eligible for pre-checkout and `successful_payment`; if abandoned, the normal expiry job eventually fails it.

**Why:** Telegram can accept and deliver an invoice while the bot loses the response. Treating every exception as rejection would reject a genuine pre-checkout for an invoice the user can see. Conversely, resending on uncertainty would break at-most-once dispatch and could double-bill. The two outcomes have different proof, so they must have different persistence.

**Consequences:** An at-most-once send can still leave no invoice at all; that is handled by the user retrying from a new render, expiry, and support, never by an automatic second send. Ambiguity is visible as a durable payment event for operations. No schema change is required.

### ADR-112 — Invoice message id persistence is monotonic across the payment race

**Decision:** `mark_invoice_sent(order_id, message_id)` may fill a null `invoice_message_id` while the order is `invoice_sent`, `pre_checkout_passed`, or `paid`; for legacy direct callers it may still promote `created → invoice_sent`. It never changes an advanced status, never downgrades a paid or pre-checkout-passed order, and is idempotent for the same id. A different already-stored id records `invoice_message_id_conflict` and is not overwritten. A response arriving for a closed or refunding order records `invoice_message_after_order_closed` and does not reopen it.

**Why:** Telegram can return the `sendInvoice` message id after the user has already passed pre-checkout or paid. Raising in that window would turn a successful send into an unhandled handler error even though the order is healthy. Making the id monotonic metadata separates “when did we learn the message id” from the financial state machine.

**Consequences:** No new column or second state machine is needed. The handler no longer has to detect a race before persisting the id, and a conflicting or late id remains inspectable without changing the order status.

### ADR-113 — Only an explicitly selected, trusted-owner config can gate the whole bot

**Decision:** A mandatory-subscription config becomes a platform-wide gate only when all of the following hold: `MANDATORY_GLOBAL_CONFIG_ID` is set by the operator, the referenced config exists and is active, its owner has the trusted `admin` role, and it contains at least one `is_required` item. Otherwise the gate is disabled and participants are not blocked. A participant/owner config never becomes global through UI data, callback payloads, or ordinary owner actions.

**Why:** The product spec forbids treating arbitrary owner configuration as a platform policy. Without an explicit selection and a trusted-owner check, one owner could accidentally gate every unrelated user, including users who cannot reach that owner's chat. An empty or optional-only config would also create an unrecoverable loop in which nobody can ever pass.

**Consequences:** Deployments that want a global gate must set the environment variable and keep the selected config active and owned by a trusted administrator. Resolution failures fail closed for the gate (no menu, no grant) without granting access. This is documented as a configuration decision rather than an inferred policy.

### ADR-114 — Private invite links are sealed, fingerprinted, and never rendered as text

**Decision:** Private Telegram invite links are accepted only in the canonical `https://t.me/+<token>` shape (including the legacy `joinchat` form) and stored as an AES-256-GCM envelope plus a keyed HMAC-SHA-256 fingerprint. Encryption and lookup keys are derived from the retained cheque keyring through HKDF with separate domain labels; no new secret is added. Owner screens render a fixed masked form. The plaintext is decrypted server-side only to populate a Telegram URL button for a participant who still needs to join. Private links are rejected as *add targets* because `getChat` cannot resolve an invite token.

**Why:** Invite links are bearer secrets; a plaintext column or a rendered URL would leak chat access through screenshots, logs, backups, or support exports. Reusing the cheque master secret with HKDF avoids a second key-management surface while keeping invite-link keys independent from cheque lookup, ciphertext, and claim keys. Rejecting invite links as targets is honest: pretending to add a chat the bot cannot resolve would hide a missing permission.

**Consequences:** A deployment without cheque key material cannot set private invite links and fails closed with a localized error. Key rotation follows the cheque keyring; an old envelope remains decryptable while its version is retained. The bot cannot revoke a replaced Telegram invite, so the owner is told to revoke it in Telegram. No admin "reveal" action exists.

### ADR-115 — Aggregate status separates definite misses from unresolved checks

**Decision:** Only required items gate access. The aggregate is `pass` when every required item passes (or when only optional items exist), `fail` when any required item is definitely missing (`not_member`, `pending_request`), `partial` when required items mix pass and unresolved outcomes, and `error` when required items are all unresolved or there are no items. Temporary/API/permission failures remain distinct per-item statuses and never become `not_member`. Optional items are recorded and shown but never block a pass.

**Why:** A participant needs an actionable distinction between "you have not joined" and "Telegram did not answer". Collapsing temporary errors into a negative membership result would incorrectly tell a subscribed user to join again and could hide an operational incident. Conflating partial results with a pass would grant access without proof.

**Consequences:** A gate is never satisfied by optional-only configuration or by an empty item list. `retry_after` is preserved for rate limits. The check-run row stores per-item outcomes and a safe reason code, never invite links or raw API payloads.

### ADR-116 — Access restoration updates metadata but never auto-resumes

**Decision:** `my_chat_member` updates `ManagedChat` access metadata for existing rows, enqueues one durable owner notification per actual status change via the outbox, and never re-activates a paused config. A restored bot still requires an explicit "Check access" followed by "Resume". A chat the owner removed stays removed even if the bot later regains administrator rights.

**Why:** Telegram membership events are not proof that member checks work for every resource, and they can arrive late or out of order. Auto-resuming would silently re-enable a gate whose owner may no longer want it and could block participants on a stale policy. Silent resurrection of a removed chat would also contradict the owner's explicit action.

**Consequences:** Restoration is safe but manual. Duplicate updates are deduplicated by the outbox idempotency key, and notifications are never sent for chats the owner removed. Phase 4 campaign behavior is preserved: permission loss still pauses campaigns, while restoration still does not resume them automatically.

**Correction (13 December 2026):** The initial implementation under-specified how a manual pause interacts with observed restoration. ADR-117 makes the lifecycle explicit and supersedes this ADR where they differ.

### ADR-117 — Manual resource pauses are sticky and transient Telegram errors are not permission loss

**Decision:** A managed chat separates observed Telegram permission from resource lifecycle using existing columns, with no migration:

- `bot_member_status` is the last definitive Telegram observation (or a definitive access-failure marker). Transport errors never write it.
- `access_state` is the lifecycle: `ok`, `paused`, `missing_rights`, `chat_not_found`, `kicked`, or `unknown`.
- `can_check_members` means a fresh successful access check has confirmed the bot can check members. A manual pause invalidates it.
- `removed_at` means the owner removed the resource; it is distinct from a bot kick.

A successful Check Access updates observed permissions and may set `can_check_members`, but it never sets `access_state = ok`. A `my_chat_member` restoration updates observed permissions only. The only transition to `ok` is an explicit owner Resume, which requires: not removed, a fresh successful check (`can_check_members = true`), the bot currently observed as administrator, and a resumable lifecycle. Loss sets a blocked lifecycle and invalidates the fresh check; recovery therefore requires Check Access followed by Resume.

Access-check failures are classified before persistence. Only `CHAT_NOT_FOUND`, `BOT_NOT_ADMIN`, and `BOT_REMOVED` may update access metadata. `RATE_LIMITED`, `NETWORK`, `SERVER`, `UNKNOWN`, and `INVALID_REQUEST` leave `access_state`, `can_check_members`, and `bot_member_status` untouched, preserve `retry_after` on the classified error, and return a localized retryable response without a retry loop. A transient error therefore neither clears a healthy state nor clears an existing block.

**Why:** `access_state` was previously both observed permission and lifecycle. Check Access and `my_chat_member` could therefore erase an owner's manual pause, and `resume_chat()` never performed the explicit transition it described. Treating every Telegram error as missing rights also turned rate limits and network incidents into durable permission loss, keeping participant verification blocked long after Telegram recovered. Telegram status is evidence, not an owner decision.

**Consequences:** Manual pause is durable until Resume. Access-loss recovery is explicit and auditable. Removed chats stay removed. Duplicate and out-of-order membership updates can block conservatively but cannot re-enable a resource. Participant verification blocks every non-`ok` lifecycle, even after a fresh check and before Resume. Existing fields were sufficient, so no Alembic migration was added. The management keyboard offers Resume once a fresh check has completed (or while the resource is paused, where a premature Resume returns the localized "check first" error). Phase 4 campaign pause behavior is unchanged.

### ADR-118 — A successful membership response is revalidated against current policy before it can pass

**Decision:** The write transaction in `record_check()` is the final-decision boundary for mandatory verification. Telegram calls remain outside every database transaction. After they complete, `record_check()` locks the owner `users` row first (when trust is required), then the config row, then every relevant `managed_chats` row in id order, then the config's item rows, and re-reads them with `populate_existing=True`. The freshly persisted aggregate is accepted only when all of the following match the snapshot that produced the Telegram calls:

- the config still exists, belongs to the same owner, has the same name, and — when the call requires an active policy — is still active;
- a global-gate check still resolves the config owner as a trusted `admin`, and at least one item is still required;
- the current item set maps exactly to the planned `managed_chat_id` → (`telegram_chat_id`, `is_required`) set, so a newly added, removed, replaced, or required/optional-changed item invalidates the result;
- every resource in the current policy still belongs to the owner, has the same Telegram chat id, has not been removed, is `access_state = ok`, and has `can_check_members = true`;
- each chat row's `updated_at` is unchanged from the snapshot, catching a pause, block, access check, restoration, or remove that committed while Telegram was in flight.

A concurrent mismatch persists the check run as `error` with reason `policy_changed`; a resource that was already blocked in the snapshot and is still blocked yields `error`/`resource_unavailable`. Both keep the per-item outcomes and record `snapshot_valid = false` plus the would-be `candidate_result` for audit. Neither returns or persists `PASS`. The owner's explicit resource/config lifecycle is not modified by this correction, and a successful Telegram response still cannot resume a paused resource. The global gate also denies when the policy becomes unresolved between its entry check and the final decision.

**Why:** `prepare_check()` took a read snapshot, released it, and then awaited Telegram. `record_check()` trusted the caller's aggregate and only revalidated access-problem outcomes. A successful `getChatMember` result could therefore be persisted and shown as `PASS` after a concurrent Pause, config pause, item change, removal, or trusted-admin revocation, granting access on a policy that no longer existed. The defect was reproduced deterministically by blocking `getChatMember`, committing a policy mutation, then releasing a successful response.

**Consequences:** The decision is linearizable at the write transaction: a mutation either commits before the revalidation (the result is stale and fails closed) or waits behind the row locks (the result reflects the policy it was checked against). Locks are only held after all Telegram awaits; no lock is held while waiting for the network. Lock order is `users` → config → managed chats (id order) → items, matching the existing mutation order, so Pause/Resume/Remove, item edits, config edits, and trusted-admin changes cannot deadlock with the boundary. No migration is required. The aggregate rules in ADR-115 are unchanged, but a would-be aggregate is only persisted after this validation. ADR-117 remains in force for resource lifecycle semantics.

### ADR-119 — Snapshot revalidation validates identity for all items but availability only for required items

**Decision:** ADR-118's final validator is refined to preserve ADR-115's rule that only required items gate access:

- **All items, required and optional:** validate config identity and the exact current item mapping `managed_chat_id` → (`telegram_chat_id`, `is_required`), plus chat owner identity, unchanged Telegram chat id, and `removed_at IS NULL`. This still detects newly added, removed, or replaced items, required/optional changes, changed chat identity, ownership changes, and owner removal, including during an in-flight check.
- **Required items only:** validate resource availability and freshness — `access_state = ok`, `can_check_members = true`, and unchanged `updated_at` since the snapshot. A concurrent pause, access loss, removal, or other mutation affecting a required resource still fails closed as `error`/`policy_changed`.
- **Optional items:** their pause, `can_check_members = false`, blocked lifecycle, lost access, failed fresh check, or `updated_at` change caused by an access-state transition must not turn an otherwise successful required-resource verification into `ERROR`. Their individual result is still recorded and shown, and configuration identity changes are still rejected by the all-items mapping.

**Why:** The initial ADR-118 implementation applied `updated_at`, `access_state = ok`, and `can_check_members = true` to every target. That made a paused, blocked, or access-check-failed optional resource veto a `PASS` from healthy required resources, contradicting ADR-115 and effectively turning optional resources into gates. A healthy required resource plus a paused optional resource reproduced the regression: `aggregate_result()` returned `PASS`, but `_validate_snapshot()` converted it to `ERROR`/`resource_unavailable`.

**Consequences:** `aggregate_result()` is unchanged, so only required items determine the aggregate. A configuration with at least one required item can pass while an optional item is recorded as paused, blocked, or failed; optional results remain visible per item. Snapshot-consistency protection for policy identity and required-resource availability is unchanged. ADR-118 remains in force except where this decision narrows its per-resource availability checks to required items. No migration is required.

### ADR-120 — Auto sources use membership, not administrator rights

**Decision (D6):** Phase 12 channel connections live in a dedicated `AutoSourceConnection` table separate from administrator-verifier `ManagedChat` rows. Only public channels with a public username are accepted. The owner selects the channel via `KeyboardButtonRequestChat` (`chat_is_created=true`, `bot_is_member=true`); the authenticated `ChatShared` update consumes the single-use request bound to the bot and pressing Telegram user. Receiving `channel_post` requires bot membership only, so demotion from administrator to member does not disable ingestion. `left`/`kicked` disables ingestion, deactivates the active auto campaign, bumps `queue_epoch`, invalidates pending work, and pauses the campaign/tasks with `target_unavailable`. Restoration only updates observations; a stale `ChatShared` never overwrites a newer loss. Reconnection through a new selection is required before the owner may explicitly resume the paused campaign.

**Consequences:** Auto source lifecycle cannot borrow administrator-rights assumptions or mandatory-subscription verification. The bootstrap path accepts an already-member bot when no prior `my_chat_member` exists because `request_bot_is_member=true` proves membership at selection time.

### ADR-121 — Durable critical-update inbox and polling singleton

**Decision:** The custom polling runner owns `getUpdates`/offset. `channel_post`, `edited_channel_post`, `my_chat_member`, and `message` carrying `chat_shared` are critical: each is applied in one PostgreSQL transaction whose first statement is the `(bot_id, update_id)` inbox claim (`INSERT ... ON CONFLICT DO NOTHING RETURNING`). The offset advances only after commit; a failed transaction leaves the claim rolled back, keeps the offset unchanged, and stops processing later updates in that batch. Unrelated updates keep the best-effort dispatcher path. A dedicated non-pooled PostgreSQL connection holds a session-level advisory lock derived from the bot token before the first `getUpdates`; a second poller fails closed, and loss of the lock connection stops the runner without silent reconnect. Workers never acquire the polling lock.

A dedicated liveness monitor probes the lock-owning connection while the runner is blocked in long polling; probes are serialized on a single connection so the monitor and runner never execute concurrently. Losing the connection signals the runner, cancels an in-flight blocked `getUpdates`, and terminates with a lock-loss outcome. The runner revalidates ownership immediately after `getUpdates` returns and before each critical update; once lost it never processes the returned batch, acknowledges it, advances the offset, or reconnects.

**Consequences:** Critical effects are at-least-once with idempotent domain effects; the inbox claim is a pre-lock idempotency gate, never a domain lock. Domain locks are acquired afterward in the global order: non-locking discovery → `User` → policy anchor → `ManagedChat` → `AutoSourceConnection` → `AutoCampaign` → source/work records → `Campaign` → `Task` → `TaskAttempt`/child evidence → `WalletAccount` ascending id → outbox/audit/ledger insertions. Settlement and release discover attempt/campaign/source references without locks, lock the performer `User` before the source/auto/campaign/task/attempt tiers, and revalidate attempt ownership and task linkage after locking; reaction, manual-submission, and Web App paths use the same `lock_attempt_context` order, while `view_post` uses non-locking discovery before settlement.

### ADR-122 — Auto campaign limits, queue bounds, and Option B cleanup

**Decision (D1–D5, D7):** Auto campaigns activate immediately after confirmed funding; each new `channel_post` while the source/campaign is enabled is eligible for one `view_post` task (`per_post_limit=1`). At most one active `AutoCampaign` per source channel is enforced by a partial unique index; replacing it requires an explicit owner action. Queue policy defaults: at most 100 non-terminal work rows per campaign, 24h maximum deferral age from `min(source post timestamp, first discovery)`, exponential backoff base 30s/max 1h/max 8 attempts, lease expiry/reclaim. At capacity new work is retained as a compact terminal `deferred_queue_full` tombstone plus a rate-limited owner notice; the campaign is not paused solely for queue fullness. Source-post identities are retained permanently and never recycled; verbose payloads are not stored permanently.

Option B only: settlement, release, Start, cancellation, expiry, pause, and access-loss flows never lock work rows for queue cleanup. Terminalization atomically disables the `AutoCampaign` and bumps `queue_epoch`, making the campaign state authoritative. A bounded, idempotent, lease-aware Worker sweep cancels residual work for inactive campaigns. The Worker revalidates AutoCampaign, Campaign, epoch, source capability, lease, source revision, and capacity under ordered locks before task creation.

The owner auto-campaign wizard exposes the complete supported configuration: title, total budget, gross cost per completion, the derived maximum completions `floor(B0/G)`, optional campaign expiry (1–365 days or none), country targeting, and Premium-only, with a preview of every field before confirmation. Country codes must be in the supported list and are stored via `CampaignCountry`; the draft is created with `premium_only`, `countries`, `expires_at`, and an idempotent `creation_key`. The wizard intentionally exposes no scheduling, custom text, or retention controls, and the manual advertiser wizard is unchanged.

### ADR-123 — Auto campaign finance and staged refunds (D8)

**Decision:** Preserve `R + E + F + C*G = B0`, `M = floor(B0/G)`, and never infer completion from `R < G` alone. Auto-campaign states are reservation-aware:

- **Permanent exhaustion (`C >= M`)** stops new ingestion/task creation, deactivates the `AutoCampaign`, increments `queue_epoch`, drains, and completes only after all active reservations resolve; the completion remainder including `B0 mod G` is refunded exactly once. A capacity-related auto campaign never enters `DRAINING` with `C < M`.
- **Temporary reservation pressure (`C < M` and `C + A >= M`)** keeps the campaign `ACTIVE` and `AutoCampaign.is_active = true`, never increments the epoch, rejects only new Starts while every remaining slot is reserved, and allows posts to defer under the bounded queue policy. Releasing an attempt reopens capacity for deferred or new work without any premature refund or completion.
- **Escrow invariant anomaly** (`C < M` with `R < G` that is not reconciled by `R + E + F + C*G = B0`, a negative escrow balance, or a missing campaign-escrow account): the invariant is checked before applying the reservation-pressure distinction, so an unreconciled total is anomalous even when `C + A >= M`; reservation pressure is valid only when the equation reconciles. Fail closed to `PAUSED` with `pause_reason = policy_review` and `pause_detail = escrow_anomaly_policy_review`, never `BUDGET_EXHAUSTED`, `DRAINING`, `SKIPPED`, or silent `budget_unavailable`. Deactivate `AutoCampaign` and increment `queue_epoch` once; reject new Starts and task creation; pause active/paused tasks under the same review reason; preserve remaining escrow and active-attempt escrow with no automatic refund or compensating ledger movement (existing active attempts still resolve under their normal settlement/release rules); persist an append-only `AdminAuditLog`, an open `policy_review` `SupportTicket`, and one durable owner outbox notice; and invalidate residual work with the anomaly failure code. Owner Resume/cancel/expire cannot clear or bypass this state. Phase 12 persists these audit, ticket, and owner-notification records but does not implement a privileged ticket-resolution or campaign-review UI or any automated resolution workflow; policy-review cases remain blocked and require authorized operator intervention until that subsystem exists. The campaign never completes unless `C >= M` is independently established.
- **Expiry/cancellation drains** preserve explicit drain reasons and staged-refund behavior: refund currently unreserved `R` without touching active-attempt escrow `E`; active attempts resolve under existing rules and newly unreserved escrow is refunded exactly once as they settle/release, finalizing the drain at zero active attempts. An expiry drain sets `pause_detail = expiry_pending` and finalizes as `EXPIRED`; a cancellation drain uses `cancellation_requested_at` and finalizes as `CANCELLED`. A staged refund reduces `R` and increases `F` while `E` remains reserved, so `R < G` at that point reconciles via the invariant and is not an anomaly.
- Releasing the final attempt of a capacity-related drain finalizes the campaign instead of leaving it stuck in `DRAINING`. Repeated settlement or finalization cannot refund twice: completion refunds require the campaign to still be `DRAINING` and the refund ledger key is idempotent. Duplicate settlement, release, Worker sweep, resume, expiry, and cancellation paths apply the same auto anomaly classification without adding financial movement.

Partial/staged refunds use distinct idempotency keys (`CampaignRefundOperation` sequence + campaign refund key) and go through `WalletLedgerService`; no direct wallet mutation, top-ups, funding-sequence reuse, or re-activation after completion. An unresolvable invariant discrepancy routes to policy review, not `BUDGET_EXHAUSTED`, with no automatic ledger compensation. Manual campaigns retain their existing generic escrow-exhaustion behavior (`draining`/`budget_exhausted`) unchanged.

**Consequences:** Campaign-level completion accounting (`sum(Task.completed_count) >= Campaign.max_completions`) is used for auto campaigns because per-post tasks have `max_completions=1`; a single task completion never closes the campaign. Manual campaigns keep their existing behavior. PRODUCT_SPEC AUTO-04's earlier "budget exhaustion pauses" wording was corrected to distinguish temporary reservation pressure, permanent exhaustion, and auto escrow invariant anomalies.

### ADR-124 — Edits block new Starts without penalizing live attempts (D2)

**Decision:** `edited_channel_post` increments the persisted source-post revision (guarded against duplicate/out-of-order updates), cancels pending/processing work and closes the task when no live reservation exists, and blocks new Starts through the catalogue and Start-time revision check. Already-started attempts remain eligible under existing verification, timer, expiry, and settlement rules and are not penalized solely because of an edit.

### ADR-125 — Verified public username snapshot and explicit re-verification

**Decision:** The canonical auto-source identity is `(source_chat_id, source_message_id)`; a public username is never a key and is never inferred or reused from a stored `AutoSourceConnection.username`. Migration `a7d3e9b1c2f4` adds `verified_username`, `username_verified_at`, and `username_stale` to `auto_source_connections` and backfills the snapshot from the stored username for existing rows. New task URLs are built only from the owner-verified snapshot.

When an observed `channel_post` or `edited_channel_post` lacks a valid public username or carries a username that differs from the verified snapshot, ingestion fails closed: the source becomes `username_stale` with ingestion disabled, every affected active `AutoCampaign` is deactivated with a `queue_epoch` bump, pending/processing work is cancelled as `username_stale`, active campaigns/tasks are paused with `target_unavailable`/`username_stale`, and the owner is notified through the durable outbox keyed by the canonical source connection and Telegram update id, so retries/redelivery of one update never duplicate the notice while distinct updates occurring in the same second never collide. Already-started attempts are left untouched and remain eligible to settle or expire normally.

A stale source blocks new ingestion, task creation, task URL rendering, and Starts. Old task URL snapshots are never rewritten or silently reused: the catalogue and Start validation require the task URL username to match the current verified snapshot, so even after a later rename is re-verified, old tasks do not direct performers to the old URL. The owner restores operation only by explicitly re-selecting the same canonical chat id through a fresh `ChatShared` (`consume_chat_shared`), which replaces the verified snapshot and enqueues re-verification/connection notifications; it does not auto-resume campaigns or tasks. Manual `view_post` tasks are unaffected.

**Consequences:** A missing public username or channel rename can no longer silently fall back to the previous username. Existing connected sources keep operating until an observed identity mismatch occurs because the migration backfills their snapshot. Old task rows may remain paused under the campaign as historical records, but they are hidden from Earn and rejected at Start.

---

## 2. Open owner decisions and safe defaults

The canonical spec lists open items. These are not Phase 0 blockers. The agent proposes a safe default and records the consequence.

### OD-01 — Final main-menu layout and copy

**Safe default:** Use the eight action IDs in the spec, arranged in a 2-column ReplyKeyboard; labels exactly as the spec's RU/EN table.  
**Consequence:** Usability may need tuning after screen-size testing.  
**Owner action:** Approve final labels/layout before Phase 3.

### OD-02 — Supported country list and change cooldown

**Safe default:** All ISO 3166-1 alpha-2 countries; 30-day cooldown.  
**Consequence:** Broad targeting; some countries may have no demand.  
**Owner action:** Provide a restricted list/cooldown if desired.

### OD-03 — Standard vs Premium referral rates

**Safe default:** Both 10%, separate config and carry buckets.  
**Consequence:** No Premium incentive difference initially.  
**Owner action:** Set different rates later without schema change.

### OD-04 — Level names, thresholds, benefits

**Safe default:** starter/bronze/silver/gold/platinum at 0/10/50/200/1,000 completions; display-only.  
**Consequence:** No financial/limit benefits until defined.  
**Owner action:** Approve names/thresholds/benefits.

### OD-05 — Cheque expiry and creator choice

**Safe default:** 30 days, global config, no per-cheque choice in v1.  
**Consequence:** Less flexibility.  
**Owner action:** Approve or request per-cheque choice.

### OD-06 — Retention periods/conditions per task type

**Safe default:** Channel/group/reaction only; 1–30 days; default off.  
**Consequence:** Limited retention product.  
**Owner action:** Define supported conditions/durations.

### OD-07 — Creator-facing surcharge

**Safe default:** Gross cost only; no extra surcharge.  
**Consequence:** Platform revenue is the 10% fee only.  
**Owner action:** Approve or define a surcharge model.

### OD-08 — (Numbering gap in canonical spec)

The canonical list skips item 8. No action; recorded for traceability.

### OD-09 — Third-party API-token field in ОП

**Safe default:** Do not implement.  
**Consequence:** No third-party bot integration in ОП v1.  
**Owner action:** Define protocol/security model before implementation.

### OD-10 — Admin web dashboard / public Web App

**Safe default:** Bot-first; no web dashboard in v1.  
**Consequence:** Admin UX constrained; public Web App only where task types need it.  
**Owner action:** Approve later scope.

### OD-11 — Screenshot retention

**Safe default:** 90 days after final decision; purge file IDs/captions; retain financial metadata.  
**Consequence:** Evidence unavailable after 90 days except audit metadata.  
**Owner action:** Approve or set a different period.

### OD-12 — Pending-review escalation behavior

**Safe default:** 24h reminder; escalate to moderator; no auto-approve; admin decides.  
**Consequence:** Requires moderator capacity.  
**Owner action:** Approve SLA/escalation policy.

### OD-13 — Our Projects / Useful Links directory

**Safe default:** Empty, data-driven config; no hardcoded partners.  
**Consequence:** Page may be empty at launch.  
**Owner action:** Supply links/projects.

### OD-14 — Stars package pricing

**Safe default:** Admin-configurable packages; 1 Star = 10 Points; no bonus tiers initially.  
**Consequence:** Simple pricing; owner can add bonuses later.  
**Owner action:** Approve package list/prices.

### OD-15 — Marketing budget funding policy

**Safe default:** Referrals are paid from a funded `marketing_budget`; when it is short, they accrue in non-spendable `referral_payable` and are settled after an audited allocation. Alert on payable age/amount.  
**Consequence:** Referrers may see "pending" rewards; the platform must define how much of each fee is allocated to marketing.  
**Owner action:** Set the allocation percentage/process and the alert threshold.

### OD-16 — Legal/privacy review

**Safe default:** Publish Terms, Privacy Policy, retention/deletion rules, `/paysupport`, support route before launch.  
**Consequence:** Legal review is a launch blocker.  
**Owner action:** Provide/approve legal text and jurisdiction.

### OD-17 — User timezone display

**Safe default:** UTC with label.  
**Consequence:** Users may prefer local time.  
**Owner action:** Approve or add a timezone setting later.

### OD-18 — Content moderation policy

**Safe default:** Report reasons, manual review, pause on serious reports; no automated content classifier in v1.  
**Consequence:** Manual moderation load.  
**Owner action:** Approve rules/forbidden content list.

### OD-19 — Backup retention

**Safe default:** 14 daily, 8 weekly, 12 monthly; encrypted; tested restore before launch.  
**Consequence:** Storage cost.  
**Owner action:** Approve or adjust.

### OD-20 — Refund policy details

**Safe default:** Automatic Stars refund only with sufficient available Points; otherwise support review; unused waiver revoked; no negative balances.  
**Consequence:** Some refunds require manual handling.  
**Owner action:** Approve customer-facing policy.

---

## 3. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Python 3.14.10 is not the newest Python (3.15 exists) | Medium | Low | Approved baseline; bugfix updates until 2027-10, security fixes until 2030-10; revisit later |
| aiogram 3.32.0 is very recent | Medium | Medium | Pin; smoke tests; fallback to previous 3.x if regression |
| Redis client 7.4.1 older than server 8.10.3 | Low | Low | Tested FSM operations; basic commands; upgrade only with test |
| SQLAlchemy 2.1.x is newer than 2.0 baseline | Medium | Medium | Pin; migration/transaction tests in Phase 2 |
| FastAPI 0.165.0 adds OpenTelemetry dependency | Low | Low | Accept; no telemetry backend required in v1 |
| Telegram reaction updates unavailable for some channels | Medium | Medium | Declare manual mode before funding |
| `getUserChatBoosts` permissions vary | Medium | Medium | Manual fallback; capability check |
| Channel post deletion not delivered | High | Medium | Periodic target validation; close/pause policy |
| Screenshot fraud | High | Medium | Review, dedupe signals, rate limits, no overclaim |
| Unfunded referral payables | Medium | Medium | Funded marketing budget; explicit payable; monitor/alert; ADR-035 |
| Payment refunds after Points spent | Medium | Medium | Support review; no negative balance |
| Redis loss during FSM flows | Medium | Low | Financial state in PostgreSQL; safe message |
| DB outage | Low | High | Fail closed; backups; restore drill |
| Bot token compromise | Low | High | Rotation, least privilege, monitoring |
| Legal/privacy non-compliance | Medium | High | Legal review before launch |
| Capacity unknown | Medium | Medium | Load test before launch; no promises |
| Windows dev environment lacks uv/git | High | Low | Install in Phase 1; Docker present |
| Docker image digest drift/platform differences | Low | Medium | Re-verify in Phase 1; pin by digest |
| Missing translations at launch | Medium | Medium | CI completeness checks; RU/EN review |
| Owner decisions unresolved | Medium | Medium | Safe defaults; do not block architecture |

---

## 4. Repository inspection record

At Phase 0 start, the workspace contained:

```text
PR_Point_AI_Agent_Master_Prompt_v1.1_EN.md
PR_Point_README_RU.md
PR_Point_Technical_Specification_v1.1_EN.md
```

No `pyproject.toml`, `src/`, `tests/`, `alembic/`, `locales/`, `.git`, or application code was present. The implementation therefore starts from an empty code baseline. Existing documents were read and are not modified.

Environment observed on 19 Nov 2026:

- Windows, PowerShell.
- Docker 29.9.3 available.
- Python 3.15.0 installed system-wide (not the target runtime).
- `uv` not installed.
- `git` not on PATH.
- No repository initialized.

Phase 1 must install/use uv and Git, and run the app on Python 3.14.10 (Docker or uv-managed Python), not the system 3.15.

---

## 5. Decision review checklist

- [x] Exact dependency versions verified by actual install/import/live tests.
- [x] Telegram limitations reflected in architecture and UI copy rules.
- [x] Financial invariants, marketing funding, and referral payable documented.
- [x] Localization message-ID strategy documented.
- [x] Open owner decisions have safe defaults and consequences.
- [x] Risks have mitigations.
- [x] Repository inspection recorded.
- [ ] Owner approval of Phase 0.
