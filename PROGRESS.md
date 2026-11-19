# PR Point — Progress

**Project:** PR Point Telegram bot (earn tasks, advertising campaigns, internal Points economy, cheques, Stars top-ups)
**Canonical requirements:** [`PR_Point_Technical_Specification_v1.1_EN.md`](PR_Point_Technical_Specification_v1.1_EN.md)
**Current phase:** Phase 0 complete — awaiting owner review
**Last updated:** 19 November 2026

> Phase 0 delivers documentation and verified dependency decisions only. No application code, handlers, models, migrations, Dockerfiles, or configuration have been created. Phase 1 must not start until the owner approves Phase 0.

---

## 1. Phase status at a glance

| Phase | Scope | Status |
|---|---|---|
| **Phase 0** | Repository inspection, full spec read, Telegram/stack verification, architecture/economy/data-model/localization/security/test documents | **Complete — review pending** |
| Phase 1 | Repository and infrastructure skeleton (package, uv lock, config, logging, Compose, health checks, aiogram entrypoint) | Not started |
| Phase 2 | Database, migrations, wallet ledger, idempotency, reconciliation/concurrency tests | Not started |
| Phase 3 | Users, `/start`, language, navigation, referral binding, ReplyKeyboard action registry, basic account | Not started |
| Phase 4 | Channel/group task verifiers, permission validation, `my_chat_member` pause | Not started |
| Phase 5 | View-post flow: timed attempts, persistent timestamps, TTL/expiry, hide/report/next | Not started |
| Phase 6 | Reaction, bot action, Web App, Boost verifiers and capability checks | Not started |
| Phase 7 | Advertiser campaigns: wizard, preview, escrow, My Campaigns, pause/resume, refunds, stats | Not started |
| Phase 8 | Cheques: personal/multi, expiry, atomic claims, idempotency, rate limits, exact split | Not started |
| Phase 9 | Account, referrals, levels: history, rewards/carry, configurable levels/progress | Not started |
| Phase 10 | Telegram Stars: packages, invoices, pre-checkout, payment, refunds, `/paysupport`, waiver | Not started |
| Phase 11 | Mandatory Subscription Check: managed chats, multi-chat checks, owner settings, access loss | Not started |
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

## 4. Verified technical baseline

Runtime verification was performed in Docker, not on the host interpreter.

| Component | Version |
|---|---|
| Python | 3.14.10 |
| aiogram | 3.32.0 (Bot API 10.4) |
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

- aiogram 3.32.0 requires `pydantic<2.15`; 2.14.3 is the newest compatible.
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

## 6. Financial invariants to be tested in later phases

```text
For every posted transaction:  >= 2 non-zero entries; SUM(entries.amount) = 0
For every wallet account:      balance = SUM(entries.amount)
User/escrow/revenue/marketing/referral-payable accounts: balance >= 0
Referral expense account:      balance <= 0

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
| SQLAlchemy 2.1.x is newer than 2.0 | Medium | Pinned; must be exercised by migration/transaction tests in Phase 1–2 |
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
- [ ] Owner review and explicit approval to start Phase 1.

---

## 13. Recommended next step

**Owner reviews Phase 0 and approves (or amends) the documents.**

After approval, **Phase 1 (repository and infrastructure skeleton)** should:

1. Install/verify Git and uv 0.13.9; initialize the repository.
2. Create `pyproject.toml` with the pinned versions and generate `uv.lock`.
3. Add `.gitignore`, `.env.example` (placeholders only), Ruff/pytest configuration, and a CI smoke job.
4. Add `compose.yaml` with digest-pinned PostgreSQL 18.7 and Redis 8.10.3 plus health checks.
5. Create the package skeleton (`bot`, `worker`, `api` placeholder, `domain`, `application`, `infrastructure`) with import-boundary rules and an aiogram entrypoint that starts and stops cleanly.
6. Prove the skeleton with lint/format/type-check and a minimal test run.

**Phase 2 (database, migrations, wallet ledger)** then adds the first Alembic migration, constraints/triggers, the wallet/ledger service with idempotency, and reconciliation/concurrency tests. **Phase 3** adds user resolution, RU/EN catalogs, and the ReplyKeyboard action registry.

Do not begin Phase 1 until the owner explicitly approves Phase 0.
