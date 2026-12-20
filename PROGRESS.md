# PR Point — Progress

**Project:** PR Point Telegram bot (earn tasks, advertising campaigns, internal Points economy, cheques, Stars top-ups)
**Canonical requirements:** [`PR_Point_Technical_Specification_v1.1_EN.md`](PR_Point_Technical_Specification_v1.1_EN.md)
**Current phase:** Phase 11 complete including corrective pass (Mandatory Subscription Check); Phase 12 not started
**Last updated:** 13 December 2026

> Phase 2 review corrections are applied. Phase 3 added registration/`/start`, persisted RU/EN locale, the approved ReplyKeyboard registry, the account profile, and secured inline navigation. Phase 4 added the channel and group subscription Earn workflows, explicit Start with escrow reservation, official `getChatMember` verification, atomic settlement/release, bot permission-loss pausing, hide/report, country selection, Redis rate limiting, and outbox delivery. Phase 5 adds timed `view_post` tasks: a separate View posts category, public post-target validation, persisted server timers using PostgreSQL `clock_timestamp()`, HMAC-authenticated confirmation callbacks, fail-closed missing-gate handling, delay validation, early/expired handling, and reuse of the Phase 4 settlement/release/idempotency system. Phase 6 adds `reaction`, `bot_action`, `web_app`, and `premium_boost` task types: capability-gated automatic modes that never silently downgrade, personal-only `message_reaction` handling, manual screenshot evidence with owner/moderator review, server-side Mini App `initData` HMAC validation with single-use nonces, and `getUserChatBoosts` verification that keeps Premium eligibility separate from actual boost proof. The Phase 6 correction pass adds reaction freshness/ordering safeguards, fail-closed outbox-delivered reviewer evidence, and a fail-closed server attestation for automatic Web App confirmation. The campaign creation UI, the multi-day retention hold, bot-action integrations, and a production Mini App completion endpoint remain unimplemented and are disclosed as such. Phase 7 adds advertiser campaign management: a localized wizard, accurate preview, atomic funding from the owner's available balance, My Campaigns list/detail with PostgreSQL-derived statistics, pause/resume, and drain-and-refund cancellation. The Phase 7 correction pass adds Telegram target/permission preflight before funding, task-type-specific public target validation, an explicit verification choice that never silently downgrades automatic checks, honest informational retention copy, and full attempt-state statistics. Phase 9 adds the account referral dashboard, an ownership-aware transaction history, and a data-driven Levels & Benefits screen. Its correction pass broadens history to all user-owned financial activity with a documented per-operation projection, removes the level-code whitelist, and adds full RU/EN copy. Live Telegram smoke verification for Phase 9 was not performed. Phase 10 adds Telegram Stars top-up packages, invoices, pre-checkout validation, atomic payment settlement, refunds with recovery, a fee waiver, `/paysupport`, and invoice-dispatch hardening. Phase 11 adds owner-managed mandatory-subscription checks over channels/groups, multi-resource participant verification, encrypted private invite links, an opt-in trusted global gate, access-loss notifications, and full RU/EN management copy; ОП remains separate from Earn and has no Points or ledger effect. The Phase 11 corrective pass separates observed Telegram permissions from resource lifecycle, makes a manual pause sticky until an explicit owner Resume, and prevents transient Telegram failures from being persisted as permission loss.

---

## 1. Phase status at a glance

| Phase | Scope | Status |
|---|---|---|
| **Phase 0** | Repository inspection, full spec read, Telegram/stack verification, architecture/economy/data-model/localization/security/test documents | **Complete — review pending** |
| **Phase 1** | Repository and infrastructure skeleton (package, uv lock, config, logging, Compose, health checks, aiogram entrypoint) | **Complete — review pending** |
| **Phase 2** | Database, migrations, wallet ledger, idempotency, reconciliation/concurrency tests | **Complete — review corrections applied** |
| **Phase 3** | Users, `/start`, language, navigation, referral binding, ReplyKeyboard action registry, basic account | **Complete — review pending** |
| **Phase 4** | Channel/group subscription Earn workflows, `getChatMember`, attempts/escrow, settlement/release, permission-loss pause, hide/report, rate limits | **Complete — review pending** |
| **Phase 5** | View-post timed attempts, public post targets, confirmation gate, early/expired handling, hide/report, rate limits | **Complete — correction pass applied** |
| **Phase 6** | Reaction, bot action, Web App, Boost verifiers and capability checks | **Complete — final hardening applied** |
| Phase 7 | Advertiser campaigns: wizard, preview, escrow, My Campaigns, pause/resume, refunds, stats | **Complete — correction pass applied** |
| Phase 8 | Cheques: personal/multi, expiry, atomic claims, idempotency, rate limits, exact split | **Complete — security hardening applied (`1e28b46`); live Telegram smoke test not run** |
| Phase 9 | Account, referrals, levels: history, rewards/carry, configurable levels/progress | **Complete — correction pass applied; live Telegram smoke test not run** |
| Phase 10 | Telegram Stars: packages, invoices, pre-checkout, payment, refunds, `/paysupport`, waiver | **Complete — live Telegram payment not executed** |
| Phase 11 | Mandatory Subscription Check: managed chats, multi-chat checks, owner settings, access loss | **Complete — live Telegram membership not executed** |
| Phase 12 | Auto tasks: channel connection, `channel_post`, duplicate prevention, budgets, availability | Not started |
| Phase 13 | Admin, reports, support, analytics, audit and protected admin UI | Not started |
| Phase 14 | Hardening and release: load/concurrency/security tests, backup restore, monitoring, runbook | Not started |

---

## 2. Repository inspection result

At Phase 0 start the workspace contained only source documents:

```text
PR_Point_AI_Agent_Master_Prompt_v1.1_EN.md
PR_Point_README_RU.md
PR_Point_Technical_Specification_v1.1_EN.md
```

No implementation existed:

- no `.git` directory; workspace is not a Git repository;
- no `pyproject.toml` or lockfile;
- no `src/`, `tests/`, `alembic/`, `locales/`, `docs/` at inspection time;
- no Dockerfile or Compose file;
- no database, Redis, or deployment configuration.

The implementation therefore starts from a clean, empty code baseline. The canonical documents were read and were not modified.

Host environment observed:

- Windows + PowerShell;
- Docker available;
- system Python 3.15.0 (not the approved runtime);
- `uv` not installed;
- `git` not on PATH.

Phase 1 must install/use `uv` and Git, and must run the application on Python 3.14.10 (uv-managed or Docker), never the system 3.15.

---

## 3. Phase 0 deliverables

| Artifact | Purpose | Status |
|---|---|---|
| [`docs/PRODUCT_SPEC.md`](docs/PRODUCT_SPEC.md) | Product scope, roles, menus, task types, non-functional requirements | Complete |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Modular-monolith architecture, boundaries, processes, deployment, version matrix | Complete |
| [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md) | ERD, enums, field-level tables, constraints, indexes, deletion/retention policies | Complete |
| [`docs/ECONOMY.md`](docs/ECONOMY.md) | Integer formulas, ledger postings, conservation invariants, idempotency, reconciliation | Complete |
| [`docs/STATE_FLOWS.md`](docs/STATE_FLOWS.md) | Status transitions for every entity plus sequence diagrams for every required flow | Complete |
| [`docs/TELEGRAM_LIMITATIONS.md`](docs/TELEGRAM_LIMITATIONS.md) | Verified capability matrix and honest-claim rules | Complete |
| [`docs/LOCALIZATION.md`](docs/LOCALIZATION.md) | RU/EN policy, message IDs, gettext/Babel pipeline, action registry, CI checks | Complete |
| [`docs/SECURITY.md`](docs/SECURITY.md) | Threat model, authorization, secrets, financial/Web App security, retention, incidents | Complete |
| [`docs/TEST_PLAN.md`](docs/TEST_PLAN.md) | 45 acceptance scenarios, verifier matrix, concurrency/localization/security/ops tests | Complete |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | 50 accepted decisions, 20 open owner decisions with safe defaults, risks | Complete |
| [`docs/PHASE0_DEPENDENCY_VERIFICATION.md`](docs/PHASE0_DEPENDENCY_VERIFICATION.md) | Exact verified versions, commands, live test record, image digests | Complete |
| `PROGRESS.md` | This status file | Complete |

### 3.1 Phase 0 audit corrections (19 November 2026)

The independent architecture audit (A1–A12) was applied without restarting Phase 0. No business code was written.

| ID | Correction | Files |
|---|---|---|
| A1 | Replaced the generic negative `platform_treasury` with `platform_fee_revenue`, `marketing_budget`, `referral_payable`, `referral_expense`, and audited `platform_adjustment`; added funded/accrued referral postings and reconciliation | `ECONOMY.md`, `DATA_MODEL.md`, `ARCHITECTURE.md`, `STATE_FLOWS.md`, `DECISIONS.md`, `PRODUCT_SPEC.md`, `SECURITY.md`, `TEST_PLAN.md` |
| A2 | Stars refund is now a locked, reserved, idempotent saga with `refund_pending`/`reconciling`, `refund_escrow`, and `getStarTransactions` reconciliation | `ECONOMY.md`, `DATA_MODEL.md`, `STATE_FLOWS.md`, `SECURITY.md`, `TELEGRAM_LIMITATIONS.md`, `TEST_PLAN.md` |
| A3 | Added campaign `draining`; `completed` requires zero outstanding reservations; automatic vs human recovery rules | `STATE_FLOWS.md`, `DATA_MODEL.md`, `ECONOMY.md`, `PRODUCT_SPEC.md`, `DECISIONS.md` |
| A4 | Unified Start → Create Attempt → Reserve → Verify → Settle/Release for all seven task types; no reservation on card view | `STATE_FLOWS.md`, `ECONOMY.md`, `DATA_MODEL.md`, `ARCHITECTURE.md`, `TEST_PLAN.md` |
| A5 | Stable operation-ID idempotency keys; funding/refund/admin operation tables; no counters or timestamps in keys | `ECONOMY.md`, `DATA_MODEL.md`, `ARCHITECTURE.md` |
| A6 | Ledger `draft → posted`, two deferred triggers, ≥2 non-zero entries, zero sum, one currency, immutable posted rows, negative tests | `ECONOMY.md`, `DATA_MODEL.md`, `ARCHITECTURE.md`, `TEST_PLAN.md` |
| A7 | `task_attempt → 0..1 completion`; `attempt_id` non-null unique; reversal is a status plus compensating transaction | `DATA_MODEL.md`, `STATE_FLOWS.md` |
| A8 | `update_id` is delivery-only with 30-day retention; financial identity uses charge/attempt/cheque/user IDs | `DATA_MODEL.md`, `ECONOMY.md`, `TELEGRAM_LIMITATIONS.md`, `DECISIONS.md` |
| A9 | Retention range unified to 1–30 days in UI, domain, database, state flows, tests, docs | `DATA_MODEL.md`, `PRODUCT_SPEC.md`, `DECISIONS.md` |
| A10 | Private invite links stored encrypted + fingerprinted, masked in UI, never logged, replaceable/revocable | `DATA_MODEL.md`, `SECURITY.md`, `TELEGRAM_LIMITATIONS.md`, `DECISIONS.md` |
| A11 | Deleted/unavailable channel posts: best-effort checks, pause/unavailable path, no instant-detection promise, attempt resolution and release rules | `TELEGRAM_LIMITATIONS.md`, `STATE_FLOWS.md`, `PRODUCT_SPEC.md` |
| A12 | `PROGRESS.md` verified present at the repository root and updated here; no claim is made about a missing file | `PROGRESS.md` |

Referral policy is unchanged: 10% of the settled performer reward by default. It is now funded explicitly rather than through a negative treasury.

---

### 3.2 Phase 1 implementation (19 November 2026)

Phase 1 added the repository and infrastructure skeleton. It intentionally contains no business behaviour.

| Area | Files |
|---|---|
| Git baseline | `.gitignore`, root commit `de54409` (`docs: finalize Phase 0 architecture and financial invariants`) |
| Python and dependencies | `pyproject.toml`, `uv.lock`, `.python-version` managed by `uv` (Python 3.14.10) |
| Package skeleton | `src/pr_point/{bot,workers,core,infrastructure,domain,application,api}`, `pr_point` version `0.1.0` |
| Configuration | `src/pr_point/core/config.py` (typed settings, `SecretStr`, bounds, safe summary), `.env.example` |
| Logging | `src/pr_point/core/logging.py` (JSON/text, token/DSN/invite-link/cheque redaction) |
| Localization | `src/pr_point/core/{i18n,locales}.py`, RU/EN `.po` and compiled `.mo`, placeholder-parity test |
| Bot bootstrap | `src/pr_point/bot/app.py`, `__main__.py` (`--check`, `--version`, exit codes 0/1/2/3/4/130) |
| Worker bootstrap | `src/pr_point/workers/runtime.py`, `__main__.py` (heartbeat, `--check`) |
| Health | `src/pr_point/core/health.py` (`/healthz`, `/readyz`), Compose health checks |
| Infrastructure adapters | `src/pr_point/infrastructure/{db,redis}.py` (ping/close only, no models) |
| Compose | `compose.yaml` (PostgreSQL 18.7, Redis 8.10.3, `app` profile for bot/worker) |
| Container | `Dockerfile` (digest-pinned, non-root, compile catalogs), `.dockerignore` |
| Tests | `tests/` — 57 tests, including live PostgreSQL/Redis smoke tests |
| CI | `.github/workflows/ci.yml` (lock check, Ruff, format, pytest with services) |
| Documentation | `README.md`, `docs/DEPLOYMENT.md`, this file |

**Architecture boundary.** `bot`, `workers`, `core`, and `infrastructure` are placeholders for later layers. There are no domain entities, SQLAlchemy models, Alembic revisions, repositories, handlers, callback data, FSM business states, or background jobs. The dispatcher has no routers.

**Verified acceptance evidence (19 November 2026):**

| Check | Command | Result |
|---|---|---|
| Interpreter | `uv run python -c "import sys; print(sys.version)"` | `3.14.10` |
| Lock is current | `uv lock --check` | exit 0 |
| Lint | `uv run ruff check .` | exit 0 |
| Format | `uv run ruff format --check .` | exit 0 (44 files) |
| Tests (host) | `uv run pytest -q` | 55 passed, 2 skipped (no DB/Redis URLs) |
| Tests (live deps) | `uv run pytest -q` with test URLs | 57 passed |
| Bot check | `docker run --rm pr-point:phase1 pr-point-bot --check` | exit 2 without token, exit 0 with valid-shaped token |
| Worker check | `docker run --rm pr-point:phase1 pr-point-worker --check` | exit 0 |
| Rejected token | bot with syntactically valid fake token | exit 3, `Telegram rejected BOT_TOKEN` |
| Worker heartbeat | Redis `GET pr_point:worker:heartbeat` | ISO timestamp present |
| Graceful shutdown | `docker stop -t 30` on worker | exit 0, logs `worker.stopped` |
| Compose lifecycle | `docker compose up -d`, `restart`, `down` | all exit 0 |
| Compose app profile | `docker compose --profile app config --quiet` | exit 0 |
| Image build | `docker build -t pr-point:phase1 .` | exit 0 |

**Phase boundary.** Phase 1 stops here. Phase 2 adds Alembic, business tables, and the wallet/ledger service; Phase 3 adds users, `/start`, RU/EN handlers, and the ReplyKeyboard registry. No Phase 2 work has started.

---

### 3.3 Phase 2 implementation (19 November 2026)

Phase 2 implemented the database foundation and the financial ledger. It contains no Telegram handler, campaign wizard, cheque activation, Stars invoice, referral screen, admin UI, or unrelated business logic.

**Scope delivered**

| Requirement | Implementation |
|---|---|
| Async SQLAlchemy infrastructure | `infrastructure/db/base.py`, `engine.py`, `mixins.py`; naming convention and `Identity(always=True)` integer keys |
| Alembic plus initial migration | `alembic.ini`, `migrations/env.py`, `migrations/versions/596c41844c6d_initial_schema.py` |
| Approved models and constraints | 38 tables split across `infrastructure/db/models/*.py`, matching `DATA_MODEL.md` §18 order |
| Wallet accounts | `wallet_accounts` with one row per `(owner_type, owner_id, account_type, currency)` |
| Immutable double-entry ledger | `ledger_transactions` + `ledger_entries`; deferred shape trigger; immutable posted rows |
| `draft → posted` lifecycle | Draft insert, entries, then status update in one unit of work; commit-time validation |
| Idempotent operations | Unique `idempotency_key` with `ON CONFLICT DO NOTHING` and stored-plan comparison |
| Locking and conditional updates | `SELECT … ORDER BY id FOR UPDATE` on every account in the posting; balance rule checked under the lock |
| Reconciliation | `infrastructure/db/reconciliation.py`, read-only invariant checks |
| Referral accounting | `infrastructure/db/referral.py`: carry, funded payout, unfunded accrual, later settlement, reversal |

