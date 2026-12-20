# PR Point — Architecture (Phase 0)

**Status:** Approved architecture — infrastructure and ledger implemented through Phase 2  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (9 December 2026):** `bot`, `workers`, `core`, and `infrastructure` exist; PostgreSQL schema, wallet, ledger, idempotency, reconciliation, registration/menu/profile, all seven Earn task types, advertiser campaign management, the cheque funding/claim/cancel/expiry flow, and Telegram Stars top-ups/refunds with fee waivers are implemented. Admin/support tooling, mandatory subscription checks, auto tasks, and the multi-day retention hold are **not** implemented. Redis is used for health/heartbeat, FSM storage, and rate limiting.

---

## 1. Architecture summary

PR Point is a **modular monolith**. One repository, one domain model, one PostgreSQL database, and one Redis instance back three independently runnable process types:

| Process | Responsibility | First delivery |
|---|---|---|
| `bot` | Telegram updates, commands, callbacks, FSM workflows, rendering | Skeleton + registration/menu in Phase 3 |
| `worker` | Durable outbox, expiries, retention checks, review escalation, auto-task jobs, reconciliation | Heartbeat only; jobs start in later phases |
| `api` | FastAPI endpoints for Telegram Mini Apps and authenticated integrations | Phase 6 (Web App and bot-action integration) |
| `scheduler` | Periodic job dispatch; one elected scheduler | Runs inside `worker` in v1 |

These are **not microservices**. They share the same domain/application code, settings, SQLAlchemy models, and database. There are no internal network calls between business modules and no distributed transactions.

### 1.1 Architectural drivers

1. **Financial correctness** — PostgreSQL transactions, row locks, constraints, idempotency, immutable ledger.
2. **Telegram honesty** — each task type has a verifier matching what Telegram can actually prove.
3. **Operational simplicity** — one VPS, Docker Compose, a small number of processes.
4. **Localization** — RU/EN from launch, no user-facing strings in business code.
5. **Testability** — domain rules testable without Telegram; concurrency testable against real PostgreSQL.
6. **Replaceable edges** — Telegram, Redis, payment, and notification adapters sit behind ports.

---

## 2. System context

```mermaid
flowchart LR
    U[Telegram user] -->|updates| TG[Telegram Bot API]
    TG -->|long polling / webhook| BOT[PR Point bot]
    BOT --> APP[Application services]
    WORKER[PR Point worker] --> APP
    API[PR Point API] --> APP
    APP --> DOMAIN[Domain]
    APP --> PG[(PostgreSQL 18.7)]
    APP --> REDIS[(Redis 8.10.3)]
    WORKER --> PG
    WORKER --> REDIS
    WORKER -->|sendMessage etc.| TG
    API -->|initData / integration| EXT[Web App / partner bot]
    APP --> OUTBOX[(notification_outbox)]
    OUTBOX --> WORKER
```

Trust boundaries:

- Telegram update fields are untrusted until validated by the adapter and application service.
- Callback payloads carry stable identifiers, never trusted amounts or roles.
- Mini App `initData` is untrusted until HMAC/Ed25519 validation and freshness/replay checks pass.
- Integration callbacks are untrusted until authenticated by a scoped key/signature.
- User-authored advertiser content is untrusted display content.
- Redis values are ephemeral and never authoritative for money, campaign budget, cheque state, or settlement.

---

## 3. Container and runtime view

```mermaid
flowchart TB
    subgraph VPS["Linux VPS — Docker Compose"]
        subgraph APP_NET["internal app network"]
            BOT["bot container<br/>aiogram long polling"]
            WORKER["worker container<br/>outbox / expiries / retention"]
            API["api container<br/>FastAPI (phase 6+)"]
        end
        subgraph DATA_NET["private data network"]
            PG[("postgres:18.7<br/>persistent volume")]
            REDIS[("redis:8.10.3<br/>ephemeral")]
        end
        PROXY["reverse proxy / TLS<br/>(only if webhook/API exposed)"]
    end
    TG[Telegram] <-->|HTTPS| BOT
    TG <-->|HTTPS webhook| PROXY
    PROXY <--> API
    BOT --> PG
    BOT --> REDIS
    WORKER --> PG
    WORKER --> REDIS
    API --> PG
    API --> REDIS
```