**Tables created (38).** `levels`, `users`, `user_preferences`; `wallet_accounts`, `ledger_transactions`, `ledger_entries`; `campaigns`, `campaign_funding_operations`, `campaign_refund_operations`, `campaign_countries`, `tasks`, `auto_campaigns`, `auto_campaign_posts`; `task_attempts`, `task_submissions`, `task_completions`, `user_hidden_tasks`; `cheques`, `cheque_claims`; `star_packages`, `star_orders`, `star_refund_operations`, `payment_events`, `fee_waivers`; `referral_rewards`, `referral_carries`; `managed_chats`, `mandatory_subscription_configs`, `mandatory_subscription_items`, `mandatory_subscription_check_runs`; `reports`, `support_tickets`, `admin_audit_logs`, `admin_operations`; `settings`, `setting_history`, `notification_outbox`, `processed_updates`.

**Migration history**

```text
596c41844c6d  initial schema  (down_revision = None)
```

The revision creates native enum types first, then tables/indexes/constraints, then five trigger functions and six triggers, then seed rows: six `system` wallet accounts, five levels, and 11 `economy.*` settings. `downgrade base` removes triggers, tables, and enum types and leaves only `alembic_version`.

**Wallet account types and sign rules**

| Account type | Owner | Balance rule |
|---|---|---|
| `user_available` | user | `>= 0` |
| `campaign_escrow` | campaign | `>= 0` |
| `attempt_escrow` | attempt | `>= 0` |
| `cheque_escrow` | cheque | `>= 0` |
| `refund_escrow` | star order | `>= 0` |
| `platform_fee_revenue` | system | `>= 0` |
| `marketing_budget` | system | `>= 0` |
| `referral_payable` | system | `>= 0` |
| `referral_expense` | system | `<= 0` |
| `platform_adjustment` | system | unrestricted (audited admin ops) |
| `payment_clearing` | system | unrestricted (external settlement) |

The rules are enforced twice: `ck_wallet_accounts_signed_balance_rule` in PostgreSQL and `balance_allowed()` in `domain/ledger.py`, so a caller gets a domain error rather than a raw constraint failure.

**Transaction lifecycle.** `WalletLedgerService.post()` inserts the transaction as `draft`, locks all referenced accounts in ascending id order, applies signed amounts to the materialized `wallet_accounts.balance`, inserts `ledger_entries` with `balance_after`, then sets `status='posted'` and `posted_at`. The service never commits. `UnitOfWork` commits or rolls back; two deferred constraint triggers fire at commit:

- `ledger_transaction_shape` (on `ledger_entries`) and `ledger_transaction_posted_valid` (on `ledger_transactions`) require at least two entries, at least two non-zero entries, `SUM(amount) = 0`, one currency, and only `active` accounts;
- `ledger_posted_immutable`, `ledger_entries_immutable`, and `ledger_entries_draft_only` reject edits, deletes, and late entry inserts.

**Idempotency design.** Every posting carries a persisted-operation key, e.g. `campaign_fund:{campaign_id}:{funding_operation_id}`, `task_attempt_reserve|settlement|release:{attempt_id}`, `cheque_claim:{cheque_id}:{user_id}`, `stars_payment:{telegram_payment_charge_id}`, `referral_settlement:{reward_id}:{payout_operation_id}`, `admin_adjustment:{admin_operation_id}`. A duplicate key returns the original transaction id and `created=False` only if the stored operation type, reference, and sorted `(account_id, amount)` plan are identical; otherwise `IdempotencyConflictError`. A draft left by a crashed attempt cannot be silently reused as posted.

**Posting examples (exact, integer Points)**

```text
Top-up 100:            payment_clearing -100, user_available +100
Settle gross 100:      attempt_escrow -100, user_available +90, platform_fee_revenue +10
Referral accrual 9:    referral_expense -9, referral_payable +9
Referral settlement 9: marketing_budget -9, referral_expense +9,
                       referral_payable -9, user_available(referrer) +9
```

Each example is asserted in `tests/test_ledger_postgres.py`.

**Reconciliation checks** (`ReconciliationService.run()`): account balance vs entry sum, posted transaction shape, orphan entries, prohibited negative balances, referral reward status consistency, `referral_payable` vs accrued reward sum, `referral_expense` vs negative accrued sum, campaign funding identity, cheque escrow/claims identity, and missing Stars top-up/refund transactions. It reports issues and never auto-corrects.

**Verified evidence (19 November 2026, live PostgreSQL 18.7 / Redis 8.10.3)**

| Check | Command | Result |
|---|---|---|
| Lint | `uv run ruff check .` | exit 0 |
| Format | `uv run ruff format --check .` | exit 0 (68 files) |
| Lock | `uv lock --check` | exit 0 |
| Fresh migration | `alembic upgrade head` on empty `prpoint_test` | exit 0; 38 tables + `alembic_version`, 6 triggers, 6 system accounts, 5 levels, 11 settings |
| Downgrade | `alembic downgrade base` in migration test | exit 0; only `alembic_version` remains, 0 enum types |
| Metadata drift | `uv run alembic check` | `No new upgrade operations detected.` |
| Full suite with live dependencies | `uv run pytest -q` | 84 passed |
| Suite without live URLs | `uv run pytest -q` | 55 passed, 29 skipped (`PR_POINT_TEST_DATABASE_URL` / `PR_POINT_TEST_REDIS_URL` absent) |
| Concurrency, repeated | `pytest -k concurrent` × 5 | 2 passed each run, 5/5 |

**Concurrency results.** Two simultaneous 60-Point debits against a 100-Point account produced exactly one posting and one `InsufficientBalanceError`; final balances were 40 and 60. Two simultaneous 100-Point reservations against a single 100-Point campaign escrow produced exactly one reservation; campaign escrow 0, attempt escrows 100 and 0. Both scenarios pass repeatedly because accounts are locked in ascending id order and the balance rule is re-evaluated after the lock.

**Required negative and failure tests (all passing, real PostgreSQL, never SQLite)**

- valid balanced transaction posts and nets to zero;
- posted transaction with no entries, one entry, an unbalanced pair, or two currencies is rejected;
- zero-amount entries and a single non-zero entry are rejected;
- posted transaction and entry updates/deletes are rejected; entries cannot be appended to a posted transaction;
- duplicate idempotency key returns the same transaction and does not duplicate balances;
- reusing a key with a different entry plan raises `IdempotencyConflictError`;
- insufficient balance leaves no transaction and no balance change;
- frozen or non-`PTS` account posting is rejected;
- account type/owner type mismatch and non-`PTS` accounts are rejected;
- rollback after an injected application exception restores all state;
- an invalid row inserted in the same unit of work makes the whole commit fail and rolls back the posting;
- reconciliation accepts a correct ledger and detects injected drift and referral liability drift.

**Changed files in Phase 2**

```text
pyproject.toml                                    (exclude migrations/versions from Ruff)
alembic.ini
migrations/env.py
migrations/script.py.mako
migrations/versions/596c41844c6d_initial_schema.py
src/pr_point/domain/enums.py
src/pr_point/domain/ledger.py
src/pr_point/infrastructure/db.py                 (deleted; replaced by the package)
src/pr_point/infrastructure/db/__init__.py
src/pr_point/infrastructure/db/base.py
src/pr_point/infrastructure/db/engine.py
src/pr_point/infrastructure/db/mixins.py
src/pr_point/infrastructure/db/ledger.py
src/pr_point/infrastructure/db/referral.py
src/pr_point/infrastructure/db/reconciliation.py
src/pr_point/infrastructure/db/unit_of_work.py
src/pr_point/infrastructure/db/models/*.py
tests/conftest.py
tests/db_helpers.py
tests/test_ledger_postgres.py
tests/test_migration_postgres.py
.github/workflows/ci.yml                          (explicit migration step)
README.md, docs/DEPLOYMENT.md, docs/DECISIONS.md  (ADR-058…ADR-063)
PROGRESS.md
```

**Known limitations recorded for later phases**

- `campaign_status_events` is referenced in the documents but absent from the table catalogue; not created (ADR-063).
- Enum value changes need explicit `ALTER TYPE` migrations; autogenerate does not manage them.
- `WalletLedgerService` provides posting primitives, not the full campaign/attempt/cheque/payment workflows; those arrive with their phases.
- Referral `create_reward` relies on the unique `completion_id` to prevent double accrual; a concurrent duplicate raises an integrity error that the caller must treat as already-processed.
- No retention or purge job exists yet for `processed_updates`/`notification_outbox`; the schema carries the required fields.
- Reconciliation is a callable service, not yet a scheduled worker job.
- Balance drift cannot be auto-repaired by design; it must become an incident.

### 3.4 Phase 2 review corrections and Phase 3 implementation (19 November 2026)

**Part A — documentation corrections**

- One canonical negative-balance rule now appears in `DATA_MODEL.md`: only `payment_clearing` and the audited `platform_adjustment` clearing account may be negative; `referral_expense` keeps its `<= 0` convention.
- Fee-waiver timing is defined once: the attempt snapshots the base fee policy at creation; eligibility is resolved at settlement from `settled_at` and active `fee_waivers`; the completion stores the applied rate, at most one waiver, and final amounts (ADR-064). The default waiver is a time window, not a single-use token.
- `campaign_status_events` is not created; automatic transitions are logged, administrative changes go to `admin_audit_logs` (ADR-063).
- Stale Phase 0 implementation-status claims were replaced with design/implemented/tested/planned/limitation wording in `ARCHITECTURE.md`, `DATA_MODEL.md`, `ECONOMY.md`, `STATE_FLOWS.md`, `PRODUCT_SPEC.md`, `LOCALIZATION.md`, `SECURITY.md`, and `DECISIONS.md`.
- `DATA_MODEL.md` §18 now describes the migration actually shipped in `596c41844c6d`.

**Part B — additional Phase 2 integrity tests**

Added `tests/test_ledger_integrity_postgres.py` (real PostgreSQL):

- Referral carry concurrency with a first insert and with an existing carry row; expected totals are computed independently from integer arithmetic, and exactly one carry row remains.
- Wallet ownership integrity: `owner_type` cannot be mutated, owner types produce distinct identities, duplicate creation is idempotent, and a cross-type account combination is rejected.
- `balance_after` equals the running account balance for every entry and matches the final wallet balance.
- Idempotency under concurrency: same key/same plan posts once, same key/different plan has exactly one winner, and different operation IDs post twice.
- `test_migration_postgres.py` now also re-runs `upgrade head` and executes `alembic check` after a fresh migration.

**Part C — Phase 3 implementation**

```text
src/pr_point/application/users.py                  registration, start payload, locale, profile
src/pr_point/bot/menu.py                           approved action registry and ReplyKeyboard
src/pr_point/bot/callbacks.py                      opaque callbacks + ownership/staleness checks
src/pr_point/bot/screens.py                        account/language renderers and inline keyboards
src/pr_point/bot/middlewares/user_context.py       load users by Telegram ID; never create here
src/pr_point/bot/middlewares/i18n.py               use the persisted locale for the update
src/pr_point/bot/handlers/start.py                 idempotent /start and deep-link parsing
src/pr_point/bot/handlers/menu.py                  menu routing, account, language
src/pr_point/bot/handlers/common.py                profile loader and expired-callback response
src/pr_point/core/i18n.py                          explicit-locale translate() helper
src/pr_point/bot/app.py                            middleware/router wiring with optional DB
src/pr_point/locales/{ru,en}/LC_MESSAGES/messages.*  Phase 3 copy
tests/test_users_postgres.py                       real-PostgreSQL registration/profile/concurrency
tests/test_start_flow.py                           unit + handler tests
tests/test_ledger_integrity_postgres.py            Phase 2 review tests
tests/test_migration_postgres.py                   repeatability and alembic check
```

Behaviour:

- Registration happens only through `/start`. Repeated starts update Telegram profile fields and `last_seen_at`, never duplicate the row, never rebind a referral, and never reset a manual locale.
- Locale precedence is persisted `users.locale` → Telegram `language_code` on first registration → `ru`. A manual choice sets `locale_source='manual'` and is never overwritten.
- `ref_<opaque>` and `cheque_<opaque>` payloads are bounded and parsed. A referral binds only on first registration, never to self, and creates no reward. A cheque payload produces an explicit "not supported" notice and claims nothing.
- The persistent menu uses the approved 8 actions with a language-neutral registry; only **My Account** is implemented. Other actions answer with a localized "not available in this build" message, so no button pretends to work.
- Account data is read from PostgreSQL only: internal ID, Telegram identity, locale, Premium flag, available Points, level, completed count, and next level.
- Inline callbacks carry a screen, owner Telegram ID, and issue timestamp. A foreign owner or a callback older than 15 minutes is rejected with an expiry notice and a refreshed menu; callback data never selects the account or an amount.
- Language changes persist to `users.locale` and re-render the screen in the new locale.

**Verification (executed 19 November 2026)**