Production rules:

- PostgreSQL and Redis are not publicly exposed.
- Containers run as non-root.
- `.env` and secrets are outside Git.
- Migrations are an explicit release step, not container startup magic.
- Health checks and restart policies are mandatory.
- Daily backups and a tested restore are launch blockers.

---

## 4. Code boundaries

```text
src/pr_point/
  bot/                  # aiogram presentation layer
    app.py
    routers/
    keyboards/
    middlewares/
    states/
    localization/
  api/                  # FastAPI presentation layer
    app.py
    routes/
    auth/
  application/          # use cases, transaction orchestration
    services/
    ports/
    dto/
  domain/               # pure business rules and stable types
    users/
    tasks/
    campaigns/
    wallet/
    cheques/
    referrals/
    payments/
    moderation/
    mandatory_subscriptions/
    analytics/
    levels/
  infrastructure/       # adapters
    db/
      models/
      repositories/
      unit_of_work.py
    telegram/
    cache/
    outbox/
    payments/
    logging/
  workers/
    main.py
    jobs/
  core/
    config.py
    enums.py
    errors.py
    ids.py
```

**Phase 6 application modules.** The implemented application layer now includes `earn.py` (all seven task categories, preflight, attempts, listing), `settlement.py` (shared exactly-once settle/release), `verification.py` (channel/group), `view_post.py` (timed confirmation), `reactions.py` (reaction normalization/config), `reaction_service.py` (personal update handling), `premium_boost.py` (boost verifier), `web_app.py` (`initData`/nonce service), `submissions.py` (manual evidence and review), `nonces.py`, `clock.py`, and `chat_access.py`. The bot layer adds type-specific screens, a screenshot FSM, review callbacks, and reaction routers. No new financial service or ledger path was introduced.

### 4.1 Dependency rule

```mermaid
flowchart LR
    BOT[bot] --> APP[application]
    API[api] --> APP
    WORKER[workers] --> APP
    APP --> DOMAIN[domain]
    APP --> PORTS[application.ports]
    INFRA[infrastructure] -.implements.-> PORTS
    INFRA --> DOMAIN
    DOMAIN -.must not import.-> BOT
    DOMAIN -.must not import.-> API
    DOMAIN -.must not import.-> INFRA
```

- `domain` imports only the standard library and domain-local modules. It must not import aiogram, FastAPI, SQLAlchemy, Redis, or HTTP clients.
- `application` orchestrates use cases, transactions, idempotency, and outbox writes. It depends on domain and port interfaces.
- `bot` and `api` parse/validate external input, call application services, and render localized responses.
- `infrastructure` implements ports: SQLAlchemy repositories/UoW, Telegram adapter, Redis cache/rate limiter, payment adapter, outbox sender, cryptography.
- `workers` call application services and job handlers; no business rules live only in a worker.

### 4.2 What is forbidden

- Telegram update classes in domain code.
- SQL queries in bot handlers.
- Direct balance mutation in handlers, workers, or admin code.
- A repository deciding business policy or performing settlement.
- Callback data granting admin/owner authority.
- User-facing text in business handlers.
- `create_all()` in production.
- `asyncio.sleep()` as a durable timer.

---

## 5. Request lifecycle

### 5.1 Bot update