| Check | Result |
|---|---|
| `uv run ruff check src tests` | passed |
| `uv run ruff format --check src tests` | passed |
| `uv run pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **135 passed** |
| New Phase 3/Part B tests | 42 passed |
| Real-PostgreSQL concurrency tests | passed |
| Live Telegram UX (real bot token, real chat) | **not performed — no credentials used** |

**Known Phase 3 limitations**

- No Redis locale cache; every update reads `users.locale` from PostgreSQL. Redis loss therefore cannot change behaviour, but the documented cache optimization is still pending.
- Menu sections other than My Account are intentionally unavailable.
- The profile shows the available balance; reserved Points, campaign counts, and referral counts are deferred with their workflows.
- No rate limiting, admin authorization, or Web App `initData` validation exists yet.

---



### 3.5 Phase 4 implementation (19 November 2026)

**Scope delivered — channel and group subscription tasks only**

```text
src/pr_point/application/earn.py            listing, eligibility, preflight, attempt+reserve, hide/report, country
src/pr_point/application/verification.py    separate channel/group verifiers over getChatMember
src/pr_point/application/settlement.py      atomic settlement, fee waiver, referral, exactly-once release, expiry
src/pr_point/application/chat_access.py     my_chat_member permission-loss pausing and owner notice
src/pr_point/application/outbox.py          idempotent outbox insert and locked retry processor
src/pr_point/infrastructure/telegram.py     aiogram gateway + method/context error classification
src/pr_point/infrastructure/rate_limit.py   Redis fixed-window limiter (fail-closed)
src/pr_point/infrastructure/notifications.py localized outbox delivery over aiogram
src/pr_point/bot/handlers/earn.py           Earn screens, Start/Check, hide/report, my_chat_member
src/pr_point/bot/callbacks.py               signed Earn/task/report/country callbacks
src/pr_point/bot/screens.py                 localized Earn/list/card/country/report renderers
src/pr_point/bot/handlers/__init__.py       router registration and FSM routing
src/pr_point/bot/app.py                     limiter/gateway injection and allowed_updates
src/pr_point/workers/runtime.py             expiry + outbox jobs each worker cycle
tests/test_earn_postgres.py                 real-PostgreSQL lifecycle, concurrency, settlement, release
tests/test_earn_flow.py                     handler flow with a controlled mocked gateway
tests/test_verification.py                  mocked-Telegram state/error matrix
tests/test_rate_limit.py                    fake and real Redis limiter tests
tests/test_earn_ui.py                       RU/EN screens, callbacks, stale/foreign/spam rejection
tests/test_notifications.py                 localized outbox rendering and failure safety
```

**Behaviour**

- Earn has separate **Channels** and **Groups** categories with real eligibility counts, stable ordering, page/per-page display, category-specific empty states, Back, and Main Menu. Only subscription task types appear; later types are not invented.
- Viewing a card never reserves funds. **Start** runs an explicit preflight (task/campaign status, capacity, campaign escrow, self-task, prior completion, active attempt, Premium, country, target chat/type) and only then calls Telegram.
- Membership is checked before attempt creation. An already-subscribed user is rejected without a reservation. `member`, `administrator`, and `creator` pass; `restricted` passes only with `is_member=true`; `left`/`kicked` do not pay.
- The attempt and its gross reservation are created in one transaction under task/campaign locks. The attempt snapshots the base fee policy, fee rate, performer share, and verifier context. A repeated Start returns the existing active attempt and never posts a second reserve.
- Settlement locks the attempt, task, campaign, and wallet accounts; re-checks ownership, status, capacity, and reservation; resolves the fee waiver at `settled_at`; uses integer math; writes a balanced ledger transaction, one completion, task/campaign updates, the 10% referral reward (funded or accrued), and outbox events; then commits.
- Permanent verification failures close the attempt and release the reservation exactly once back to campaign escrow. Temporary failures (429, network, 5xx) are recorded but never release, close, pause, or reward; the attempt stays recoverable until expiry.
- Expired attempts are released back to campaign escrow by both Check and the worker expiry job. Draining campaigns accept no new attempts but outstanding attempts may settle or release; `completed` is only set after capacity is reached.
- `my_chat_member` is explicitly subscribed. Confirmed admin/access loss pauses affected active/draining campaigns and tasks with `pause_reason=bot_lost_admin`, notifies the owner through the outbox, and preserves reservations. Restoration updates access metadata but never auto-resumes.
- Telegram errors are classified by method and message context; a generic 400/403 is not automatically treated as permission loss.
- Hide is idempotent through `user_hidden_tasks` and changes no money or task state. Report records a localized reason and optional bounded comment, prevents rapid duplicates, and confirms submission. There is no moderation dashboard.
- Country targeting uses the stored, explicitly selected `users.country_code`; no geolocation is inferred. Telegram Premium eligibility uses the stored attribute.
- Start, Check, report, hide, and callback paths are guarded by configurable Redis fixed-window limits. PostgreSQL remains authoritative; Redis failure fails closed for uncontrolled Telegram actions.
- Private invite URLs (`/+…`, `/joinchat/…`, invite query parameters) are treated as secrets: never turned into buttons, never logged, and never generated.
- The worker runs expiry and outbox delivery each cycle; delivery failures only change outbox retry state.

**Verification (executed 19 November 2026)**

| Check | Result |
|---|---|
| `uv sync --frozen` | passed (lock unchanged) |
| `ruff check src tests` / `ruff format --check src tests` | passed |
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **210 passed** |
| Real-PostgreSQL Earn tests | 27 passed, including repeated reservation/capacity concurrency |
| Real Redis limiter test | passed |
| `alembic check` | no new upgrade operations |
| Live Telegram membership verification | **not executed — no bot token/controlled chat available** |
| Mocked Telegram verification | executed; explicitly not equivalent to live verification |

**Known Phase 4 limitations**

- No live Telegram test was possible. The manual staging checklist is in `docs/TEST_PLAN.md` §15.
- Retention tasks pay at settlement; the multi-day retention hold from the specification remains a later capability.
- Campaigns are read from existing Phase 2 records only; no campaign creation/wizard or advertiser UI exists.
- Private invite links are hidden rather than delivered to workers; this phase explicitly does not generate invite links.
- No referral dashboard, admin reports UI, or public statistics.

### 3.6 Phase 5 implementation (23 November 2026)

**Scope delivered — timed public-post views only**

```text
src/pr_point/domain/policies.py              view delay bounds: 1–300 s, default 10
src/pr_point/application/earn.py             view_post category, public post URL validation, card, start, hide guard
src/pr_point/application/view_post.py        HMAC ownership/gate/freshness validation and confirmation settlement
src/pr_point/application/settlement.py       defensive confirm_after guard in the shared settlement path
src/pr_point/application/clock.py            Clock port and PostgreSQL clock_timestamp() implementation
src/pr_point/core/security.py                HMAC-SHA256 view-confirmation token
src/pr_point/bot/callbacks.py                ownerless vc callback with 16-hex HMAC token and early freshness check
src/pr_point/bot/screens.py                  View posts home/card, delay/remaining/disclaimer, confirm button
src/pr_point/bot/handlers/earn.py            view-post Start/confirm wiring, DB-clock button issue time, rate limits
src/pr_point/core/config.py                  VIEW_CONFIRM_SECRET, delay bounds, production validation
tests/test_view_post.py                      unit, mocked-Telegram, real PostgreSQL, concurrency, expiry
```

**Behaviour**

- Earn has a separate **View posts** category with a real eligible count, stable newest-first pagination, an active-attempt access path, and a category-specific empty state. Channels and Groups are unchanged.
- Only public `t.me/<username>/<message_id>` post targets with timed confirmation on both campaign and task are listed. Invite, `/c/`, fragment-bearing, credential-bearing, non-standard-port, non-Telegram, malformed, and non-timed targets are excluded and rejected by Start.
- Cards show the title, public post link, instructions, net reward, honest timed-confirmation verification text, minimum delay, retention information, Premium/country targeting, status, and the type-specific action. Opening a card reserves nothing and creates no attempt.
- **Start** validates task/campaign status, capacity, campaign escrow, owner, prior completion, active attempt, Premium, declared country, publication target, public URL shape, and timed-confirmation mode. It then creates the attempt and gross reservation in one transaction with locks. Repeated or concurrent Start returns the existing attempt and reserves once.
- The attempt persists `started_at`, `confirm_after`, `expires_at`, the unique nonce, and a `required_delay_seconds` snapshot. The default is 10 seconds, configurable by `VIEW_POST_CONFIRM_DELAY_SECONDS`; deployment and task delays must be integers in the 1–300 second range and fit inside the attempt TTL. Invalid values are rejected before an attempt or reservation is created. No handler sleeps and no client timestamp is accepted.
- The `I Viewed It` callback uses a dedicated `vc` prefix with the attempt id, a 16-hex HMAC token, page, and issue time. The button's issue time is read from PostgreSQL. The token is HMAC-SHA256 over `view_confirm:v1:<attempt_id>:<user_id>:<nonce>:<issued>` with `VIEW_CONFIRM_SECRET`, compared using `hmac.compare_digest()`. The service derives ownership from the authenticated update and checks attempt ownership, token, callback freshness against the database clock (900-second maximum age, 60-second future skew), status, expiry, reservation, task type, and `clock_timestamp() >= confirm_after` before settlement. The handler-level freshness check is only an early rejection. A stale, excessively future-dated, modified, or expired callback raises `view_callback_stale` before any settlement or release branch. A missing `confirm_after` raises `view_gate_missing` and fails closed; a missing secret rejects Start and confirmation.
- Early confirmation returns the remaining whole seconds and preserves the attempt and reservation. Confirmation after expiry releases exactly once and returns a localized expired result. Duplicate or reprocessed expiry is harmless.
- Valid confirmation runs through the Phase 4 settlement service, which re-checks `confirm_after` defensively and preserves waiver-at-settlement, the 10% referral reward, idempotency keys, integer math, and balanced immutable ledger entries. No second money system was added.
- Hide is refused while an active attempt exists (`hide_blocked_active`) so a funded reservation cannot be stranded. There is no silent Next auto-start.
- Start and confirmation use configurable Redis fixed windows and fail closed, like the existing Earn entry points.
- Full RU/EN copy covers the home count/button, category, list/empty state, card fields, start, remaining time, success, duplicate, early, expired, invalid token, and hide-blocked errors. Placeholder and message-ID parity are enforced by tests.
- Advertiser-requested retention is displayed honestly as information only and is **not** enforced or held in Phase 5.

**Verification (executed 23 November 2026)**

| Check | Result |
|---|---|
| `ruff check src tests` | passed |
| Full `pytest -q` with PostgreSQL 18.7 / Redis 8.10.3 | **223 passed** |
| Unit — URL/token/state/callback freshness | passed |
| Mocked-Telegram view-post handler flow | passed |
| Real PostgreSQL — listing, Start/reservation, settlement, expiry, duplicate, hide guard | passed |
| Real PostgreSQL — concurrent confirmations settle exactly once | passed |
| Real Redis — rate-limit fixed windows, including confirmation | passed |
| `alembic check` | no new upgrade operations |
| Live Telegram view-post interaction | **not executed — no bot token/controlled public post available** |
| Mocked Telegram verification | executed; explicitly not equivalent to live verification |

**Known Phase 5 limitations**

- No live Telegram test was possible. The view-post staging checklist is in `docs/TEST_PLAN.md` §16.2.
- Retention is display-only; the multi-day retention hold remains a later capability.
- No campaign creation/wizard or advertiser UI exists; view-post campaigns are read from existing records.
- No reaction, bot-action, Web App, Boost, cheque, Stars, referral-dashboard, admin, or public-statistics work was added.
- The actual Git HEAD at Phase 5 start was `e4589d8` (Phase 4), not the `fb37c97` referenced in the prompt; history was preserved rather than rewritten.

### 3.7 Phase 5 correction pass (24–25 November 2026)

**Starting HEAD:** `48758f5` (`feat: implement timed view-post tasks`). One focused correction commit follows; no history was rewritten.

**Corrections applied**

- **Fail-closed gate.** A `VIEW_POST` attempt with `confirm_after IS NULL` now raises `view_gate_missing` in both `SettlementService.settle_attempt` and `ViewPostService.confirm` before any status, completion, reward, fee, referral, ledger, or release mutation. The attempt and its reservation remain intact; a separate valid release is still required.
- **Authoritative database time.** Added `application/clock.py` with a `Clock` port and `DatabaseClock` using `SELECT clock_timestamp()`. Attempt creation, `confirm_after`, `expires_at`, confirmation, settlement, expiry, release, card remaining time, listing expiry, and hide timestamps use it. Service methods no longer accept production `now=` overrides; tests inject `FixedClock`.
- **Real HMAC authentication.** Added `core/security.py`. The `vc` callback now contains attempt id, 16-hex HMAC token, page, and issue time. The token binds attempt, authenticated user, stored nonce, and issue time with a server-side `VIEW_CONFIRM_SECRET`, and is checked with `hmac.compare_digest()`. Ownership is derived from the authenticated update. The packed payload stays under Telegram's 64-byte limit even with large ids.
- **Delay policy.** Constants are minimum 1, maximum 300, default 10 seconds. Settings, task `verifier_config`, Start, and card resolution use the same integer range; booleans and other non-integers are rejected. A delay that cannot fit inside the attempt TTL is rejected before an attempt or reservation exists. The persisted `required_delay_seconds` snapshot is immutable for the attempt.
- **Secret handling.** `VIEW_CONFIRM_SECRET` must be at least 32 characters and is required in production. Missing values fail closed for view-post Start and confirmation; the secret is redacted from summaries and never rendered.
- **Copy and locales.** Added `earn.error.view_gate_missing` in RU/EN and recompiled both catalogs.

**Verification (executed 25 November 2026, Python 3.14.10)**

| Check | Result |
|---|---|
| Python runtime | 3.14.10 |
| PostgreSQL / Redis | 18.7 / 8.10.3 |
| `uv lock --check` | passed |
| `uv sync --frozen --all-extras` | passed |
| `pybabel compile` | passed |
| `ruff check` and `ruff format --check` | passed |
| `alembic check` | no new upgrade operations |
| Full `pytest -q` | **232 passed** |
| Live Telegram view-post interaction | **not executed — no bot token/controlled public post available** |

The local Windows application-control policy blocks the unsigned SQLAlchemy C-extension DLLs; the run used SQLAlchemy's supported pure-Python fallback while native `asyncpg`, `pydantic-core`, and `greenlet` extensions loaded normally. This does not change production behaviour.

**Correction-pass regression coverage**

- NULL gate: settlement and confirmation fail closed; no completion, fee, reward, referral, or ledger row; attempt stays `STARTED`; attempt and campaign escrow unchanged.
- Token authentication: valid, modified, malformed, wrong attempt, wrong user, changed issue time, missing secret, stale callback, and 64-byte payload bound.
- Delay policy: default 10, boundaries 1 and 300, rejection of 0, 301, strings, booleans, and a delay that does not fit the TTL; immutable snapshot survives task-config edits.
- Shared settlement, expiry, release, concurrency, waiver, referral, and balanced-ledger regressions on real PostgreSQL.

**Still out of scope:** retention hold, live Telegram verification, and all Phase 6+ work.

### 3.8 Callback-freshness follow-up (25 November 2026)

**Starting HEAD:** `d8477a6` (`fix: harden timed view-post confirmation`). One focused follow-up commit; no history was rewritten.

**Focus:** callback freshness is now an application-layer invariant, not a handler-only check.

- `ViewPostService.confirm()` compares the callback `issued` value with the authoritative PostgreSQL `clock_timestamp()` after authenticating the HMAC. It accepts only `-60 <= now - issued <= 900` seconds and raises `view_callback_stale` otherwise. The check runs before status handling, so stale or overly future callbacks cannot produce a settlement, release, duplicate, or expired result.
- The confirmation keyboard now receives its `issued` value from the same `DatabaseClock` when the card is rendered, so generation and validation share one time source. `bot/callbacks.py` keeps its cheap `time.time()` check as an optional early rejection.
- The shared window constants moved to `domain/policies.py` (`STALE_CALLBACK_SECONDS = 900`, `MAX_CALLBACK_FUTURE_SKEW_SECONDS = 60`) so the bot and application layers cannot drift.
- Added `earn.error.view_callback_stale` in RU/EN and recompiled both catalogs.
- No change to financial architecture, HMAC binding, fee/referral rules, timer policy, or the attempt lifecycle.

**Verification (executed 25 November 2026, Python 3.14.10, PostgreSQL 18.7, Redis 8.10.3)**

| Check | Result |
|---|---|
| `uv lock --check`, `uv sync --frozen --all-extras` | passed |
| `pybabel compile` | passed |
| `ruff check` and `ruff format --check` | passed |
| `alembic check` | no new upgrade operations |
| Targeted view/config/Earn suites | 77 passed |
| Full `pytest -q` | **234 passed** |
| Live Telegram view-post interaction | **not executed — no bot token/controlled public post available** |

**New regression coverage**

- Unit boundaries: age exactly 900 s and future skew exactly 60 s are accepted; 901 s and 61 s are rejected.
- Application service on real PostgreSQL: stale and excessively future-dated callbacks with valid HMACs are rejected with no completion and no `attempt_settle` ledger transaction; the attempt stays `STARTED` and its escrow stays intact.
- Boundary acceptance: an exactly 900-second-old callback settles once; an exactly 60-second-future callback on the settled attempt returns a duplicate result with no second completion or transaction.

**Still out of scope:** retention hold, live Telegram verification, and all Phase 6+ work.

### 3.9 Phase 6 implementation (29 November 2026)

**Starting HEAD:** `34597b9` (`fix: enforce view callback freshness in the service`). One additive commit follows; no history was rewritten.

**Delivered task types**

- **`reaction`** — separate Earn category with real counts, cards, and a declared verification mode. Automatic mode is offered only when this deployment requests `message_reaction` in `TELEGRAM_ALLOWED_UPDATES`; otherwise automatic tasks are hidden and rejected by preflight, never silently converted to manual. The handler accepts only personal `MessageReactionUpdated` events with a real `user`, rejects anonymous/`actor_chat` and aggregate `message_reaction_count` updates, requires a non-empty `new_reaction` that matches the configured set, resolves the target message from `target_message_id` or the public post URL, finds the active attempt by Telegram user, and delegates to the shared idempotent settlement service. Removal, unknown, mismatched, duplicate, and out-of-order events never credit twice. Manual mode uses the screenshot review flow.
- **`bot_action`** — manual screenshot evidence only in this phase. No third-party bot token, private-chat reading, link click, or launch is treated as proof. The card opens the destination bot; Start reserves the amount; the performer uploads a photo or document; the submission stays `pending_review` and the reservation remains held. Owner/moderator approval settles once; rejection releases once with a mandatory reason.
- **`web_app`** — server-side `initData` validation with Telegram's documented HMAC-SHA256 scheme, constant-time comparison, bounded `auth_date` against the PostgreSQL clock, Telegram user/attempt/task ownership checks, a single-use nonce stored on the attempt, nonce TTL, and replay rejection. A valid `initData` proves identity and payload integrity, not an arbitrary business action; the service records `business_action_attested=false`. Automatic confirmation requires a live server-side integrator that calls `WebAppService.confirm`. Because no such endpoint is deployed in this phase, `WEB_APP_ENABLED` defaults to `false`, automatic Web App tasks are hidden, and only explicitly declared manual Web App tasks are listed.
- **`premium_boost`** — `getUserChatBoosts(chat_id, user_id)` is called only for automatic tasks after the handler confirms the bot is an administrator. `is_premium` is an eligibility filter and never proof of a boost. Empty results mean "no active boost"; permission, missing-chat, rate-limit, network, server, and unknown errors are classified and never settle. Manual mode never calls the API.

**Shared changes**

- Added `application/reactions.py`, `application/reaction_service.py`, `application/premium_boost.py`, `application/web_app.py`, `application/submissions.py`, and `application/nonces.py`.
- Extended `EarnService` with the four categories, capability flags, eligibility/preflight validation, URL resolution, submission status on cards, and Web App nonce issuance at attempt creation.
- Extended the bot with the four category screens, type-specific Start checks, manual screenshot FSM, owner review callbacks/keyboards, reaction routers, and boost checks.
- `SettlementService.settle_attempt` accepts an optional `submission_id` and stores it on `TaskCompletion`; the ledger, fee, referral, release, and idempotency paths are unchanged.
- Added `TELEGRAM_ALLOWED_UPDATES`, `WEB_APP_ENABLED`, Web App freshness/nonce settings, screenshot rate limit, and manual caption bound. `WEB_APP_ENABLED` and automatic Web App confirmation are fail-closed by default.
- Upgraded aiogram from `3.32.0` (Bot API 10.4) to `3.34.0` (Bot API 10.5). `get_me()` now returns `BotFullInfo`; the fields used by `app.py` remain compatible. `uv lock --check` and a frozen sync passed.
- Added RU/EN strings for every new category, card, button, screenshot, submission, review, and error state; recompiled both `.mo` catalogs.

**Schema and migrations**

- No Phase 6 migration was needed. The initial migration already contains the four task-type enum values, `task_submissions`, submission statuses, `task_completions.submission_id`, and the required indexes/constraints.
- `alembic upgrade head` and `alembic check` both passed; `alembic check` reported no new upgrade operations.

**Verification (executed 29 November 2026, Python 3.14.10, PostgreSQL 18.7, Redis 8.10.3)**

| Check | Result |
|---|---|
| `uv lock --check` | passed |
| `uv sync --frozen --all-extras` | passed |
| `ruff check .` | passed |
| `ruff format --check .` | 109 files already formatted |
| `pybabel compile` (ru, en) | passed |
| Locale placeholder/completeness suite | 17 passed |
| `alembic upgrade head` | passed |
| `alembic check` | no new upgrade operations |
| Full `pytest -q` | **256 passed** (74.23 s final run) |
| Concurrency subset (`concurr`/`race`/`duplicate`/`parallel`) | 23 passed, repeated 4 times |
| Live Telegram reaction/boost/Web App interaction | **not executed — no bot token, controlled public test chat, or Mini App endpoint** |
| GitHub Actions CI | **not executed locally; no CI pass is claimed** |

**New regression coverage**

- Reaction: personal-only matching, removal/anonymous/mismatch rejection, URL-derived message id, URL-only listing, duplicate/out-of-order idempotency, exactly-once completion and ledger posting.
- Manual submissions: pending review holds the reservation, approval settles once with `submission_id`, rejection releases once, duplicate review is idempotent, automatic tasks are never downgraded, rollback leaves the reservation intact, and the review callback window covers the maximum attempt TTL while still rejecting foreign actors.
- Web App: valid HMAC accepted; tampered hash, non-ASCII hash (a validation failure, not an exception), stale/future `auth_date`, wrong user, wrong nonce, replayed nonce, and non-Web-App attempts rejected.
- Premium Boost: pass settles, no-boost stays open, permission/API failures never settle or downgrade, `is_premium` alone does not pass.
- Handler flow: screenshot upload creates a `pending_review` submission, owner approval settles, and the localized screens render.

**Limitations carried into Phase 7**

- No live Telegram capability test was possible; `message_reaction` delivery, `getUserChatBoosts` permissions, and Mini App signature validation remain documented but not observed against a real bot.
- `bot_action` has no automatic integration; only manual review exists.
- Automatic Web App confirmation has no deployed Mini App endpoint. `WEB_APP_ENABLED=false` is the safe default.
- `needs_resubmission`, automatic escalation/expiry of submissions, and the full moderator queue are not implemented.
- The multi-day retention hold is still not implemented.
- No Phase 7 work was started: no campaign wizard, My Campaigns, funding UI, or advertiser dashboard.

### 3.10 Phase 6 correction pass (1 December 2026)

**Starting HEAD:** `49da3c513663c4b9db74b19d4dd518ffd979ab5e` (`feat: implement phase 6 task verifiers`). One additive commit follows; no history was rewritten and no force-push was used.

**Review gaps closed**

- **Reaction freshness and ordering.** `ReactionEvent` now carries `Update.update_id` and a validated event `date`. An event is credited only when its Telegram second is at or after the persisted `TaskAttempt.started_at` second; the explicit same-second policy handles Telegram's whole-second precision without trusting a client clock. Missing, naive, non-datetime, or non-positive order data fails closed. The service row-locks the active attempt (`SELECT ... FOR UPDATE`, `populate_existing`) and stores a bounded durable watermark in `task_attempts.verifier_payload["reaction"]` (`last_update_id`, `last_event_at`, `last_outcome`). Removals and mismatches advance that watermark before returning, so a replay of an older matching event cannot settle. Settlement still goes only through `SettlementService`; anonymous `actor_chat` and aggregate `message_reaction_count` updates remain excluded.
- **Reviewer evidence delivery.** `SubmissionService.submit_manual_evidence()` now inserts a durable `notification_outbox` row in the same transaction as the submission, addressed to the campaign owner with localized submission/task/performer context, the approve/reject keyboard, and the Telegram photo/document reference. The existing outbox worker delivers it through `BotNotificationSender`, so retries and dead-lettering reuse the established notification architecture. The sender calls `send_photo`/`send_document`; the file reference is never printed in captions, messages, or logs. A media failure is logged by submission id and error type and the original notification fails, staying in the outbox retry/dead-letter path; it is never downgraded to a text prompt with decision controls. Owner/admin/moderator authorization, mandatory rejection reasons, and exactly-once settlement/release are unchanged.
- **Web App action attestation.** `WebAppService.confirm()` no longer settles from `initData` plus a nonce. Every successful response requires an HMAC-SHA256 attestation signed with `WEB_APP_ATTESTATION_SECRET` and bound to the attempt, task, Telegram user, nonce, result, issue/expiry window, and unique event id. The token is validated against the PostgreSQL clock before any nonce consumption, status branch, or settlement. `business_action_attested` is now recorded only when that attestation verifies. `WEB_APP_ENABLED` remains `false`; automatic Web App tasks are listed/startable only when enabled, the bot token is configured, and the attestation secret is configured. Manual Web App tasks keep working.
- **Configuration and docs.** Added `WEB_APP_ATTESTATION_SECRET` and `WEB_APP_ATTESTATION_TTL_SECONDS` with a 32-character minimum and a startup failure when `WEB_APP_ENABLED=true` without a secret. Updated `.env.example`, ADR-075/076/078/080, security, Telegram-limitations, test-plan, and progress records.

**Verification (executed 1 December 2026, Python 3.14.10, PostgreSQL 18.7, Redis 8.10.3)**

| Check | Result |
|---|---|
| `uv lock --check` | passed |
| `uv sync --frozen --all-extras` | passed |
| `ruff check .` | passed |
| `ruff format --check .` | passed |
| `pybabel compile` (ru, en) | passed |
| `alembic upgrade head` | passed |
| `alembic check` | no new upgrade operations |
| Full `pytest -q` | **269 passed** (84.49 s) |
| Phase 6 + notifications + config targeted suite | 58 passed |
| Concurrency subset on real PostgreSQL, repeated 3 times | 2 passed each run |
| Live Telegram reaction/boost/Web App interaction | **not executed — no bot token, controlled public test chat, or Mini App endpoint** |
| GitHub Actions CI | **not executed locally; no CI pass is claimed** |

**New regression coverage**

- Real PostgreSQL: pre-start reaction rejected; same-second reaction accepted by explicit policy; missing/naive timestamp and missing/non-positive `update_id` fail closed with the attempt untouched; removal and mismatch persist the ordering watermark and block a late older matching event; the watermark survives a new session.
- Real PostgreSQL: submission writes a durable outbox row in the same transaction; both photo and document evidence are delivered as media with owner chat id, submission/task/performer context, and two review buttons; the row becomes `sent`. A media failure leaves the original row `failed` for retry, sends no text prompt or controls, and a later successful retry marks it `sent`; the reservation stays held throughout. Sender unit tests cover media, fail-closed failure, missing references, and the required review markup.
- Real PostgreSQL: missing, tampered, wrong-attempt, wrong-task, wrong-user, wrong-nonce, wrong-result, expired, future-dated, and over-long-TTL attestations are rejected before nonce consumption; the untouched attempt still settles once with a correctly bound attestation; a missing attestation secret fails closed.
- Config: `WEB_APP_ENABLED=true` without a 32+ character attestation secret is rejected; the secret is redacted from `safe_summary()`.

**Limitations**

- No live Telegram capability test was possible; reaction delivery, media forwarding, `getUserChatBoosts`, and Mini App attestation remain implemented and covered by mocked-Telegram tests against real PostgreSQL/Redis, but not observed against a live bot.
- No production Mini App or server-to-server attestation endpoint is deployed. `WEB_APP_ENABLED=false` remains the safe default.
- No Phase 7 work was started.

### 3.11 Phase 6 final hardening (1 December 2026)

**Starting HEAD:** `033676b2a2c9ca54fba69dad6378d5db1bc5fec4` (`fix: close phase 6 verifier review gaps`). One additive commit follows; no history was rewritten and no force-push was used.

**Blind-review gap closed**

- `BotNotificationSender` now attaches the approve/reject keyboard only to a successfully delivered photo/document. The media type and Telegram file reference are validated first; a missing or invalid reference raises a delivery error without sending text. A media API failure is logged by notification id and error type, then re-raised as `NotificationDeliveryError`, so the original outbox row becomes `failed` and stays eligible for retry/dead-letter instead of being marked `sent`. No text-only fallback with review controls exists.
- Submission status remains `pending_review` and the attempt reservation remains held while delivery is retried. Approve/reject controls are delivered only after the media send succeeds.
- Web App attestation expiry is now inclusive: a token is rejected when `expires_at` equals the PostgreSQL clock second, not only after it.

**Verification (executed 1 December 2026, Python 3.14.10, PostgreSQL 18.7, Redis 8.10.3)**

| Check | Result |
|---|---|
| `uv lock --check` | passed |
| `uv sync --frozen --all-extras` | passed |
| `ruff check .` | passed |
| `ruff format --check .` | passed |
| `pybabel compile` (ru, en) | passed |
| `alembic upgrade head` | passed |
| `alembic check` | no new upgrade operations |
| Full `pytest -q` | **272 passed** (87.82 s) |
| Phase 6 + notifications targeted suite | 37 passed |
| Concurrency subset on real PostgreSQL, repeated 3 times | 2 passed each run |
| Live Telegram reaction/boost/Web App interaction | **not executed — no bot token, controlled public test chat, or Mini App endpoint** |
| GitHub Actions CI | **not executed locally; no CI pass is claimed** |

**New regression coverage**

- Real PostgreSQL: a failed review-media send leaves the original outbox row `failed` with `attempts=1`, sends no text and no controls, keeps the submission `pending_review` and the escrow balance at 100, and a later retry with successful media marks the same row `sent` and exposes the two review buttons.
- Sender/outbox: a missing, empty, or non-string file reference fails closed without any message; a missing media type on a review notification fails closed; a media failure raises `NotificationDeliveryError` and never falls back to a text prompt.
- Web App: an attestation whose `expires_at` equals the current PostgreSQL second is rejected, while all existing binding, tampering, TTL, and replay checks remain unchanged.

---

## 4. Verified technical baseline

Runtime verification was performed in Docker, not on the host interpreter.

| Component | Version |
|---|---|
| Python | 3.14.10 |
| aiogram | 3.34.0 (Bot API 10.5) |
| PostgreSQL | 18.7 |
| Redis server | 8.10.3 |
| redis-py | 7.4.1 |
| SQLAlchemy | 2.1.9 (async) |
| asyncpg | 0.32.0 |
| Alembic | 1.20.1 |
| pydantic | 2.14.3 |
| pydantic-settings | 2.16.3 |
| FastAPI | 0.165.0 (later phase) |
| uvicorn | 0.54.0 (later phase) |
| Babel | 2.18.0 |
| pytest | 9.2.0 |
| pytest-asyncio | 1.5.0 |
| httpx | 0.28.1 |
| uv | 0.13.9 (planned) |
| Ruff | 0.17.5 (planned) |

Evidence:

- import smoke test passed with all runtime dependencies installed together;
- live test passed against PostgreSQL 18.7 and Redis 8.10.3;
- aiogram `RedisStorage` state/data round-trip passed against real Redis;
- Telegram Bot API capabilities checked against official documentation.

Key compatibility constraints:

- aiogram 3.34.0 requires `pydantic<2.15`; 2.14.3 is the newest compatible.
- aiogram's `redis` extra requires `redis<8`; install aiogram core + `redis==7.4.1`.
- FastAPI 0.165.0 pulls `opentelemetry-api`; accepted.

Full record: [`docs/PHASE0_DEPENDENCY_VERIFICATION.md`](docs/PHASE0_DEPENDENCY_VERIFICATION.md).

---

## 5. Core design decisions locked for implementation

These are recorded in `docs/DECISIONS.md` with rationale. The most load-bearing:

1. **PostgreSQL is the only source of truth for money.** Redis stores FSM, cache, rate limits, and locks only.
2. **One wallet/ledger service.** No handler, worker, or admin action edits balances directly.
3. **Double-entry ledger** with integer Points (`BIGINT`), immutable entries, a deferred constraint trigger enforcing zero-sum transactions, and a materialized `wallet_accounts.balance` for locking.
4. **Escrow per aggregate:** campaign, attempt, cheque, and refund escrow. Users and escrows can never go negative.
5. **Explicit platform accounts, no negative treasury:** `platform_fee_revenue`, `marketing_budget`, `referral_payable`, `referral_expense`, and audited `platform_adjustment`; only `payment_clearing`/`platform_adjustment` may be negative, and both are reconciled. Referrals are funded or accrued, never financed by a user balance.
6. **Stable domain idempotency keys** from operation rows, plus natural unique constraints; Telegram `update_id` is delivery-only.
7. **Task types remain distinct:** `subscribe_channel`, `subscribe_group`, `view_post`, `reaction`, `bot_action`, `web_app`, `premium_boost`; `with_conditions` is only a modifier.
8. **Verification honesty:** timed confirmation for views, personal reaction updates only, `getUserChatBoosts` for boosts, `initData` for Web App, authenticated integration for bot actions, manual review otherwise — declared *before* funding.
9. **Localization:** semantic message IDs as gettext `msgid`, RU/EN catalogs, `ru` fallback, manual choice persists, ReplyKeyboard action registry, no translated literals in handlers.
10. **No withdrawals**, no fiat/crypto conversion, no third-party bot-token field in ОП v1.

---

## 6. Financial invariants enforced and tested

Ledger and account invariants are enforced by PostgreSQL triggers/constraints and covered by Phase 2 tests:

```text
For every posted transaction:  >= 2 non-zero entries; SUM(entries.amount) = 0; one currency
For every wallet account:      balance = SUM(entries.amount)
User/escrow/revenue/marketing/referral-payable accounts: balance >= 0
Referral expense account:      balance <= 0
Posted ledger rows:            immutable; corrections only by compensating transaction
Idempotency:                   one posted transaction per key; replay returns it
```

Reconciliation also checks these aggregate identities; the non-ledger ones are exercised only when their workflows ship:

```text
Campaign:  funded = campaign_escrow + attempt_escrows + settled_gross + refunded
Cheque:    amount_total = cheque_escrow + claims + refunds
Referral:  0 <= carry < 10000; at most one reward per completion;
           sum(accrued reward_amount) = referral_payable.balance
Stars:     paid order <-> one top-up transaction <-> unique charge id;
           refund_pending/reconciling -> reserved Points in refund_escrow
```

Fee and reward:

```text
fee       = (gross * fee_bps) // 10000
reward    = gross - fee
referral  = (reward * ref_bps + carry) // 10000
carry_new = (reward * ref_bps + carry) % 10000
```

Reconciliation drift is treated as an incident, never auto-corrected.

---

## 7. Telegram facts that constrain the product

- `getChatMember` is only guaranteed for other users when the bot is a chat administrator.
- `my_chat_member` drives pause-on-access-loss; resume requires a fresh check and owner action.
- `message_reaction` needs admin rights and explicit `allowed_updates`; anonymous reactions use `message_reaction_count` and cannot identify a performer.
- `getUserChatBoosts` requires admin rights; Premium status alone is not proof of a boost.
- No `getChatHistory`; auto tasks use new `channel_post` updates only.
- Stars invoices use `XTR`, an empty provider token, and exactly one price item; credit only on `successful_payment`; store `telegram_payment_charge_id`; answer pre-checkout within 10 seconds; `/paysupport` is mandatory.
- Web App `initData` must be HMAC-validated with `auth_date` freshness and replay protection.
- Deep-link `start` payload is limited to 64 characters.
- Update delivery is at-least-once; every handler must be idempotent.

Full matrix: [`docs/TELEGRAM_LIMITATIONS.md`](docs/TELEGRAM_LIMITATIONS.md).

---

## 8. Commands run during Phase 0

All commands ran in PowerShell on Windows, with Docker for the Linux runtime. The Docker commands below are representative; the temporary mount path is abbreviated as `<temp>` and the actual path was `C:\Users\dklod\AppData\Local\Temp\opencode\prpoint-phase0`.

```powershell
# Repository inspection
Get-ChildItem -Force
Get-ChildItem -Recurse -File