```mermaid
sequenceDiagram
    autonumber
    participant TG as Telegram
    participant MW as Middlewares
    participant R as Router/handler
    participant APP as Application service
    participant UOW as Unit of Work
    participant PG as PostgreSQL
    participant OB as Outbox
    TG->>MW: Update
    MW->>MW: dedupe update_id (best effort)
    MW->>MW: resolve/create user, locale, role
    MW->>R: typed event + locale + user context
    R->>R: validate presentation input
    R->>APP: call use case (domain IDs, not labels/amounts)
    APP->>UOW: begin transaction
    UOW->>PG: lock/validate/read
    APP->>PG: write domain rows
    APP->>PG: post balanced ledger transaction (if money)
    APP->>OB: insert notification rows
    APP->>UOW: commit
    UOW-->>APP: committed
    APP-->>R: result DTO
    R->>TG: localized response (edit where practical)
```

Rules:

- The handler never trusts callback text/amounts.
- The application service re-checks ownership, status, budget, balance, and access inside the transaction.
- Notifications are inserted in the same transaction and sent after commit by the worker.
- A failed Telegram send never rolls back a completed settlement.

### 5.2 Webhook/API request

- FastAPI validates payload signature/authentication first.
- Replay protection uses `update_id`/nonce plus domain idempotency.
- The API uses the same application services and UoW as the bot.
- API responses never expose internal ledger/account IDs or secrets.

### 5.3 Worker job

- Claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED` or an equivalent conditional update.
- One logical scheduler in v1; use a PostgreSQL advisory lock so only one worker schedules periodic jobs.
- Jobs are idempotent; retries re-check state.
- Poison jobs go to a dead-letter state with a safe error code.

---

## 6. Transaction and consistency model

### 6.0 Financial accounts

There is no generic negative treasury. Accounts are explicit:

| Group | Accounts | Rule |
|---|---|---|
| User | `user_available` | never negative |
| Escrow | `campaign_escrow`, `attempt_escrow`, `cheque_escrow`, `refund_escrow` | never negative |
| Platform revenue | `platform_fee_revenue` | never negative |
| Marketing | `marketing_budget` | never negative |
| Referral liability | `referral_payable` | never negative, non-spendable |
| Referral expense | `referral_expense` | never positive (P&L) |
| Equity clearing | `platform_adjustment` | audited per operation |
| External clearing | `payment_clearing` | may be negative, reconciled |

A referral is paid from `marketing_budget` when funded; otherwise it is accrued in `referral_payable` against `referral_expense` and is not spendable. Later funding settles the payable with a separate balanced transaction.

### 6.1 Unit of Work

One application service call owns one database transaction. The UoW:

1. Opens an `AsyncSession`.
2. Provides repositories bound to that session.
3. Collects outbox rows.
4. Commits once.
5. Rolls back on any exception.
6. Never commits inside a repository.

### 6.2 Locking order

To reduce deadlocks:

- Lock wallet accounts in ascending `wallet_accounts.id` order.
- Lock the primary aggregate row (campaign/task/attempt/cheque/order) before dependent rows.
- Use `SELECT ... FOR UPDATE` for state transitions that depend on a count or balance.
- Prefer conditional updates with `WHERE status = ...` where a row lock is unnecessary.

### 6.3 Idempotency

Every financial operation has a deterministic key built from stable domain identifiers. Timestamps, callback labels, message IDs, and Telegram `update_id` are never part of a financial key.

| Operation | Key |
|---|---|
| Campaign funding / increase | `campaign_fund:{campaign_id}:{funding_operation_id}` |
| Attempt reservation | `task_attempt_reserve:{attempt_id}` |
| Attempt settlement | `task_attempt_settlement:{attempt_id}` |
| Attempt release | `task_attempt_release:{attempt_id}` |
| Campaign refund | `campaign_refund:{campaign_id}:{refund_operation_id}` |
| Cheque creation | `cheque_create:{cheque_id}` |
| Cheque claim | `cheque_claim:{cheque_id}:{user_id}` |
| Cheque refund | `cheque_refund:{cheque_id}:{refund_operation_id}` |
| Stars top-up | `stars_payment:{telegram_payment_charge_id}` |
| Stars refund | `stars_refund:{star_order_id}:{refund_operation_id}` |
| Referral accrual | `referral_accrual:{settlement_id}` |
| Referral payout | `referral_reward:{settlement_id}` |
| Accrued referral settlement | `referral_settlement:{referral_reward_id}:{payout_operation_id}` |
| Admin adjustment | `admin_adjustment:{admin_operation_id}` |

`ledger_transactions.idempotency_key` is UNIQUE. A duplicate insert returns the existing result rather than posting again. Operation IDs are rows (`campaign_funding_operations`, `campaign_refund_operations`, `star_refund_operations`, `admin_operations`), generated before the confirmation UI and reused on retry.

Telegram `update_id` is used only by `processed_updates` for delivery dedupe (30-day retention). It is never a financial identity: Telegram may reset the sequence, so financial idempotency must survive that reset.

### 6.4 Ledger transaction enforcement

- A transaction has a `draft → posted` lifecycle; entries may only be added while `draft`.
- At commit, PostgreSQL must reject: zero entries, fewer than two non-zero entries, a non-zero sum, mixed currencies, zero amounts, and duplicate accounts.
- Two deferred constraint triggers are required: one on `ledger_entries` (shape and sum) and one on `ledger_transactions` (a posted transaction with no entries would never fire an entry trigger).
- `ledger_entries` and posted `ledger_transactions` reject UPDATE/DELETE via trigger.
- Materialized `wallet_accounts.balance` is updated under lock and checked against its signed-balance rule.
- A reconciliation job compares each account balance with `SUM(ledger_entries.amount)`, checks posted transaction shape, and reports drift.
- Corrections are compensating transactions, never edits.

### 6.4.1 Refund saga and external calls

External Telegram calls never run inside a database transaction. A Stars refund is:

`lock → verify → reserve Points in refund_escrow → commit → call refundStarPayment → confirm | release | reconciling`.

`refund_pending` and `reconciling` both hold the reserved Points, so a concurrent spend cannot create a negative balance. An unknown API outcome is reconciled with `getStarTransactions`; it is never retried blindly. Insufficient or partially spent balances go to `support_review` with an audited admin decision.

### 6.4.2 Attempt reservation contract

All seven task types share:

`open card (no money) → explicit Start → create attempt + reserve in one DB transaction → perform → verify → settle OR release`.

The campaign row is locked (or a conditional update is used) so concurrent attempts cannot oversell the last slot. The attempt snapshots `reserved_amount` and the fee policy. Verification code is type-specific but never posts ledger entries itself.

### 6.5 Redis usage

Redis is used for:

- aiogram FSM state/data (with `RedisStorage`);
- rate limits;
- short-lived caches (locale, capability, ephemeral UI state);
- worker coordination locks (advisory/lease).

Redis is **not** used for:

- balances or wallet truth;
- campaign/cheque/order status;
- settlement decisions;
- the only copy of an attempt timer;
- audit history.

If Redis is lost, the bot may lose FSM state and caches. Financial state and durable business state remain correct in PostgreSQL. The system must degrade with a clear user message, not corrupt data.

---

## 7. Notification outbox

### 7.1 Write path

In the same transaction as the domain/financial change:

```text
notification_outbox(
  event_type, recipient_user_id, telegram_chat_id,
  locale_snapshot, template_key, params_json,
  idempotency_key, status='pending', next_attempt_at=now()
)
```

Rules:

- Store a template key and parameters, not a fully rendered translated string. Render at send time with the locale snapshot.
- No secrets, full cheque codes, tokens, or raw payment payloads in outbox params.
- Unique `idempotency_key` prevents duplicate notifications for the same domain event.

### 7.2 Send path

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker
    participant PG as PostgreSQL
    participant TG as Telegram
    W->>PG: claim pending rows FOR UPDATE SKIP LOCKED
    W->>PG: set status='sending', attempts+=1
    W->>TG: send localized message
    alt success
        W->>PG: status='sent', sent_at=now()
    else rate limit / transient
        W->>PG: status='pending', next_attempt_at=backoff
    else permanent failure
        W->>PG: status='failed' or 'dead', safe error code
    end
```