# Dependency verification (Docker)
docker run --rm -v <temp>/prpoint-phase0:/work -w /work python:3.14.10-slim `
  sh -c "pip install -r requirements.txt && python import_check.py"

docker network create prpoint-net
docker run -d --name prpoint-pg --network prpoint-net `
  -e POSTGRES_PASSWORD=test -e POSTGRES_DB=prpoint postgres:18.7
docker run -d --name prpoint-redis --network prpoint-net redis:8.10.3
docker run --rm --network prpoint-net -v <temp>/prpoint-phase0:/work -w /work `
  python:3.14.10-slim sh -c "pip install -r requirements.txt && python live_check.py"

# Cleanup
docker rm -f prpoint-pg prpoint-redis
docker network rm prpoint-net
```

Results:

```text
IMPORT_CHECK_OK
LIVE_CHECK_OK
```

No test container, network, or temporary volume remains. Unrelated `referral-bot-*` containers were not touched.

No project code command (`ruff`, `pytest`, `alembic`, `docker compose`) has been run because no project exists yet. Those results are honestly reported as **not applicable** in Phase 0.

---

## 9. What Phase 0 intentionally did not do

- No `pyproject.toml`, `uv.lock`, `.python-version`, or dependency installation inside the repository.
- No `src/` package, handlers, routers, middlewares, services, repositories, or domain models.
- No SQLAlchemy models, Alembic migrations, or SQL DDL files.
- No `Dockerfile`, `compose.yaml`, CI pipeline, or deployment manifests.
- No locale catalogs, `.po`/`.mo` files, or translation script.
- No bot token, secrets, `.env`, or test credentials.
- No Git initialization.
- No tests (the test plan is specified, not implemented).
- No admin panel, Web App, API, or statistics implementation.

This is deliberate: the master prompt requires Phase 0 to stop before business code.

---

## 10. Risks and limitations at the Phase 0 gate

| Risk | Impact | Current mitigation |
|---|---|---|
| Python 3.14.10 is not the newest Python (3.15 exists) | Low | Approved baseline; bugfix updates until 2027-10, security fixes until 2030-10; revisit later |
| aiogram 3.32.0 is recent | Medium | Pinned + smoke tested; fallback to previous 3.x if a regression appears |
| SQLAlchemy 2.1.x is newer than 2.0 | Low | Pinned; exercised by Phase 2 migrations, trigger, rollback, and concurrency tests |
| Redis client 7.4.1 is older than server 8.10.3 | Low | Verified with aiogram FSM; upgrade only with tests |
| Telegram reaction/boost APIs vary by chat setup | Medium | Manual mode declared before funding |
| Channel post deletion is not reliably delivered | High | Periodic target validation + close/pause policy |
| Screenshot fraud | High | Review, dedupe signals, rate limits, no overclaim |
| Unfunded referral payables | Medium | Funded marketing budget; explicit payable; alert threshold; audited allocation |
| Refund after Points spent | Medium | `support_review`; never negative user balance |
| Legal/privacy review not done | Medium | Launch blocker tracked in `OD-16` |
| Owner business decisions unresolved | Medium | Safe defaults recorded in `docs/DECISIONS.md` |
| No load/soak data | Medium | Pre-launch load test required |
| Windows host lacks `uv`/Git | Low | Install in Phase 1; Docker available now |

No unresolved critical financial or security issue exists *in the design*. Implementation risks remain and are listed for later phases.

---

## 11. Open owner decisions (safe defaults are in place)

The design can proceed without answers, but these should be confirmed before the related feature ships:

1. Final menu labels/layout (OD-01).
2. Country list and change cooldown (OD-02).
3. Standard vs Premium referral rates (OD-03).
4. Level names, thresholds, benefits (OD-04).
5. Cheque expiry and per-cheque choice (OD-05).
6. Retention conditions/durations per task type (OD-06).
7. Creator-facing surcharge (OD-07).
8. Third-party token field in ОП (OD-09).
9. Admin web dashboard scope (OD-10).
10. Screenshot retention (OD-11).
11. Review escalation SLA (OD-12).
12. Our Projects / Useful Links content (OD-13).
13. Stars package pricing (OD-14).
14. Treasury funding policy (OD-15).
15. Legal/privacy text and jurisdiction (OD-16).
16. Timezone display (OD-17).
17. Content moderation rules (OD-18).
18. Backup retention (OD-19).
19. Refund policy wording (OD-20).

Each has a safe default and consequence in [`docs/DECISIONS.md`](docs/DECISIONS.md).

---

## 12. Phase 0 acceptance checklist

- [x] Repository inspected and reported as empty of implementation.
- [x] Full technical specification read.
- [x] Telegram API and aiogram capabilities verified against official sources.
- [x] Exact dependencies installed and import-tested on Python 3.14.10.
- [x] Live PostgreSQL 18.7 / Redis 8.10.3 / aiogram FSM test passed.
- [x] All ten required documents plus this progress file created.
- [x] ERD included in `DATA_MODEL.md`.
- [x] Sequence diagrams for all seven task types.
- [x] Sequence diagrams for campaign funding, settlement, cheque claim, Stars purchase/refund, locale selection, manual review, permission loss.
- [x] Ledger conservation and integer formulas documented with worked examples.
- [x] Every entity status has a transition table or state diagram.
- [x] Risks and open decisions listed with safe defaults.
- [x] No business code written.
- [x] Owner authorized Phase 1 implementation (19 November 2026).

---

## 13. Phase 2 acceptance checklist

- [x] Async SQLAlchemy 2.1 engine, session factory, and declarative base with a stable naming convention.
- [x] One Alembic revision creating every approved table in documented order.
- [x] Native enum types created once; columns reference them without re-creation.
- [x] All documented unique/check/foreign-key constraints and indexes present.
- [x] Deferred ledger shape trigger and posted-row immutability triggers installed by migration.
- [x] Append-only `admin_audit_logs` protection.
- [x] Six system wallet accounts, five levels, and 11 `economy.*` settings seeded.
- [x] Wallet/ledger service with idempotent posting, ascending row locks, and domain errors.
- [x] `draft → posted` lifecycle validated at commit, including the no-entry case.
- [x] Referral carry, funded payout, unfunded accrual, later settlement, and reversal.
- [x] Reconciliation service covering ledger, referral, campaign, cheque, and Stars invariants.
- [x] Real-PostgreSQL tests for every required positive, negative, rollback, and concurrency scenario.
- [x] Migration from a genuinely empty database and downgrade to base verified.
- [x] Ruff check, Ruff format, and the full suite pass with live PostgreSQL 18.7 / Redis 8.10.3.
- [x] `PROGRESS.md` and `DECISIONS.md` (ADR-058…ADR-063) updated with actual results.
- [x] No Phase 3 handler, campaign UI, cheque flow, Stars integration, referral UI, or admin UI added.
- [x] Review A1–A4 documentation corrections applied.
- [x] Additional integrity tests added for carry concurrency, ownership, `balance_after`, and concurrent idempotency.
- [x] `alembic check` is executed in the migration test after a fresh upgrade.

---

## 14. Phase 3 acceptance checklist

- [x] Registration uses the existing `users` model and Telegram ID as identity.
- [x] `/start` is idempotent: one row per Telegram ID, profile refresh only.
- [x] Concurrent `/start` calls create exactly one user (real PostgreSQL).
- [x] `ref_` and `cheque_` start payloads are parsed with bounded lengths; no reward or claim is executed.
- [x] Referral binds only on first registration, never to self, never twice.
- [x] Locale precedence is saved locale → Telegram language on first registration → `ru`.
- [x] Manual RU/EN choice persists and survives later `/start`.
- [x] RU and EN catalogs cover every Phase 3 message and button; placeholders match.
- [x] Approved ReplyKeyboard action registry is language-neutral; labels map to stable action IDs.
- [x] Only implemented sections are functional; every other section states that it is unavailable.
- [x] Account profile content comes from PostgreSQL, not from callback or Telegram claims.
- [x] Inline navigation has Back and Cancel, edits the existing message, and refreshes on expiry.
- [x] Callback ownership and 15-minute staleness are checked server-side.
- [x] No campaign, task, cheque, Stars, referral-payout, auto-publish, reporting, or admin flow was added.
- [x] Ruff check, Ruff format, and the full suite pass with live PostgreSQL 18.7 / Redis 8.10.3.
- [x] Live Telegram behaviour is reported as not performed (no credentials).
- [x] `PROGRESS.md` and `DECISIONS.md` updated.

---

## 15. Recommended next step

**Owner reviews Phase 4 and Phase 5.** Phase 6 (reaction, bot action, Web App, Boost verifiers) has **not** started, as instructed.

Do not add later-phase workflows before their recorded phases.

---

## 16. Phase 4 acceptance checklist

- [x] Channel and group workflows remain separate in UI, verifiers, errors, copy, and task types.
- [x] Earn lists real eligible counts, paginates in stable order, and has category-specific empty states.
- [x] Cards show target, instructions, reward, verification, retention, targeting, and status.
- [x] Viewing a card makes no reservation; Start is explicit.
- [x] Start validates status, capacity, escrow, self-task, prior completion, active attempt, Premium, country, and target.
- [x] Already-subscribed users are rejected without a reward or reservation.
- [x] Attempt creation and gross reservation are one transaction; repeated/concurrent Start reserves once.
- [x] `getChatMember` states and `restricted/is_member` are handled exactly as specified.
- [x] Temporary Telegram failures never become success, release, or permission loss.
- [x] Settlement is atomic, exactly-once, integer-based, balanced, and waiver-resolved at settlement.
- [x] Referral rewards are funded or accrued; no second balance system was introduced.
- [x] Permanent failure and expiry release exactly once to campaign escrow.
- [x] Draining blocks new attempts while outstanding attempts settle or release.
- [x] Permission loss pauses campaigns/tasks, notifies the owner, preserves reservations, and does not auto-resume.
- [x] Hide is idempotent; report is linked, bounded, duplicate-protected, and confirmed.
- [x] Start/check/report/hide/callback rate limits are configurable Redis fixed windows and fail closed.
- [x] RU/EN catalogs have identical IDs and placeholders; language switching does not corrupt attempts.
- [x] Stale and foreign callbacks are rejected.
- [x] Real PostgreSQL/Redis tests pass; Ruff, full pytest, and `alembic check` pass.
- [x] Live Telegram verification is reported as not executed; a staging checklist is provided.
- [x] No campaign creation UI, later task types, cheques, Stars, referral UI, admin panel, or public Web App was added.

---

## 17. Phase 5 acceptance checklist

- [x] `view_post` is a separate Earn category with a real eligible count, stable pagination, and access to an existing active attempt.
- [x] Channels and Groups continue to work unchanged.
- [x] Only public Telegram post targets with timed confirmation are listed; malformed, invite, `/c/`, credential-bearing, non-Telegram, and non-timed targets are rejected.
- [x] Cards show title, post link, instructions, reward, verification description, minimum delay, retention information, targeting, status, and action; card view reserves nothing.
- [x] Explicit Start validates task/campaign, capacity, escrow, owner, prior completion, active attempt, targeting, and publication target.
- [x] Attempt creation and gross reservation are one atomic transaction; repeated/concurrent Start does not duplicate.
- [x] Server timestamps and nonce are persisted; PostgreSQL `clock_timestamp()` is authoritative; no client timestamp, production `now=` override, or blocking sleep controls the timer.
- [x] `I Viewed It` validates the HMAC token, ownership from the authenticated update, and callback freshness against the database clock in the service, before expiry, eligibility, reservation, and delay checks.
- [x] A missing `confirm_after` fails closed with `view_gate_missing` and moves no money; a missing `VIEW_CONFIRM_SECRET` blocks view-post Start and confirmation.
- [x] Delay values are integers in the 1–300 second range, default 10, and are rejected before an attempt or reservation when invalid or too long for the TTL.
- [x] Early press preserves the attempt/reservation and shows remaining time; valid press settles exactly once.
- [x] Expired confirmation and worker expiry release exactly once and are harmless when repeated.
- [x] Shared settlement re-checks the timer and preserves waiver/fee/referral/idempotency and balanced integer entries.
- [x] Retention is displayed honestly and not claimed as enforced; no multi-day hold was implemented.
- [x] Hide is blocked during an active attempt so no reservation is stranded; no silent Next auto-start exists.
- [x] Start and confirmation use configurable fail-closed Redis limits.
- [x] RU/EN catalogs have identical IDs and placeholders; confirmation copy says timed confirmation, not verified reading.
- [x] Invite links/tokens/nonces/HMAC secrets are never exposed in page text or logs.
- [x] Unit, mocked-Telegram, real-PostgreSQL, concurrency, Redis, and full-regression tests pass and are labelled by layer.
- [x] Live Telegram verification is reported as not executed; a staging checklist is provided.
- [x] No reaction/bot-action/Web App/Boost tasks, campaign wizard, advertiser dashboard, Stars, cheques, referral dashboard, admin panel, public statistics, or unrelated redesign was added.

---

## 18. Phase 7 implementation record — advertiser campaign management

**Status:** implemented and verified locally; live Telegram verification not executed.

### 18.1 Delivered

- Advertiser home, localized multi-step campaign wizard, cost preview, final confirmation, and atomic funding.
- My Campaigns list with stable pagination and a detail/statistics screen.
- Pause, resume, and cancellation with refund of unreserved escrow; cancellation drains active reservations and finalizes exactly once.
- Owner-only campaign access with IDOR checks, callback ownership/freshness checks, and idempotent confirmation.
- Outbox notifications for activation, pause, resume, and cancellation.
- RU/EN catalogs for every new screen, button, error, limitation, and notification.
- Additive migration `9f2c7a1b4d6e` for `campaigns.creation_key` and `campaigns.cancellation_requested_at`.

### 18.2 Reused architecture

- Existing `campaigns`, `tasks`, `campaign_countries`, `campaign_funding_operations`, and `campaign_refund_operations` tables.
- Existing `WalletLedgerService` for every funding, refund, reservation, release, and settlement posting.
- Existing `SettlementService` exactly-once settlement/release; it now calls the shared cancellation finalizer after a release or settlement.
- Existing outbox worker; campaign notifications are deduplicated by idempotency key and never roll back financial work.
- Existing aiogram routers, Babel catalogs, and callback freshness rules.

### 18.3 Lifecycle mapping

`draft` → `active` on final confirmation and funding. `active` → `paused` on owner pause, `active` → `draining` when budget is exhausted, `active`/`paused`/`draining` → `cancelled` on cancellation (possibly via `draining` while reservations resolve). `completed`, `cancelled`, `rejected`, and `expired` are terminal. The richer pre-existing statuses (`validating`, `expired`, `rejected`) remain valid but are not produced by the wizard.

### 18.4 Verification

- `uv lock --check`, `uv sync --frozen --all-extras`, `ruff check .`, `ruff format --check .`, Babel compile (ru/en), `alembic upgrade head`, and `alembic check` passed.
- Full suite: **327 passed** on Python 3.14.10 with real PostgreSQL 18.7 and Redis 8.10.3.
- Phase 7 concurrency tests cover duplicate confirmation, last-capacity start, pause/start, cancellation/start, duplicate cancellation, settlement/completion, and duplicate/stale/forged callbacks.

### 18.5 Honest limitations

- Live Telegram channel/group/reaction/boost/Mini App verification was **not executed**: no controlled public test chat/channel, boosted channel, or attestation endpoint was available. Preflight is covered by unit tests with a fake adapter; the real `getMe` call succeeded once, but the full target flow is not claimed as live-tested.
- Chat-based task types require the numeric Telegram chat id and a live `getChat`/`getChatMember` preflight before funding.
- `bot_action` always uses manual screenshot review; `reaction`/`web_app` use manual review only when the advertiser explicitly selects it or the deployment lacks the automatic capability. Automatic verification is never silently downgraded to manual.
- Retention is informational only (Option A): the advertiser-requested period is shown to performers and is not enforced or held by the bot.
- GitHub Actions CI was not executed locally; no CI pass is claimed.

---

## 19. Phase 7 correction pass — campaign readiness and statistics

**Status:** implemented and verified locally; live Telegram target verification not executed.

### 19.1 Statistics

All counters are PostgreSQL-derived; no Redis or in-memory counter is used. `get_campaign` and `list_campaigns` expose:

- total attempts: every `task_attempts` row for the campaign's tasks, counted by unique attempt id.
- successful completions: `task_completions` with `status = settled`.
- active attempts: statuses `started`, `waiting`, `submitted`, `pending_retention`.
- pending manual reviews: distinct attempts with at least one `pending_review` submission.
- failed attempts: attempts with `status = failed`.
- rejected attempts: failed attempts whose `failure_code` starts with `manual_reject:` (a subset of failed).
- expired and cancelled attempts: attempt statuses `expired` and `cancelled`.
- remaining capacity: `max(0, max_completions - settled_completions - active_attempts)`.
- initially funded budget: confirmed `campaign_funding_operations` total.
- unreserved escrow: the campaign escrow wallet balance.
- active reservations: sum of `reserved_amount` for active attempts.
- spent: sum of settled completion `gross_cost`.
- refunded: sum of `campaign_refund_operations.amount`.