- Respect `429 retry_after`.
- Exponential backoff with jitter for transient/5xx/network errors.
- Permanent errors (blocked bot, chat not found) are recorded safely; no infinite retry.
- Worker restart leaves `sending` rows recoverable by a lease timeout.

---

## 8. Telegram integration

### 8.1 Update delivery

- Local development: long polling, exactly one poller per token.
- Initial production: long polling on one bot instance is acceptable.
- Phase 12 uses a custom polling runner (`bot/polling.py`) with a PostgreSQL session-level advisory lock per bot token acquired before `getUpdates`. Critical updates are committed durably through the `(bot_id, update_id)` inbox before the offset advances; a failed transaction stops the batch and never advances the offset. A dedicated liveness monitor probes the lock-owning connection while long polling is blocked, cancels the blocked `getUpdates` on loss, and the runner revalidates ownership immediately after `getUpdates` returns and before each critical update; lock loss terminates the runner without processing the returned batch, advancing the offset, or silently reconnecting. Workers never acquire the polling lock.
- Global lock order: non-locking discovery → `User` → policy anchor → `ManagedChat` → `AutoSourceConnection` → `AutoCampaign` → source/work records → `Campaign` → `Task` → `TaskAttempt`/child evidence → `WalletAccount` ascending id → outbox/audit/ledger insertions. The inbox claim is a pre-lock idempotency gate and is not a domain lock. Manual campaigns skip the auto tiers. Settlement and release lock the performer `User` first, revalidate attempt ownership and task linkage after the lower tiers, and share that order through `lock_attempt_context` with reaction, manual-submission, and Web App paths; `view_post` uses non-locking discovery before settlement.
- Auto sources keep an owner-verified public username snapshot (`verified_username`, `username_verified_at`, `username_stale`) alongside the canonical `(telegram_chat_id)` and post identity `(source_chat_id, source_message_id)`. A missing or changed observed username marks the source stale, disables ingestion, deactivates affected `AutoCampaign` rows with an epoch bump, cancels pending work, pauses active campaigns/tasks without touching started attempts, and notifies the owner. Ingestion, task creation, Earn rendering, and Starts require the verified snapshot; old task URLs are never rewritten or reused after a rename.
- Webhook only after HTTPS/TLS is configured; if multiple webhook replicas exist, deduplicate `update_id` and keep handlers idempotent.
- Configure `allowed_updates` explicitly. At minimum: `message`, `callback_query`, `my_chat_member`, `chat_join_request`, `message_reaction`, `channel_post`, `pre_checkout_query`, `successful_payment` (and `edited_channel_post` for auto-task policy if enabled).
- Do not enable update types the bot does not need; they increase load and failure surface.

### 8.2 Adapter

`infrastructure/telegram` wraps aiogram:

- typed send/edit/answer methods;
- file download/upload where needed;
- `getChatMember`, `getUserChatBoosts`, `getChat`, `getChatAdministrators` capability calls;
- error classification (`429`, 5xx, 400/403 method-specific);
- no business decisions.

The domain receives normalized results such as `MembershipStatus`, `BoostStatus`, `ChatAccess`, not raw aiogram objects.

### 8.3 Error classification

| Class | Handling |
|---|---|
| `429` | Wait `retry_after`; reschedule; never busy-loop |
| transient network/5xx | Bounded exponential backoff with jitter |
| 400 bad request | Fix payload/code; log safe event code; do not retry blindly |
| 403 forbidden | Classify by method/context; permission loss may pause campaigns |
| blocked/deactivated | Mark notification permanently failed; keep financial state |
| invalid callback/payload | Reject, log, refresh screen |

---

## 9. Localization architecture