### 19.2 Preflight

`TargetPreflightService` runs before the funding transaction for `subscribe_channel`, `subscribe_group`, `reaction`, and `premium_boost`. It verifies that the target exists and is accessible, uses a valid numeric chat id, matches the expected chat type, has a bot administrator where required, matches any public URL username, and satisfies reaction-update or Premium Boost prerequisites. The approval is time-bounded and revalidated inside the funding transaction against the persisted task type, chat id, URL, verification mode, and chat type. No database transaction is held open during Telegram calls. A failed preflight or missing adapter leaves the campaign as an unfunded draft and moves no Points.

### 19.3 Preview, validation, and retention

- Preview shows the actual target (not the title), title, exact instructions, verification method, performer reward, gross cost, per-completion fee, total fee, capacity, total budget, total reserve, countries, premium-only flag, retention status, limitations, and a note that the target is not verified until a required preflight succeeds.
- Public Telegram channel/group URLs reject invite links, credentials, non-Telegram hosts, short `/c/` links, and extra path segments. `view_post` keeps strict public-post validation; `bot_action` accepts only public bot usernames; Web App HTTPS URLs are preserved.
- Automatic verification is capability-gated. When automatic is unavailable, the wizard offers only manual review; it never silently downgrades. An explicit manual choice is persisted and shown in preview.
- Retention is Option A, informational only. Advertiser and performer copy both state that the period is shown for information and is not enforced by the bot.

## 20. Phase 7 correction pass — manual Premium Boost verification

**Status:** implemented and verified locally; live Telegram Premium Boost verification not executed.

### 20.1 Behaviour

- `verifier_mode_for` now honors an explicit `manual` choice for `premium_boost`, returns `automatic` for an explicit automatic or absent choice, and rejects any other mode with `invalid_verification_mode`. Other task types are unchanged.
- The wizard renders the verification step for Premium Boost with both choices: automatic (`getUserChatBoosts`) and manual screenshot review. The preview and campaign detail show the selected mode and mode-specific limitations.
- Manual Premium Boost reuses the existing submission, owner/moderator review, and settlement path. A screenshot creates a `pending_review` submission and keeps the attempt reservation until approval settles exactly once or rejection releases exactly once.
- Manual Premium Boost needs an accessible target but no bot administrator rights. It is listed in Earn and startable by eligible Premium users; the bot does not call `getUserChatBoosts` for manual tasks.

### 20.2 Preflight by mode

- Automatic Premium Boost: accessible target, correct chat type, bot status `administrator` or `creator`, and a successful preflight before funding. `confirm_draft` revalidates the bot status inside the funding transaction.
- Manual Premium Boost: accessible target and correct chat type; no administrator requirement.
- If automatic preflight reports `bot_not_admin`, the campaign is not funded or published. The advertiser sees a localized explanation and is returned to the verification step to choose manual explicitly; the bot never auto-switches.
- The `TargetPreflightApproval` is documented as an ordinary in-process dataclass, not a cryptographically signed token. Its trust boundary is the in-transaction revalidation against the persisted campaign.

### 20.3 Verification

- Focused suite: `tests/test_phase7_premium_boost.py` — 12 passed, covering automatic admin success, automatic no-admin rejection, manual no-admin preflight, manual funding and Earn listing, both wizard choices, preview mode, screenshot pending review, approval settlement, rejection release, duplicate confirmation, and unauthorized reviewer rejection.
- Full suite: **339 passed** on Python 3.14.10 with PostgreSQL 18.7 and Redis 8.10.3.
- Ruff check/format and Babel RU/EN compile passed.
- Live Telegram Premium Boost verification was **not executed**: no controlled boosted channel or admin bot was available. Fake-adapter and database tests are not live verification.
- No Phase 8 work was started.

---

## 21. Phase 8 — Cheques

**Status:** implemented and verified locally; live Telegram deep-link/claim verification not executed.

### 21.1 Scope and rules

- Creators fund a cheque from their available Points and share a Telegram deep link. Eligible users claim at most one activation; the unclaimed remainder is refundable on cancellation or expiry.
- Minimum 10 Points; maximum 1,000,000 total; 1–1,000 activations; total must divide exactly by the activation count.
- Personal cheques have one activation; multi-activation cheques are supported. The creator cannot claim their own cheque.
- Expiry is mandatory and fixed at 30 days in the v1 UI; the service validates a 1–90 day override for tests/future use.
- Full amount is reserved in `cheque_escrow` at creation. Claim, cancel, and expiry are transactional and row-locked. Cancel/expiry refund only the unclaimed remainder.

### 21.2 Implementation

- Added `core/cheque_tokens.py`: 160-bit lowercase base32 codes, keyed HMAC lookup digest, AES-256-GCM ciphertext, per-version HKDF key derivation, versioned seal/claim tokens, and short-lived claim-token HMAC.
- Added `application/cheques.py`: validation/preview/create/fund/claim/lookup/cancel/expire/refund/list/detail, plus the `expire_due_cheques` worker entry point. All money movement uses the existing `WalletLedgerService`.
- Extended callbacks, screens, and the menu for cheque home, creation wizard, creator list/detail, cancel, claim preview, and claim result.
- Added `bot/handlers/cheques.py`; wired the router, `menu.cheques`, `/start` claim preview, `bot_username`, and the expiry worker.
- Added `CHEQUE_SECRET` (version 0, required in production unless replaced by `CHEQUE_KEYS`), retained `CHEQUE_KEYS`, `CHEQUE_ACTIVE_KEY_VERSION`, and `RATE_LIMIT_CHEQUE_CLAIM_PER_MINUTE` (default 10).
- Added `code_key_version` with an additive Alembic migration (`c4e1a9b7d2f0`); legacy rows default to version 0. A follow-up migration (`e7a4c2d9b1f6`) widened the column to PostgreSQL `INTEGER` so the documented 0–65535 range fits. No existing cheque schema or ledger operation type was removed.
- Version 0 preserves the original derivation and link format. New non-zero links carry a non-secret version hint, and all decrypts use the row's stored version.
- Active and partially claimed cheque details require their historical key so the shareable link stays valid. Terminal `fully_claimed`, `cancelled`, and `expired` details remain inspectable after retirement without a code or deep link.
- Added RU/EN cheque and notification copy; catalogs compiled.

### 21.3 Verification

- Focused hardening suite: **111 passed** (`tests/test_cheques.py` 45, `tests/test_cheque_ui.py` 11, `tests/test_config.py` 28, `tests/test_start_flow.py` 27).
- Concurrency file run three times: **15 passed** each run (last activation, over-capacity, duplicate request, claim vs cancel, claim vs expiry).
- Full suite: **415 passed** in 145.25 s on Python 3.14.10 with PostgreSQL 18.7 and Redis 8.10.3; the previous Phase 8 baseline was 398.
- Fresh-database migration test passed; `alembic current` is `c4e1a9b7d2f0` and `alembic check` reported no new operations.
- Ruff check/format passed; RU/EN Babel compile passed.
- Security hardening commit: `1e28b46` (`fix: add backward-compatible cheque key rotation`).
- Live Telegram claim/deep-link verification was **not executed**. CI is checked after push; no result is claimed before it is observed.

### 21.4 Known limitations

- Historical ciphertext is not re-encrypted online. Retain old key versions until every dependent cheque is terminal, then retire them; a compromised old key requires reissuing affected cheques.
- Unhinted legacy links cannot report a missing old key explicitly because the key version cannot be recovered without the key; they fail closed as not found. New non-zero links carry a version hint.
- Claim throttling is 10/minute per Telegram user. The planned per-hour per-user and per-hour per-cheque buckets are not implemented, so sustained distributed or multi-cheque attempts are not separately limited.
- The v1 UI does not let the creator choose expiry; only the internal validated override exists.
- The SQLAlchemy C-extension wheels were blocked by host policy, so tests used the pure-Python fallback. The database and Redis are real.

---

## 22. Phase 9 — Account, referrals, levels, and transaction history

**Status:** implemented and verified locally; correction pass applied. Live Telegram smoke verification not executed.

**Base commit:** `69c6208` (`feat: implement phase 9 account, referrals, history, and levels`); CI retrigger `ee097fc`. The correction pass is the additive commit `fix: complete phase 9 history and levels UI`; no history was rewritten or force-pushed.

### 22.1 Scope delivered

- Account profile aggregates available Points, reserved Points, completed tasks, campaign count, referral totals, current level, and next level from PostgreSQL.
- Referral dashboard shows the user's code/deep link, invited count, paid Points, and pending accrual, and explains that pending accruals are not spendable.
- Transaction history is paginated, posted-only, and deterministic. It covers all financial activity the user owns, not only direct `user_available` entries.
- Levels & Benefits is a dedicated screen reachable from My Account. It lists every active level with threshold, localized name, localized description, current marker, progress, benefits, and a display-only notice. Maximum-level and no-level states are explicit.
- Level assignment remains data-driven and atomic during settlement; benefit values are not enforced and no reward/limit formula was added.

### 22.2 History ownership and projection

A posted transaction is visible when it touches one of the user's financially owned accounts:

- the user's own `user_available`;
- `campaign_escrow` for campaigns whose `owner_id` is the user;
- `attempt_escrow` for attempts under those campaigns;
- `cheque_escrow` for cheques whose `creator_id` is the user.

Ownership uses real foreign keys (`Campaign.owner_id`, `Task.campaign_id`, `TaskAttempt.task_id`, `Cheque.creator_id`), never transaction metadata. One transaction appears at most once per user.

The displayed amount is documented per operation rather than a blind sum of every owned entry. When the transaction touches `user_available`, the net available change is shown; otherwise the net owned-escrow change is shown. `attempt_reserve` and `attempt_release` are excluded because they only reclassify the advertiser's own escrow and would duplicate the funding and settlement lines. `referral_accrual` remains invisible because it touches only system accounts.

Each row shows date/time, localized operation label, signed user-perspective amount, localized status, and a safe reference: campaign title for campaign transactions, the attempt's campaign title for task attempts, and `Cheque #<id>` for cheques. No raw metadata, secrets, internal notes, or unnecessary internal identifiers are selected or rendered.

### 22.3 Levels and localization

- `application/levels.py` builds a display model from active `levels` rows ordered by `sort_order`, threshold, and id. It resolves current from the active persisted `current_level_id`, falling back to the highest reached active threshold, and resolves next as the lowest active threshold above the completed count.
- The former hardcoded `starter/bronze/silver/gold/platinum` whitelist was removed. Names and descriptions come from `Level.name_message_key` and `Level.description_message_key`; unknown keys fall back to the code so an operator can add a level without a code change.
- Benefits are rendered generically from the JSONB value with localized known labels and a humanized fallback. They are display-only.
- Account, referral, history, and levels screens are fully localized in RU and EN, including operation labels, statuses, references, level descriptions, benefit labels, and display-only copy. No visible handler copy is hardcoded.

### 22.4 Verification (8 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **435 passed** in 163.75 s (previous Phase 9/CI baseline: 426) |
| Focused Phase 9/account/referral/start-flow set | **45 passed** |
| New real-PostgreSQL history/levels tests | **6 passed** |
| `alembic check` | no new upgrade operations (head `e7a4c2d9b1f6`) |
| Fresh-database migration and downgrade test | passed inside the full suite |
| `ruff check .` and `ruff format --check .` | passed |
| RU/EN `pybabel compile` | passed |
| `uv lock --check` | passed |

The 9-test increase over 426 is exactly the new coverage: six real-PostgreSQL history/levels scenarios plus three Levels screen/keyboard/navigation tests. No existing test was weakened or removed; the account fixture and keyboard expectation were updated for the new profile keys and Levels button.

### 22.5 Known limitations

- Live Telegram UX for history, referrals, and Levels & Benefits was **not executed** because no controlled bot/chat environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- Benefits are display-only. No eligibility, discount, limit, or payout effect is attached to them in Phase 9.
- No admin UI edits levels or benefit JSON; operators change rows directly.

---

## 23. Phase 10 — Telegram Stars top-ups and refunds

**Status:** implemented and verified locally, including the recovery/idempotency hardening pass; live Telegram payment not executed.

**Base commit:** `9a87574` (Phase 9 correction), implemented in `ab9345c`. The hardening pass is an additive commit on top of `ab9345c`; history is not rewritten or force-pushed.

### 23.1 Scope delivered

- Five seeded top-up packages (`stars_50`, `stars_100`, `stars_250`, `stars_500`, `stars_1000`) at 10 Points per Star.
- Private-chat `XTR` invoices with exactly one `LabeledPrice`, no `provider_token`, bounded title/description, opaque payload, and a durable immutable order snapshot.
- A thin top-up screen reachable from Account and `/topup`, with a safe inline buy callback bound to the Telegram owner and issue time.
- Pre-checkout validation and a fast answer, with no credit at this stage.
- `successful_payment` settlement with atomic event + ledger + order + waiver + outbox, charge-id uniqueness, owner/amount/currency validation, duplicate handling, and anomaly routing.
- Full-refund saga with `refund_escrow`, a UUID operation, a committed `sent` marker before the external call, and `reconciling` plus `getStarTransactions` evidence when the outcome is unknown.
- Fee waiver grant on a qualifying validated purchase and forward-only revocation on refund.
- Localized `/paysupport` and transaction-history visibility for top-ups and confirmed refunds with a `PS-<order_id>` reference and no secrets.
- Worker jobs for expired-order cleanup and due-refund reconciliation, followed by recovery of refunds stranded in `reserved`.
- A hardening pass that recovers abandoned `reserved` refund operations, freezes settlement to the stored Point snapshot, distinguishes same-order duplicate payments from cross-order charge collisions, makes one rendered buy action create at most one order/invoice, and gives every invoice a non-empty URL-safe start parameter so forwarded copies cannot keep an active Pay button.

### 23.2 Settlement and refund state machines

Order states: `created → invoice_sent → pre_checkout_passed → paid`; `created`/`invoice_sent`/`pre_checkout_passed` can expire to `failed`; settlement-eligible states may transition to `paid` with a late/out-of-order anomaly; `failed`/`support_review`/refund states never auto-credit. `paid → refund_pending → refunded`, with `refund_pending → paid` on a definitive rejection and `refund_pending → reconciling → refunded|paid` for an unknown outcome. Insufficient or spent Points go to `support_review` without an external call.

Ledger postings: top-up `payment_clearing −P` / `user_available +P`; refund reserve `user_available −P` / `refund_escrow(order) +P`; confirmed refund `refund_escrow(order) −P` / `payment_clearing +P`; rejection releases escrow back to available. Every posting uses the existing balanced double-entry service and integer Points.

Idempotency: unique order `payload`, unique non-null `telegram_payment_charge_id`, partial unique index on successful-payment `charge_id`, unique `(order_id, operation_id)` refund key, unique open refund operation per order, unique waiver `source_order_id`, and deterministic outbox keys. `update_id` is never a financial identity.

### 23.3 Waiver and support behavior

A validated top-up of at least `economy.waiver_min_stars` (default 50) creates an active waiver from `paid_at` for `economy.waiver_hours` (default 24). Existing campaign settlement resolves it per ADR-064; historical settlements are not rewritten. A confirmed refund revokes only the future unused portion.

`/paysupport` is RU/EN, lists at most three recent orders with `PS-<order_id>` and localized status, explains what to report, never asks for secrets, and never promises a refund before confirmation. History shows each top-up and each confirmed refund once, with a localized label, signed Points, date/time, status, and the same safe reference; internal `refund_reserve`/`refund_release` rows are excluded.