- `aiogram.utils.i18n.I18n` with gettext/Babel; `default_locale="ru"`, `domain="messages"`.
- A custom DB-backed `I18nMiddleware` resolves locale from a Redis cache, then PostgreSQL, then Telegram `language_code`, then fallback.
- `users.locale` is the source of truth; `users.locale_source` records `manual`, `telegram`, or `fallback`.
- A manual language change updates PostgreSQL + Redis and calls `FSMI18nMiddleware.set_locale` when appropriate.
- FSM data stores language-neutral values only.
- ReplyKeyboard labels are mapped through a central action registry to stable action IDs.
- All user-facing strings use semantic message IDs (see `docs/LOCALIZATION.md`).

---

## 10. Security architecture

- Server-side authorization for every role/ownership check.
- Admin panel: Telegram ID allowlist + `users.role`/admin table check, never callback data.
- Secrets from environment/secret manager; encrypted integration/cheque secrets; no secrets in logs.
- Rate limits in Redis for callbacks, checks, cheque claims, submissions, campaign creation, support.
- Web App: HMAC/Ed25519 validation, `auth_date` freshness, nonce single-use, replay table.
- Screenshots: `file_unique_id` dedupe signals, not conclusive proof; retention/purge policy.
- Admin financial changes: compensating ledger transaction + reason + audit.
- Backups: encrypted at rest where supported; restore tested before launch.

Detailed controls: `docs/SECURITY.md`.

---

## 11. Deployment topology

### 11.1 Local development

- Windows 11 workstation, Docker Desktop.
- PostgreSQL and Redis in Docker Compose.
- Python 3.14.10 via `uv`.
- Bot long polling.
- Separate test database/Redis; never production credentials.

### 11.2 Initial production

- One Linux VPS, Docker Compose.
- `bot`, `worker`, optional `api`, PostgreSQL, Redis.
- Reverse proxy/TLS only for webhook/API.
- Internal networks for DB/Redis.
- Non-root containers.
- Health checks, restart policy, log rotation.
- Migrations as a release step.
- Daily backups + tested restore.
- Staging bot/token separate from production.

### 11.3 Scaling path

1. Single bot receiver + worker.
2. Tune indexes, pool sizes, worker batches from metrics.
3. Webhook + more workers if update throughput requires.
4. Read-heavy statistics via cached aggregates/read models.
5. Extract a component only after profiling and a written ADR.

Do not run multiple polling receivers for one token. Do not introduce Kubernetes or microservices without measured need.

---

## 12. Observability

### 12.1 Structured logs

Stable English event codes, e.g.:

- `campaign.validation.failed`
- `attempt.settlement.committed`
- `wallet.idempotency.replayed`
- `telegram.permission.lost`
- `outbox.send.retry`
- `webapp.initdata.rejected`

Never log:

- bot token or payment secrets;
- full cheque code/deep link;
- raw `initData`;
- integration keys;
- full Telegram update payloads containing personal data.

### 12.2 Metrics

- update latency and error rate;
- Telegram API error categories and `retry_after`;
- DB pool saturation and slow queries;
- ledger reconciliation drift (must be zero);
- outbox backlog, retries, dead letters;
- pending review count/age;
- campaign escrow/reserved/spent;
- Stars order funnel and refunds;
- worker job lag;
- Redis availability/latency.

### 12.3 Alerts

- reconciliation drift > 0;
- outbox dead letters > threshold;
- bot permission loss on active campaigns;
- DB/Redis unavailable;
- repeated 429/5xx spike;
- backup failure;
- payment credit without order/charge match.

---

## 13. Failure modes

| Failure | Expected behavior |
|---|---|
| Telegram 429 | Respect `retry_after`; reschedule; no duplicate settlement |
| Telegram 5xx/network | Bounded retry with jitter; user sees retryable message |
| Bot loses admin rights | Pause affected campaigns/tasks; hide from Earn; notify owner; resume only after check + owner action |
| DB unavailable | Fail closed for financial operations; no in-memory credit; safe user error |
| Redis unavailable | Financial state intact; FSM/rate limits degrade; safe user error or conservative deny |
| Worker crash | Outbox/jobs remain; lease timeout recovers; idempotent retry |
| Duplicate update/callback | Unique keys/idempotency return existing result; no duplicate credit |
| Cheque concurrent claims | Row lock + unique claim + count constraint prevent over-claim |
| Last budget slot race | Row lock/conditional update prevents overspend |
| Payment duplicate | Charge ID unique + order status check |
| Web App replay | Nonce/replay table + `auth_date` freshness |
| Screenshot review timeout | Reminder, escalation; never silent auto-approve |
| Backup restore | Documented runbook; test restore into clean environment |

---

## 14. Configuration

Pydantic Settings v2, validated at startup:

- environment (`dev`, `test`, `staging`, `prod`);
- database URL and pool sizes;
- Redis URL;
- bot token, bot username, bot ID;
- admin Telegram IDs;
- locale defaults and supported locales;
- economy defaults (fee bps, referral bps, limits, waiver);
- cheque defaults;
- review deadlines;
- rate limits;
- retention/purge days;
- secret encryption key;
- feature flags (webhook, auto tasks, ОП, Web App);
- log level and format.

Rules:

- No secrets in `.env.example`.
- Invalid/missing required settings fail fast.
- Economy settings are versioned in `settings` and snapshotted on financial records.
- Changing a setting never rewrites past settlements.

---

## 15. Technology decisions and verification

Exact versions and test evidence: [`PHASE0_DEPENDENCY_VERIFICATION.md`](PHASE0_DEPENDENCY_VERIFICATION.md).

| Concern | Choice |
|---|---|
| Runtime | Python 3.14.10 |
| Telegram | aiogram 3.32.0 (Bot API 10.4) |
| Database | PostgreSQL 18.7 |
| ORM | SQLAlchemy 2.1.9 async |
| Driver | asyncpg 0.32.0 |
| Migrations | Alembic 1.20.1 |
| Cache/FSM | Redis 8.10.3 server; redis-py 7.4.1 client |
| Settings | pydantic-settings 2.16.3 / pydantic 2.14.3 |
| API | FastAPI 0.165.0 / uvicorn 0.54.0 (later phase) |
| Localization | aiogram I18n + Babel 2.18.0 |
| Secret encryption | cryptography 50.0.2 (cheque codes use HKDF-SHA256 + AES-256-GCM; invite-link encryption is not implemented) |
| Tests | pytest 9.2.0 / pytest-asyncio 1.5.0 / httpx 0.28.1 |
| Quality | Ruff 0.17.5; mypy 2.4.1 optional |
| Dependency lock | uv 0.13.9 + `uv.lock` |
| Containers | Docker Compose; pinned image digests |

Open technical risks and fallbacks are recorded in `docs/DECISIONS.md`.

---

## 16. Architecture acceptance checklist

- [x] Modular monolith with explicit boundaries.
- [x] Domain independent of Telegram/FastAPI/SQLAlchemy.
- [x] One wallet/ledger service; no direct balance edits.
- [x] PostgreSQL source of truth; Redis ephemeral only.
- [x] Durable outbox and idempotency model.
- [x] Separate verifier per task type.
- [x] RU/EN localization architecture.
- [x] Deployment and failure-mode model.
- [x] Version matrix verified by install/import/live tests.
- [x] Phase 1–6 business scope (infrastructure, ledger, registration/menu/profile, channel/group/view-post/reaction/bot-action/Web App/Premium Boost tasks); later phases deliberately not started.
- [x] Phase 7 advertiser campaign management and Phase 8 cheques added without changing the ledger or schema boundaries.

---

## 17. Phase 8 architecture — cheques