### 23.4 Verification (9 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **473 passed** in 150.62 s |
| New Phase 10 real-PostgreSQL tests | **20 passed** |
| New Phase 10 UI/adapter tests (fake gateway, no network) | **18 passed** |
| Phase 9 and start-flow regressions | passed inside the full suite |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` and `ruff format --check .` | passed |
| RU/EN `pybabel compile` | passed |
| `uv lock --check` | passed |

The 38-test increase over the Phase 9 435 is exactly the Phase 10 coverage: 20 real-PostgreSQL payment/refund/waiver/history scenarios and 18 UI/adapter scenarios. No existing assertion was weakened; the account keyboard and router registration tests were updated to include the new top-up button and payments router.

### 23.5 Known limitations

- Live Telegram `sendInvoice`, pre-checkout, `successful_payment`, `refundStarPayment`, `getStarTransactions`, and `/paysupport` flows were **not executed** because no controlled live payment environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- No admin/support refund UI exists in Phase 10. Refund operations are an application service for tests and future support tooling; spent-Points cases remain in `support_review`.
- Partial refunds, direct balance edits, withdrawals, and peer-to-peer transfers are intentionally not implemented.
- Phase 11 (Mandatory Subscription Check) was not part of Phase 10; see section 24 for the later implementation.

### 23.6 Hardening pass — recovery, snapshots, and idempotency

Base commit `ab9345c`; this pass is additive and does not rewrite history.

- **Reserved-refund recovery.** `recover_reserved_refunds` runs before reconciliation in the worker. It selects `refund_pending` orders whose open operation is still `reserved` and older than `STAR_REFUND_RESERVED_GRACE_SECONDS` (60 s), locks the order, re-verifies reserved Points, full-order amount, charge snapshot, the order's own funded escrow, and owner existence, then commits `reserved → sent` before the single external call. Concurrent workers cannot both claim. An invalid reservation escalates to `support_review` in a durable transaction without a call; `sent`/`unknown` stay on evidence-based reconciliation and are never blindly retried. A definitive rejection releases escrow, an ambiguous result becomes `reconciling`, success finalizes `refunded`, and a finalization failure becomes `unknown`.
- **Immutable Point snapshot.** Settlement validates only Telegram-owned facts (`XTR`, exact Stars, charge, owner, state) and credits the stored `order.points_amount`. The live policy is read only for the waiver. Package Points must equal the seeded baseline or the current policy, so an arbitrary package value fails as misconfigured while a policy change applies to new orders only.
- **Charge collision.** When the `successful_payment` event insert loses the unique charge conflict, the service re-reads the winner. Same order is a harmless duplicate with zero credit; a different order writes `successful_payment_charge_collision` with the conflicting order id, moves to `support_review`, and never credits. The pre-insert path uses the same anomaly code.
- **Callback and invoice idempotency.** `PayCallback.request` is an 8-hex per-render token. `create_order` locks the buyer row and derives a deterministic payload from `(user, package, request)`; the unique payload constraint makes repeated/concurrent delivery of one render return the same order (`reused=True`). The handler claims `created → invoice_sent` (null message id) in a committed transaction before `sendInvoice`, so a duplicate gets `topup.invoice_pending` and no second invoice. A new render, a different package, or a purchase after completion/expiry still creates a new order. No Redis or in-memory-only lock is used.
- **Forwarded invoices.** The adapter requires a non-empty `^[A-Za-z0-9_-]{1,64}$` `start_parameter`, defaulting to the opaque order payload, and passes it to `send_invoice`. No secret is included; payload/owner/amount/state checks are unchanged.

Verification (11 December 2026, Python 3.14.10):

| Check | Result |
|---|---|
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **482 passed** in 161.20 s |
| New hardening real-PostgreSQL tests | 7 passed (reserved success with grace skip, definitive rejection release, unknown + reconciliation, two-worker at-most-once claim, broken-reservation escalation, snapshot survives policy change, concurrent cross-order collision) |
| New hardening UI tests | 2 passed (sequential repeated/new/different-package callbacks, concurrent duplicate callback sends one invoice); adapter assertions extended for `start_parameter` |
| Focused hardening tests repeated 5× | passed every run (no flake) |
| Phase 10 focused suite | 47 passed |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` / `ruff format --check .` | passed (135 files already formatted) |
| RU/EN Babel compile | passed |
| `uv lock --check` | passed |

The 482 total is the previous 473 plus 9 hardening tests. No existing assertion was weakened. Live Telegram `sendInvoice`, pre-checkout, payment, refund, `getStarTransactions`, and `/paysupport` remain **untested live**; this pass used a fake gateway against real PostgreSQL/Redis and does not claim a live pass.

### 23.7 Invoice-dispatch reliability correction (11 December 2026)

**Status:** complete; Phase 10 remains complete after this correction pass; Phase 11 not started. Live Telegram delivery not observed.

- **Definitive versus ambiguous errors.** `handle_pay_callback` now branches on the adapter classification. A `DEFINITIVE` `sendInvoice` rejection marks the order `failed`, records `invoice_send_failed`, and shows the localized creation failure. A `TEMPORARY`, `UNKNOWN`, or unexpected adapter exception is treated as uncertain delivery: the claimed `invoice_sent` state and null `invoice_message_id` are preserved, `invoice_delivery_unknown` is recorded, and the user is told that delivery could not be confirmed and the invoice may still have arrived. No automatic retry occurs.
- **Ambiguously delivered invoice remains payable.** Because the order stays `invoice_sent`, a legitimate pre-checkout is accepted and a legitimate `successful_payment` settles normally. The tests verify one 500-Point credit and no second event or credit on a duplicate update. A repeated callback delivery for the same rendered action returns `topup.invoice_pending` and sends no second invoice. Abandoned orders still expire through the existing worker.
- **Monotonic message-id persistence.** `mark_invoice_sent` may fill a null id while the order is `invoice_sent`, `pre_checkout_passed`, or `paid`; it preserves the current status and never downgrades to `invoice_sent`. A same-id retry is an idempotent no-op. A different stored id is not overwritten and records `invoice_message_id_conflict`. A response for a closed or refunding order records `invoice_message_after_order_closed` without reopening it.
- **No schema change.** `invoice_message_id` remains nullable metadata. The order, charge-id, payment-event, ledger, and refund constraints are unchanged.

Verification (11 December 2026, Python 3.14.10):

| Check | Result |
|---|---|
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **489 passed** in 166.82 s |
| New invoice-ambiguity tests | 2 passed (ambiguous network result stays payable; unexpected adapter error keeps the claim) plus a definitive-rejection assertion |
| New message-id race tests | 3 PostgreSQL tests (pre-checkout advance, paid advance with no second credit, conflicting id) and 2 handler-level race tests (pre-checkout and payment before id persistence) |
| Phase 10 focused suite | 54 passed |
| Phase 9 history/levels regressions | 12 passed |
| New focused tests repeated 3× | passed every run |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` / `ruff format --check .` | passed |
| RU/EN Babel compile | passed |
| `uv lock --check` | passed |
| CI | [run 48882842054](https://github.com/DKlods/pr-point/actions/runs/48882842054) — success (implementation commit `75b8b18`) |

Live Telegram `sendInvoice` delivery, pre-checkout, payment, refund, `getStarTransactions`, and `/paysupport` were **not executed**. The correction was verified with a fake gateway against real PostgreSQL and Redis; it does not claim a live pass.

---

## 24. Phase 11 — Mandatory Subscription Check (ОП)

**Status:** implemented and verified locally; live Telegram membership/invite behavior not executed. Phase 12 not started.

**Base commit:** `1f2373a` (Phase 10 invoice-dispatch verification). Implementation is additive; history was not rewritten.

### 24.1 Scope delivered

- Owner-scoped mandatory-subscription management: create the default config implicitly, add public channels/groups, verify chat type and bot administrator rights before persisting, mark items required/optional, reorder, remove items, pause/resume one resource or the config, and view recent check history.
- Managed chats are owner-scoped rows with soft removal, access state, bot member status, and optional encrypted private invite links.
- Participant verification reads a snapshot, calls Telegram outside any database transaction, records per-resource outcomes and one check run, and derives a localized aggregate.
- Aggregate semantics: required items gate; `pass` requires every required item to pass; any definite required miss is `fail`; pass + unresolved is `partial`; only unresolved/error is `error`; no items is `error`; optional-only is a display pass but never a global gate.
- A private invite link is stored as an AES-256-GCM envelope plus a keyed HMAC fingerprint. Keys are derived by HKDF from the retained cheque keyring with distinct lookup/ciphertext labels; no new secret is introduced. Owner screens show only `https://t.me/+••••••••`. Missing key material disables the feature.
- Private invite links are rejected as add targets because `getChat` cannot resolve a token; the owner must add the bot first and use the real chat id.
- Dedicated Redis rate-limit scopes: `mandatory_verify`, `mandatory_add`, `mandatory_access_check`, `mandatory_config`, `mandatory_callback`. Redis failure fails closed.
- `/start` global gate is opt-in through `MANDATORY_GLOBAL_CONFIG_ID`. It requires an active config, a trusted `admin` owner, and at least one required item. With no trusted policy, `/start` is unchanged. A failing/unavailable gate never shows the menu and never grants access.
- `my_chat_member` now updates mandatory metadata and enqueues one durable owner notification per real status change; restoration never auto-resumes, and owner-removed chats stay removed. Phase 4 campaign pause behavior is unchanged.
- Full RU/EN copy for menu, management, wizard prompts, results, errors, confirmations, gate messages, and owner notifications. Callback data is language-neutral and re-validated for action, freshness, Telegram owner, and SQL ownership.

### 24.2 Separation from Earn

ОП reads and writes only `managed_chats`, `mandatory_subscription_configs`, `mandatory_subscription_items`, and `mandatory_subscription_check_runs`. It never creates Points, ledger postings, `task_completions`, settlements, referral events, or payment rows. Check runs are audit/UX support, not a reward source.

### 24.3 Database and transactions

No migration was required: the four tables and constraints already existed at head `b3f6a1c9d2e4`. `alembic check` reports no new operations.

Owner mutations use a `UnitOfWork` and `SELECT … FOR UPDATE` on the owner/config/chat/item rows. Item insertion is idempotent; reordering temporarily parks rows above the current maximum before assigning contiguous orders, avoiding the unique `(config_id, sort_order)` constraint. Participant checks snapshot the plan in one session, release it, call the gateway, then record in a new `UnitOfWork`; Telegram is never called inside an open transaction.

`details` stores only managed-chat id, required flag, per-item result, member status, retry-after, and safe reason/blocked detail. It never stores invite links or raw Telegram payloads.

### 24.4 Verification (13 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Focused Phase 11 suite | **19 passed** in 8.09 s |
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **508 passed** in 181.08 s |
| Phase 4 subscription/start-flow/locale regressions | passed inside the full suite |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` | passed |
| `ruff format --check .` | passed |
| RU/EN Babel compile | passed |
| `uv lock --check` | passed |

The 19-test increase over the Phase 10 baseline of 489 is exactly the Phase 11 coverage. No existing assertion was weakened; the dispatcher wiring test was extended for the new `mandatory` router.

### 24.5 Known limitations

- Live Telegram `getChat`, `getChatMember`, `getBotChatMember`, private invite joins, and `my_chat_member` delivery were **not executed** because no controlled bot/chat environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- The global gate is disabled unless an operator explicitly sets `MANDATORY_GLOBAL_CONFIG_ID` to a trusted, admin-owned, active config with at least one required item. There is deliberately no UI that promotes an owner config to a global policy; that deployment decision remains an operator responsibility (ADR-113).
- Private invite links are decrypted server-side only to build participant URL buttons. There is no admin "reveal" screen or audit row, and the bot cannot revoke a replaced Telegram invite.
- Live rate limiting used real Redis in tests, but no production traffic volume was exercised.

---

## 25. Phase 11 corrective pass — resource pauses and Telegram access errors (13 December 2026)

**Status:** both P0 Phase 11 defects corrected and verified locally; live Telegram membership/access behavior not executed; Phase 12 not started.

**Base commit:** `d080aa0` (Phase 11 implementation). **Corrective commit:** `fix: preserve mandatory resource pauses and access state`. The pass is additive; no history was rewritten.

### 25.1 Defect 1 — manual pause and restoration were conflated with observed access

The previous implementation stored both observed Telegram permissions and lifecycle in `access_state`. `apply_access()` and `handle_bot_access_change()` overwrote a manual `paused` state with `ok`, and `resume_chat()` only checked that a resource was already `ok` rather than performing an explicit transition.

Corrected state model, using the existing `managed_chats` columns (no migration):

| Field | Meaning |
|---|---|
| `bot_member_status` | Last definitively observed Telegram bot-member status. Only a successful observation or a definitive access failure writes it; transport errors never do. |
| `access_state` | Resource lifecycle: `ok`, `paused`, `missing_rights`, `chat_not_found`, `kicked`, or `unknown`. It is not overwritten merely because Telegram reports administrator rights. |
| `can_check_members` | A fresh successful access check has confirmed that the bot can check members. A pause invalidates it; restoration does not set it. |
| `removed_at` | The owner removed the resource. Owner removal is distinct from bot removal/kick. |

Transitions:

- **Pause:** `access_state = paused`, `can_check_members = false`; observed permission metadata is unchanged.
- **Check Access success while paused:** observed metadata and `last_checked_at` update, `can_check_members = true`, but `access_state` stays `paused`. No implicit resume.
- **`my_chat_member` restoration:** observed metadata updates to administrator, but lifecycle stays paused or access-loss-blocked and `can_check_members` stays false.
- **Access loss:** lifecycle becomes `missing_rights` / `chat_not_found` / `kicked`, `can_check_members = false`. A manual pause remains paused.
- **Recovery after access loss:** a fresh successful Check Access sets `can_check_members = true` but keeps the lifecycle blocked. Only explicit Resume changes it to `ok`.
- **Resume:** fails if the resource is removed, the bot is not currently an administrator, no fresh successful check has completed, or the lifecycle is not resumable.
- **Remove:** soft-removes the resource and deletes its items. A later check or membership update never resurrects it; only an explicit re-add may.

Participant verification now blocks every non-`ok` lifecycle and every resource whose `can_check_members` is false. A locally blocked target is not treated as a new Telegram access observation.

### 25.2 Defect 2 — transient Telegram failures became persisted permission loss

`refresh_managed_chat_access()` previously called `apply_access_failure()` for every `TelegramCallError`, and that method mapped every non-`chat_not_found` failure to `missing_rights`.

Corrected classification:

| Failure | Persisted effect |
|---|---|
| `CHAT_NOT_FOUND` | `access_state = chat_not_found`, `can_check_members = false` |
| `BOT_NOT_ADMIN` | `access_state = missing_rights`, `can_check_members = false` |
| `BOT_REMOVED` | `access_state = kicked`, `can_check_members = false` |
| `RATE_LIMITED` | no persisted change; `retry_after` preserved on the classified error |
| `NETWORK` | no persisted change |
| `SERVER` | no persisted change |
| `UNKNOWN` | no persisted change |
| `INVALID_REQUEST` | no persisted change |

A temporary failure neither clears a healthy state nor clears an existing block. The handler still receives a localized retryable error and the UI starts no retry loop. `SubscriptionVerifier` participant-membership semantics are unchanged.

### 25.3 Regression coverage

Added real-PostgreSQL coverage for manual pause with Check Access and Resume; `my_chat_member` restoration while paused; permission loss and restoration; recovery requiring Check Access then Resume; removed resources; in-flight participant checks after a pause; duplicate and out-of-order membership updates; concurrent Check Access vs Pause and Resume vs an unfinished check; every transient and definitive access-check error class; blocked resources remaining blocked; and a later successful check updating observed permissions normally.

Concurrency cases were repeated three times. The full suite grew from 508 to 529 tests.

### 25.4 Verification (13 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Focused Phase 11 suite | **40 passed** in 21.03 s |
| Phase 4 subscription/verification/start-flow regressions | **86 passed** in 22.07 s |
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **529 passed** in 221.24 s |
| Concurrency cases repeated 3× | passed on every run |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` | passed |
| `ruff format --check .` | passed |
| RU/EN Babel compile | passed |
| Localization parity (`test_locales.py`) | **17 passed** |
| `uv lock --check` | passed |

### 25.5 Known limitations

- Live Telegram `getChat`, `getChatMember`, `getBotChatMember`, private invite joins, and `my_chat_member` delivery were **not executed** because no controlled bot/chat environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- A stale `my_chat_member` loss update can conservatively block an active resource until the next successful Check Access and Resume. It can never reactivate or resume a resource by itself.

## 26. Phase 11 corrective pass — stale policy after membership checks (13 December 2026)

**Status:** P0 snapshot-consistency defect corrected and verified locally; live Telegram membership behavior not executed; Phase 12 not started.

**Base commit:** `376b16b` (`fix: preserve mandatory resource pauses and access state`). **Corrective commit:** `fix: revalidate mandatory policy after membership checks`. The pass is additive; no history was rewritten.

### 26.1 Defect and root cause

`prepare_check()` read the config, items, and managed chats in one read transaction, released it, and then `run_mandatory_check()` awaited Telegram outside any transaction. `record_check()` accepted the caller-computed aggregate, inserted the check run, and `_apply_check_access()` only reconsidered items whose outcome was an access problem. A successful `getChatMember` result was therefore trusted even if a concurrent Pause, config pause, item add/remove/flag change, resource removal, chat identity change, or trusted-admin revocation had committed in the meantime. The stale result could be persisted and displayed as `PASS`, including at the global gate.

The defect was reproduced first with a fake gateway blocking inside `getChatMember`, a committed resource pause, and a released success: the old code returned `PASS`.

### 26.2 Correction — final-decision revalidation

`record_check()` is now the linearization boundary. After Telegram returns, it opens one write transaction and locks rows in the order `users` (when global trust is required) → config → managed chats in id order → items. It re-reads each row with `populate_existing=True` and accepts the candidate aggregate only when all of the following still match the snapshot:

- config exists, same owner and name, active when required, trusted `admin` owner for the global gate, and at least one required item;
- current item mapping equals the planned `managed_chat_id` → (`telegram_chat_id`, `is_required`) mapping; added, removed, replaced, or flag-changed items invalidate;
- every current policy resource is owner-matched, not removed, `access_state = ok`, `can_check_members = true`, and `updated_at` unchanged;
- ordering alone is safe because results are keyed by managed-chat id.

A concurrent mismatch is persisted as `error` with reason `policy_changed`; a resource already blocked and still blocked yields `error`/`resource_unavailable`. The run retains per-item outcomes, `snapshot_valid = false`, and the would-be `candidate_result`. Nothing is returned or persisted as `PASS`, no retry starts, and no resource is auto-resumed. The global gate also denies when its policy becomes unresolved after the entry check. Telegram calls remain outside all database transactions. No migration was needed.

### 26.3 Regression coverage

Added deterministic, event-driven races covering resource pause, config pause, new required item, required/optional change in both directions, resource removal, config item removal, item replacement, chat identity change, ordering, trusted-admin revocation, global-gate config pause/new required item/resource removal, policy invalidation after gate entry, and no-change control passes. Each asserts report, gate decision, PostgreSQL state, and the persisted check-run details. Existing access-state tests were rerun unchanged. Concurrency cases were repeated three times.

### 26.4 Verification (13 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Focused Phase 11 suite | **57 passed** in 27.09 s |
| Phase 4 subscription/verification/start-flow regressions | **86 passed** in 17.87 s |
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **546 passed** in 152.27 s |
| New concurrency cases repeated 3× | **17 passed** each run (9.01 s / 8.51 s / 8.95 s) |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` | passed |
| `ruff format --check .` | passed (139 files) |
| RU/EN Babel compile | passed |
| Localization parity (`test_locales.py`) | **17 passed** |
| `uv lock --check` | passed |

### 26.5 Known limitations

- Live Telegram `getChatMember`, `getChatMember` access checks, and `my_chat_member` delivery were **not executed** because no controlled bot/chat environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- A policy mutation that commits after the final write transaction is outside the decision it audited; the next check or gate entry observes the new policy. No unbounded retry or in-memory/Redis snapshot is used.
- Phase 12 has not started and requires separate review and explicit authorization.

## 27. Phase 11 corrective pass — optional resources remain non-gating (15 December 2026)

**Status:** semantic regression corrected and verified locally; live Telegram not executed; Phase 12 not started.

**Base commit:** `d62b53f` (`fix: revalidate mandatory policy after membership checks`). **Corrective commit:** `fix: keep optional mandatory resources non-blocking`. The pass is additive; no history was rewritten.

### 27.1 Defect and root cause

`MandatorySubscriptionService._validate_snapshot()` applied `updated_at`, `access_state = ok`, and `can_check_members = true` checks to every target, regardless of `target.is_required`. `aggregate_result()` correctly ignored optional failures, but the final validator converted a required-only `PASS` into `ERROR` whenever an optional resource was paused, lacked a fresh access check, or had been blocked by a Telegram access error. This violated ADR-115 ("only required items gate access") and effectively made optional resources gates.

The regression was reproduced with a mixed config (one required, one optional resource): pausing the optional resource or setting `can_check_members = false` before verification, or pausing the optional resource while `getChatMember` was in flight, returned `ERROR` instead of `PASS`.

### 27.2 Correction

`_validate_snapshot()` now separates policy identity from resource availability:

- **All items (required and optional):** validate the exact `managed_chat_id` → (`telegram_chat_id`, `is_required`) mapping, config identity, chat owner identity, unchanged Telegram chat id, and `removed_at IS NULL`. Added, removed, replaced, or flag-changed items and identity/ownership changes still invalidate the snapshot; owner removal of an optional resource is still rejected.
- **Required items only:** validate `access_state = ok`, `can_check_members = true`, and unchanged `updated_at`. Concurrent pause, access loss, removal, or mutation of a required resource still fails closed as `error`/`policy_changed`.
- **Optional items:** pause, missing fresh access check, blocked lifecycle, lost bot access, definitive Telegram access errors, and `updated_at` changes caused by access-state transitions no longer block a required-resource pass. Optional per-item outcomes remain recorded and persisted.

ADR-115 aggregate rules are unchanged; `aggregate_result()` was not modified. ADR-118 locking, transaction boundaries, and fail-closed required-resource protections remain intact. No migration was required.

### 27.3 Regression coverage

Added 11 deterministic test cases covering paused optional resource, optional `can_check_members = false`, optional definitive Telegram access error, subsequent verification after an optional resource is blocked, optional pause during in-flight `getChatMember`, required pause with optional present during in-flight check, required/optional flag changes in both directions with a mixed policy, optional item removal, optional item replacement, and optional resource owner removal during an in-flight check. Each asserts aggregate result, per-item statuses, `snapshot_valid`/reason/candidate fields, persisted check-run records, and PostgreSQL state. Concurrency cases were repeated three times; previous concurrency and access-state tests were rerun unchanged.

### 27.4 Verification (15 December 2026, Python 3.14.10)

| Check | Result |
|---|---|
| Focused Phase 11 suite | **68 passed** in 31.31 s |
| Phase 4 subscription/verification/start-flow regressions | **86 passed** in 16.23 s |
| Full `pytest -q` with live PostgreSQL 18.7 / Redis 8.10.3 | **557 passed** in 169.23 s |
| New concurrency cases repeated 3× | **24 passed** each run (11.66 s / 12.35 s / 11.85 s) |
| `alembic check` | no new upgrade operations (head `b3f6a1c9d2e4`) |
| `ruff check .` | passed |
| `ruff format --check .` | passed (139 files) |
| RU/EN Babel compile | passed |
| Localization parity (`test_locales.py`) | **17 passed** |
| `uv lock --check` | passed |

### 27.5 Known limitations

- Live Telegram `getChatMember`, access checks, and `my_chat_member` delivery were **not executed** because no controlled bot/chat environment was available. This is an honest limitation, not a claimed pass.
- The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used SQLAlchemy's supported pure-Python fallback. PostgreSQL and Redis were real.
- Optional resources still appear in verification screens and check-run details; their failures are visible but non-gating. Configuration identity changes for optional items still fail closed.
- Phase 12 has not started and requires separate review and explicit authorization.

## 28. Phase 12 — Auto Tasks from Channels (16–17 December 2026)

**Status:** implemented locally and verified against real PostgreSQL and Redis; live Telegram staging not executed; Phase 13 and Phase 14 not started.

**Baseline commit:** `8212721` (`fix: keep optional mandatory resources non-blocking`).

### 28.1 Delivered

- **Schema/models/migration** `f1a2b3c4d5e6` (revises `b3f6a1c9d2e4`): `auto_source_status`/`auto_work_status` enums, `auto_source_connections`, `auto_source_requests`, `auto_source_posts`, `auto_campaigns` extensions (`source_connection_id`, `queue_epoch`, capacity fields, partial unique index one-active-per-source), `auto_campaign_work`, `telegram_update_inbox` with PK `(bot_id, update_id)`, and `Task` source snapshot columns (`target_url`, source chat/message/revision/post id). Downgrade drops only Phase 12 objects.
- **Auto sources (`application/auto_sources.py`)** D6: public channel + username required, owner-bound single-use `ChatShared`, stale-vs-`left`/`kicked` guard, membership-only reception, loss disables ingestion/pauses campaign/tasks/invalidates work/bumps epoch, restoration observational only, explicit reconnect then explicit resume.
- **Ingestion (`application/ingestion.py`)** D2/D4/D7: pre-lock inbox claim as first statement, channel post discovery with permanent unique source identity, capacity cap (default 100) terminal `deferred_queue_full` tombstone with rate-limited owner notice, edit revision bump with duplicate/out-of-order guard and immediate pending-work cancellation; active attempts preserved.
- **Auto campaigns (`application/auto_campaigns.py`)** D1/D3/D5: immediate activation after funding, minimal config, derived `max_completions`, one-active-per-source enforcement, expire-through-drain job.
- **Worker (`application/auto_worker.py`, `workers/runtime.py`)** Option B: lease claim, revalidation under ordered locks (`source → AutoCampaign → post → work → Campaign`), task+URL snapshot creation, stale-epoch/inactive/source-unavailable/edited/capacity/deferral terminalization, exponential backoff 30s base/1h max/8 attempts, bounded lease-aware sweep, deferral expiry.
- **Finance/settlement** D8: campaign-level completion accounting for auto campaigns, draining/epoch bump on capacity/expiry, completion remainder refunded once including `B0 mod G`, staged cancellation/expiry refunds via existing `CampaignRefundOperation` + `WalletLedgerService` helpers only.
- **Custom polling runner (`bot/polling.py`, `bot/app.py`)** durable critical-update transactions, offset advances only after commit, failed tx stops batch without advancing, rejected selections consumed to avoid blocking offset, dedicated non-pooled PostgreSQL advisory-lock singleton per bot token, lock-connection loss stops without silent reconnect. `allowed_updates` includes channel post types.
- **UI/localization** owner "Auto posting" screen, channel selection via `KeyboardButtonRequestChat`, minimal title/budget/gross wizard and immediate-funded campaign creation; RU/EN catalogs compiled (`.po` + `.mo`).
- **Docs** `PRODUCT_SPEC.md` AUTO-01..06 corrected (including AUTO-04 budget-exhaustion wording), `TELEGRAM_LIMITATIONS.md`, `ARCHITECTURE.md`, `DECISIONS.md` ADR-120..124.

### 28.2 Validation (17 December 2026, Python 3.14.10, pinned dependencies)

| Check | Result |
|---|---|
| Full `pytest -q` with real PostgreSQL 18.x / Redis 8.x | **578 passed** in 240.75 s |
| Phase 12 focused suite (`tests/test_phase12_auto.py`) | **21 passed** in 13.24 s |
| Repeated Phase 12 concurrency/polling subset (3 runs) | **5 passed** each run (3.59 s / 3.13 s / 3.15 s) |
| Repeated existing campaign concurrency tests (3 runs) | **4 passed** each run (3.63 s / 3.54 s / 3.76 s) |
| `tests/test_migration_postgres.py` (upgrade head, table set, `alembic check`, clean downgrade to zero enums) | **1 passed** |
| `alembic check` | No new upgrade operations detected (head `f1a2b3c4d5e6`) |
| `ruff check src tests migrations` | passed |
| `ruff format --check src tests migrations` | passed (128 files) |
| Localization parity (`tests/test_locales.py`) | **17 passed**; RU/EN compiled with Babel |
| Type checker | not configured in repository |

### 28.3 Known limitations

- Live Telegram staging (real bot receiving `channel_post`, `edited_channel_post`, `my_chat_member`, `ChatShared`, `getUpdates` against Telegram) was **not executed**; no controlled bot/channel environment was available. All Telegram inputs were simulated in tests while PostgreSQL/Redis locking, constraints, inbox concurrency, advisory locks, and rollback were real.
- The owner UI exposes the minimal title/budget/gross flow; country/Premium/retention/expiry fields are supported by the service layer but not yet exposed in the Phase 12 screens.
- No proactive campaign-expiry worker existed before Phase 12; auto expiry drains through a worker job and the existing settlement/release paths.
- Phase 13 and Phase 14 have not been started.

## 29. Phase 12 post-implementation corrective hardening (18–20 December 2026)

**Status:** implemented locally and verified against real PostgreSQL and Redis; live Telegram staging not executed; Phase 13 and Phase 14 not started.

**Baseline commit:** `08f19dbdf02e0e57cb0d51e5416b2c15b5f5a495`. The pass is additive/corrective; no Phase 12 history was rewritten.

### 29.1 Corrections

- **P0 settlement reservation pressure (ADR-123):** replaced bare `escrow_low` draining with reservation-aware states. Auto campaigns keep `ACTIVE` and `AutoCampaign.is_active = true` with no epoch bump while `C < M` and `C + A >= M`; new Starts are rejected temporarily and posts defer under queue policy. Permanent exhaustion `C >= M` deactivates the `AutoCampaign`, increments `queue_epoch`, completes only after all active reservations resolve, and refunds `B0 mod G` once. Expiry/cancellation drains retain explicit reasons and staged refunds. Releasing the final attempt of a capacity drain finalizes the campaign instead of leaving it stuck in `DRAINING`; repeated settlement/finalization never refunds twice. Preserves `R + E + F + C*G = B0`; completion is never inferred from `R < G`.
- **P1 username identity safety (ADR-125, migration `a7d3e9b1c2f4`):** added `verified_username`, `username_verified_at`, and `username_stale` to `auto_source_connections`, backfilled from `username`. Ingestion never falls back to stored `username`; canonical identity is `(source_chat_id, source_message_id)`. A missing/changed username marks the source stale, disables ingestion, deactivates affected `AutoCampaign` rows with an epoch bump, cancels pending/processing work, pauses active campaigns/tasks, notifies the owner, and retains a skipped tombstone. Started attempts remain settleable; old task URLs are never rewritten, rendered, or accepted by Starts; explicit owner re-verification via `ChatShared` on the same canonical chat id restores the snapshot without auto-resume. Manual `view_post` is unchanged.
- **P1 complete auto-campaign wizard:** exposes title, budget, gross cost per completion, derived `max_completions = floor(B0/G)`, optional expiry (1–365 days or skip), Premium-only, and countries, with preview and RU/EN localization; all fields flow into `AutoCampaignDraft`; stale/unsafe sources reject creation. Manual wizard preserved; no scheduling/custom text/retention controls.
- **P1 polling liveness (ADR-121):** dedicated liveness monitor probes the lock-owning connection, serialized with runner probes; losing the lock cancels a blocked `getUpdates`, and the runner revalidates ownership after `getUpdates` returns and before each critical update. Lock loss never processes the returned batch, advances the offset, or silently reconnects; commit-before-ack/inbox dedup preserved.
- **P1 settlement User lock order (ADR-121):** non-locking discovery, then `User -> source -> AutoCampaign -> Campaign -> Task -> TaskAttempt` with ownership/task revalidation; same order on release and in reaction/manual-submission/Web App callers via `lock_attempt_context`; `view_post` discovery stays non-locking. Owner-paused auto campaign resume now also fails closed when its source is stale/unavailable.
- **Docs/localization/tests:** updated `PRODUCT_SPEC` (AUTO-01/03/04/07), `ARCHITECTURE`, `DECISIONS` (ADR-121–123, ADR-125), `TELEGRAM_LIMITATIONS`, `DATA_MODEL`, `STATE_FLOWS`; added `tests/test_auto_channels_ui.py` (16 tests) and expanded `tests/test_phase12_auto.py` to 31 tests; RU/EN catalogs recompiled.

### 29.2 Validation (20 December 2026, Python 3.14.10, pinned dependencies)

| Check | Result |
|---|---|
| Full `pytest -q` with real PostgreSQL / Redis | **604 passed** in 232.31 s |
| Focused Phase 12 suite (`test_phase12_auto.py` + `test_auto_channels_ui.py`) repeated 3× | **47 passed** each run (26.85 s / 26.83 s / 27.23 s) |
| Existing campaign/earn concurrency selection repeated 3× | **16 passed** each run (9.35 s / 9.70 s / 8.78 s) |
| `tests/test_migration_postgres.py` (empty DB, upgrade head, roundtrip downgrade) | **1 passed** (26.20 s) |
| Localization parity (`tests/test_locales.py`) | **17 passed** (0.14 s); RU/EN Babel compile (827 messages each) |
| `alembic current` / `alembic check` | head `a7d3e9b1c2f4`; no new upgrade operations detected |
| `ruff check src tests migrations` | passed |
| `ruff format --check src tests migrations` | passed (129 files) |
| Type checker | not configured in repository |

### 29.3 Known limitations

- Live Telegram staging (real bot receiving `channel_post`, `edited_channel_post`, `my_chat_member`, `ChatShared`, and long-poll `getUpdates` against Telegram) was **not executed**; no controlled bot/channel environment was available. All Telegram inputs and long-poll cancellation were simulated while PostgreSQL advisory locks/locking, constraints, inbox concurrency, and rollback were real.
- The owner wizard now exposes expiry/countries/Premium-only; scheduling, custom instruction text beyond the campaign title, and retention remain unsupported in Phase 12 by design.
- After an owner re-verifies a renamed channel and resumes a previously owner-paused campaign, old task rows may remain as paused/active historical rows with their old URL snapshot; the catalogue and Start-time identity gates keep them hidden and unstartable, and new tasks use the new verified username.
- Budget exhaustion without capacity exhaustion (`C < M`, no active reservation, escrow below one gross cost) still drains/skips new work without a completion-capacity transition; auto completion remains restricted to `C >= M` as required.
- Phase 13 and Phase 14 have not been started.