- `application/cheques.py` owns validation, funding, lookup, atomic claim, cancel, expiry, refund, and creator reads. Handlers are thin and only parse callbacks/text, render screens, and map stable error codes.
- `core/cheque_tokens.py` owns code generation, normalization, keyed digest lookup, AES-GCM re-display encryption, and claim-token HMACs. Keys are derived per version from `CHEQUE_SECRET` (version 0) or `CHEQUE_KEYS` (versions 1–65535) with HKDF and separate domain labels. Each cheque row stores `code_key_version`; `CHEQUE_ACTIVE_KEY_VERSION` selects the version for new cheques.
- A version-0 cheque deep link is `https://t.me/{bot_username}?start=cheque_{code}`. Non-zero versions add a non-secret hint, `cheque_{version}_{code}`. The claim button contains a short HMAC claim token bound to the cheque, user, and issue time, never the bearer code. The creation wizard stores the generated code sealed with AES-GCM (including its key version) in FSM state, not in plaintext.
- Claim, cancel, and expiry all lock the `cheques` row first, then wallet accounts in ascending account-id order using the shared ledger service. Expiry uses `DatabaseClock`; the worker sweeps due cheques in short transactions.
- The outbox records claim/cancel/expiry notifications in the same transaction. No code or deep link is stored in outbox parameters.
- No new table, queue, or cache dependency was introduced. Redis remains ephemeral and is not authoritative for cheque state.

---

## 18. Phase 11 architecture — mandatory subscription checks

### 18.1 Modules

| Module | Responsibility |
|---|---|
| `application/mandatory_subscriptions.py` | Owner-scoped config/chat/item service, check-plan snapshot, aggregate derivation, check-run recording, trusted global-policy resolution, orchestration (`register_managed_chat`, `refresh_managed_chat_access`, `run_mandatory_check`, `global_gate_report`), and outbox notification. |
| `core/invite_links.py` | Normalization, AES-256-GCM envelope, keyed HMAC fingerprint, HKDF key derivation from the retained cheque keyring. |
| `bot/handlers/mandatory.py` | Thin callback/FSM handlers, rate-limit scopes, participant verification, global `/start` gate. |
| `bot/screens.py` | Localized owner/participant renderers and inline keyboards, including masked invite links and URL join buttons. |
| `bot/callbacks.py` | `MandatoryCallback` (`mnd`) with action, opaque ref, Telegram owner, issue time, and validation. |
| `application/chat_access.py` | Existing Phase 4 `my_chat_member` handling extended with idempotent mandatory-access notifications. |

### 18.2 Transaction and external-call boundary

Owner mutations run in a `UnitOfWork` with row locks. Participant checks use three phases: read a check plan in a short session, release it, call the gateway with **no open transaction**, then record the run and observed access problems in a new `UnitOfWork`. Telegram is never called while a database transaction is open.

### 18.3 Trust boundaries

- Callback data is untrusted. The resolved user and SQL `owner_id` predicates are authoritative.
- Global policy is deployment configuration (`MANDATORY_GLOBAL_CONFIG_ID`) plus a trusted `admin` owner and at least one required item. There is no database flag that lets an owner self-promote a config to global.
- Private invite links are ciphertext at rest and masked at the edges. The plaintext exists only in memory and in a Telegram URL button.
- Check runs record safe, minimal per-item outcomes; no invite links, raw payloads, or member personal data.

### 18.4 Failure behavior

| Failure | Behavior |
|---|---|
| Telegram 429 | Item is `rate_limited` with `retry_after`; aggregate does not become a pass; UI shows a retry hint. |
| Telegram network/server | `temporary_failure`; no negative membership, no grant, no retry loop. |
| Chat not found / bot removed / insufficient rights | Access problem is recorded on the managed chat; item is an error/blocked status; participant is not granted. |
| Paused config/resource | Verification refuses with a localized error; resume requires a fresh successful access check. |
| Missing invite-link key | Private-link mutations fail closed with `invite_secret_missing`; existing undecryptable envelopes hide the join button. |
| Global policy lookup failure | `/start` shows a localized unavailable message and does not show the menu or grant access. |
| Duplicate/concurrent action | Row locks, unique keys, and idempotent upserts produce one item/run/notification; repeated clicks are safe. |

### 18.5 Deliberate non-coupling

ОП does not call the Earn, ledger, settlement, referral, or payment services. Its tables are not joined to `task_completions`. Access checks are UX/security gates, not financial events.
