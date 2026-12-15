# PR Point — Test Plan (Phase 0)

**Status:** Draft for owner review — Phase 0 artifact  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state:** No tests have been written.

---

## 1. Testing principles

1. Tests are part of implementation, not cleanup.
2. Financial correctness is proven against real PostgreSQL transactions and locks, not mocks alone.
3. Every task type has its own verifier tests and failure cases.
4. Every financial operation is tested twice (duplicate/idempotency) and under concurrency where relevant.
5. Tests never point at production data, production Redis, or the production bot token.
6. A phase is not done because files exist; it is done when its acceptance criteria pass.
7. Tests use an injectable clock, not sleeps, for timers/expiry/waiver windows.
8. Test data is synthetic and disposable.

---

## 2. Test layers

| Layer | Scope | Infrastructure |
|---|---|---|
| Unit | Domain rules, formulas, state transitions, verifier contracts, locale resolution, message keys | No network; fake clock/adapters |
| Integration | SQLAlchemy/UoW, PostgreSQL constraints/locks, Alembic, Redis rate limits/FSM, outbox | Real PostgreSQL + Redis (disposable) |
| Concurrency | Simultaneous settlement, cheque claims, duplicate updates, double approval | Real PostgreSQL with multiple sessions/tasks |
| Contract | Telegram adapter behavior, payment update parsing, integration signatures | Fake/mock HTTP + captured payloads |
| Localization | Catalog completeness, placeholders, plurals, action registry, mid-FSM switch | Catalog files + fake user context |
| End-to-end | Realistic bot flows | Staging bot + controlled test chats |
| Operational | Restart, DB/Redis outage, outbox retry, backup restore | Docker Compose test environment |
| Security | Authorization, replay, rate limits, secret redaction | Integration + static checks |

---

## 3. Test environment

### 3.1 Isolation

- Separate PostgreSQL database per test run (e.g. `prpoint_test_<run_id>`).
- Separate Redis database index or instance; flush only that namespace.
- Separate bot token for staging/e2e; never production.
- No production credentials in CI.
- Test containers use the pinned image versions from `docs/PHASE0_DEPENDENCY_VERIFICATION.md`.

### 3.2 Suggested `compose.test.yaml`

- PostgreSQL 18.7 with a tmpfs/volume for test data.
- Redis 8.10.3 with no persistence.
- Health checks; tests wait for readiness.
- No public ports beyond localhost.

### 3.3 Fixtures

- `db_engine`, `db_session`, `uow`, `redis_client`, `fake_clock`, `fake_telegram`, `fake_payment_adapter`.
- Factories for users, campaigns, tasks, attempts, cheques, orders, outbox rows.
- A `ledger_assert_balanced()` helper and `assert_campaign_invariant()` / `assert_cheque_invariant()`.
- Deterministic random seeds for generated scenarios.
- Per-test transaction rollback for unit/integration tests that do not need committed concurrency data; concurrency tests commit and clean up explicitly.

### 3.4 Clock

Use an injectable `Clock` port:

- `now()`, `monotonic()` where needed.
- Tests advance time explicitly for:
  - view-post delay;
  - attempt expiry;
  - retention end;
  - review deadline;
  - cheque expiry;
  - waiver window;
  - order expiry.

Do not use real `sleep` in tests unless testing an operational timeout, and keep it bounded.

---

## 4. Required acceptance scenarios (45)

The canonical spec defines 45 minimum acceptance scenarios. They are reproduced here with test IDs and layers.

### 4.1 Onboarding and localization

| ID | Scenario | Layer |
|---|---|---|
| AC-01 | New RU Telegram user gets Russian by locale detection | Unit + integration |
| AC-02 | New EN Telegram user gets English | Unit + integration |
| AC-03 | Unsupported/absent Telegram language falls back to RU | Unit |
| AC-04 | Manual language selection persists on next `/start` | Integration |
| AC-05 | Switching locale during an FSM flow does not corrupt form data | Integration |
| AC-06 | All buttons/messages in both locales are translated; no missing keys | Localization CI + unit |
| AC-07 | ReplyKeyboard labels route to correct action IDs in both languages | Unit + integration |

### 4.2 Tasks

| ID | Scenario | Layer |
|---|---|---|
| AC-08 | Channel campaign creation fails without bot admin rights and takes no Points | Integration |
| AC-09 | Channel subscription verifies a user via `getChatMember` | Unit + contract + integration |
| AC-10 | Group join uses distinct UI and verifier | Unit + integration |
| AC-11 | Pending join request is not rewarded as admitted membership | Unit + integration |
| AC-12 | Bot permission loss pauses affected campaigns | Integration |
| AC-13 | View task cannot complete before delay and cannot claim actual view proof | Unit + integration |
| AC-14 | Reactions auto-verify only on matching personal update; otherwise manual | Unit + contract |
| AC-15 | Bot action cannot auto-verify without authenticated integration | Unit + security |
| AC-16 | Web App rejects invalid, stale, replayed `initData`/nonce | Unit + security |
| AC-17 | Premium-only filter and actual boost proof are separate checks | Unit + contract |
| AC-18 | Retention task holds and releases or settles the correct reserve | Integration + concurrency |

### 4.3 Advertise and economy

| ID | Scenario | Layer |
|---|---|---|
| AC-19 | Campaign creation atomically funds escrow | Integration |
| AC-20 | Two simultaneous users cannot exceed remaining campaign budget | Concurrency |
| AC-21 | Duplicate completion callback does not duplicate Points | Concurrency |
| AC-22 | Pending screenshot keeps a reserve until review | Integration |
| AC-23 | Approve settles exactly once; reject releases exactly once | Integration + concurrency |
| AC-24 | Cancel returns only unused/resolved campaign reserve | Integration |
| AC-25 | Fee waiver applies only during eligible window and is recorded on settlement | Unit + integration |
| AC-26 | Ledger entries sum to zero for every transaction | Integration + property |
| AC-27 | Reconciliation detects no unexplained balance difference | Integration + ops |

### 4.4 Cheques

| ID | Scenario | Layer |
|---|---|---|
| AC-28 | Personal cheque activation | Integration |
| AC-29 | Multi-cheque activation with exact division | Integration |
| AC-30 | Non-divisible amount/count rejected clearly | Unit + integration |
| AC-31 | Self-claim and repeat claim rejected | Integration + security |
| AC-32 | Concurrent claims cannot exceed activation count | Concurrency |
| AC-33 | Expired/cancelled cheque cannot be claimed | Integration |
| AC-34 | Duplicate deep-link/update cannot duplicate credit | Concurrency |
| AC-35 | Claim attempt rate limit works | Integration + Redis |

### 4.5 Stars, referrals, admin, ops

| ID | Scenario | Layer |
|---|---|---|
| AC-36 | `pre_checkout_query` never credits Points | Integration |
| AC-37 | Valid `successful_payment` credits one order once | Integration |
| AC-38 | Duplicate payment update does not credit again | Concurrency |
| AC-39 | Refund reserves Points, then compensates after Telegram confirmation | Integration |
| AC-39a | Refund saga: definitive rejection releases the reservation once | Integration |
| AC-39b | Refund saga: unknown outcome enters `reconciling`, no blind retry | Integration + worker |
| AC-39c | Refund with spent Points goes to `support_review`, no negative balance | Integration |
| AC-40 | Referral reward applies only after eligible settled task | Integration + unit |
| AC-40a | Funded referral debits `marketing_budget` and credits the referrer | Integration |
| AC-40b | Unfunded referral accrues `referral_payable` and stays non-spendable | Integration |
| AC-40c | Later marketing funding settles the accrued payable once | Integration |
| AC-41 | Admin adjustment requires reason and audit record | Integration + security |
| AC-42 | Non-admin cannot invoke admin callbacks | Security |
| AC-43 | Worker restart resumes outbox jobs safely | Operational |
| AC-44 | Restore backup into a clean test environment | Operational |
| AC-45 | No secrets in logs or repository | Static + security |

---

## 5. Task-type test matrix

Each verifier must cover success, failure, permission error, duplicate, expiry, and wrong-target cases.

### 5.1 `subscribe_channel`

- Bot admin -> pass; bot not admin -> publication blocked, no deduction.
- `getChatMember` statuses: creator/admin/member pass; restricted with `is_member=true` pass; restricted false / left / kicked fail.
- Target chat invalid/username changed.
- Duplicate "Check Subscription" returns same result, no double credit.
- Bot loses admin -> campaign paused `bot_lost_admin`; task hidden; resume only after check.
- Performer is owner -> blocked.
- Campaign budget exhausted between card render and check -> safe failure/release.

### 5.2 `subscribe_group`

- Distinct UI/copy/verifier from channel.
- Join request pending -> fail/pending, no credit.
- Admitted member -> pass.
- Bot insufficient rights -> publication blocked.
- Group-specific access-loss pause.
- Member leaves/gets kicked before check -> fail.

### 5.3 `view_post`

- Attempt created with `started_at`, `confirm_after=+10s`, `expires_at`, nonce, reservation.
- Confirm before delay -> fail with remaining time; no credit.
- Confirm at/after delay -> settle once.
- Confirm after expiry -> fail/release.
- Duplicate confirm -> idempotent.
- No `asyncio.sleep` in handler (code review/static check).
- UI says timed confirmation, not verified reading.
- Card view never reserves; a repeated/concurrent Start reserves once.
- Malformed, invite, `/c/`, credential-bearing, non-Telegram, and non-timed-confirmation targets are excluded and rejected.
- Stale, foreign, or tampered confirmation callbacks are rejected.
- Hide while an active attempt exists is refused.
- View-post retention is displayed but not held or enforced in Phase 5.

### 5.4 `reaction`

- Personal `message_reaction` matching allowed reaction -> settle.
- Wrong reaction -> fail.
- Removed reaction before settlement -> no settle.
- Anonymous `message_reaction_count` -> never identifies performer.
- Bot lacks admin/`allowed_updates` -> manual mode declared before funding.
- Duplicate update -> idempotent.
- Screenshot fallback -> pending review; approve/reject.

### 5.5 `bot_action`

- Manual screenshot -> pending review; approve/reject.
- No integration -> cannot auto-verify.
- Integration: valid signature/timestamp/nonce -> settle; invalid/replayed -> reject.
- Integration key revoked -> reject.
- Duplicate callback -> idempotent.

### 5.6 `web_app`

- Valid `initData` HMAC -> settle.
- Invalid hash -> reject.
- Stale `auth_date` -> reject.
- Replayed nonce -> reject.
- Wrong user/task/nonce -> reject.
- Client-submitted `is_completed=true` without signature -> reject.
- Third-party Ed25519 path (if used) -> valid/invalid.
- Manual fallback declared before funding.

### 5.7 `premium_boost`

- `is_premium=true` but no boost -> fail.
- `getUserChatBoosts` returns boost -> settle.
- API unavailable -> manual mode declared; screenshot review.
- Bot lacks admin -> automatic blocked before funding; manual mode remains available without admin rights.
- Explicit manual choice is honored; manual submission -> pending review; approve settles once, reject releases once.
- Duplicate check -> idempotent.

### 5.8 Retention

- Reservation held until `retention_until`.
- Membership still valid -> settle.
- Membership lost -> release.
- Technical check unavailable -> manual/escalated; no false automatic claim.
- Campaign closed while retention pending -> release destination policy.

---

## 6. Financial and concurrency tests

### 6.1 Ledger property tests

For every operation:

- entries sum to zero;
- account balances reconcile with entries;
- duplicate call returns the same transaction/result;
- no negative user/escrow balance;
- immutable entries cannot be updated/deleted.

Randomized sequences (fixed seeds) of fund/reserve/settle/release/refund/cheque/top-up/referral; assert global conservation and per-aggregate invariants after each step.

### 6.2 Last-budget-slot race

- Campaign with exactly one completion remaining.
- N concurrent settlement/reservation attempts.
- Exactly one succeeds; others fail safely; escrow never negative; no duplicate completion.

### 6.2a Attempt reservation contract

- Opening a task card inserts no attempt and moves no Points.
- Explicit Start creates the attempt and reserves in one transaction; a failure leaves no attempt and no reservation.
- N concurrent Starts for the last slot: exactly one reserves; the rest get a safe "no capacity" result.
- Snapshot: campaign price change after Start does not alter the attempt's `reserved_amount` or fee rate.
- Failed/expired/rejected attempt releases exactly once; a repeat release is a no-op.
- Settled attempt creates exactly one completion; a failed attempt creates none.
- Manual submission and retention both keep the reserve until resolved.

### 6.3 Cheque race

- Cheque with activation limit `K`.
- N concurrent claims by distinct users.
- Exactly `K` succeed; count/escrow/claims agree.
- Same user concurrent duplicate claims -> one credit.
- Creator self-claim -> zero credits.

### 6.4 Double approval

- Two moderators approve/reject the same submission concurrently.
- One transition wins; no double settlement/release; audit shows one decision.

### 6.5 Duplicate Telegram update

- Same `update_id`/callback delivered twice.
- One domain effect; second returns existing result.

### 6.6 Payment duplicate

- Same `successful_payment` delivered twice.
- One credit; charge ID unique.

### 6.7 Fee waiver boundaries

- Settlement exactly at `starts_at` -> waived.
- Settlement exactly at `ends_at` -> not waived (half-open interval).
- Before/after -> not waived.
- Refund revokes only unused future time.
- Fee waiver with zero platform fee accrues or pays the referral from marketing funds; no negative treasury.

### 6.7a Ledger shape rejection

| Case | Expected |
|---|---|
| No entries | commit fails |
| One entry | commit fails |
| Two entries, all zero | commit fails |
| One non-zero + one zero | commit fails |
| Unbalanced sum | commit fails |
| Mixed currencies | commit fails |
| Update/delete posted row | statement fails |
| Balanced ≥2 non-zero | commits |

### 6.7b Campaign draining

- Reaching capacity while an attempt is `submitted` -> `draining`, not `completed`.
- Attempt settles -> reservation zero; campaign may become `completed`.
- Attempt expires with remaining capacity after automatic drain -> `active`.
- Owner pause + expiry -> never auto-reactivates.
- Cancellation with a pending submission -> campaign stays `draining`/cancelling until resolved; unreserved escrow refunded once.
- `completed` attempted with a non-zero attempt escrow -> rejected.

### 6.8 Referral carry

- Repeated small rewards; exact total over time.
- Different rates create separate carry buckets.
- No reward for top-up/cheque/refund/admin adjustment.
- Reversal policy documented.

---

## 7. Localization tests

- Every `.pot` key exists in `ru` and `en`.
- No empty `msgstr`.
- Placeholder parity.
- Plural form counts (ru 3, en 2).
- Plural values: 1, 2, 5, 11, 21, 22, 25, 101, 111.
- ReplyKeyboard labels unique per locale; each maps to an action ID.
- No `F.text` comparison to a translated literal.
- No hardcoded user-facing strings in presentation modules (allowlist).
- Callback data contains no translated text.
- Locale resolution: saved -> Telegram -> fallback; manual override; unsupported language.
- Mid-FSM switch preserves data and step.
- Notifications use locale snapshot.
- Missing translation behavior: test fails in CI; production fallback logs safely and never shows a raw key for financial/safety messages.

---

## 8. Security tests

- Non-admin cannot invoke admin callbacks/commands.
- Owner cannot complete own task.
- Owner cannot approve own submission as performer.
- Self-cheque claim rejected.
- Self-referral rejected; rebinding rejected; one reward per completion.
- Stale callback does not execute an old financial action.
- Forged callback amount/user is ignored; server recomputes.
- Web App invalid/stale/replayed `initData` rejected.
- Integration invalid/replayed signature rejected.
- Rate limits enforced; Redis outage fails closed for sensitive actions.
- Logs/redaction: no bot token, cheque code, `initData`, integration key, invite link.
- Repository secret scan: no secrets in Git.
- SQL injection probes on search/lookup fields.
- Admin adjustment requires reason/audit; large adjustment requires second approval.
- Backup access restricted; restore does not leak production data.

---

## 9. Operational tests

- Bot restart: no duplicate processing; FSM may be lost but financial state intact.
- Worker crash after claiming outbox row: lease expires, row retried, no duplicate notification if idempotent.
- Outbox max attempts -> dead letter; manual retry.
- PostgreSQL outage: financial operations fail closed; safe user error; recovery.
- Redis outage: FSM/rate limits degrade; financial state intact; sensitive actions fail closed.
- Migration on clean DB: `alembic upgrade head` succeeds.
- Migration on previous release: upgrade path tested.
- Backup -> restore into clean environment -> reconciliation passes.
- Health checks and restart policy.
- Log rotation/disk pressure.

---

## 10. End-to-end scenarios (staging)

Use a staging bot and controlled test channels/groups:

1. New user `/start` in RU and EN.
2. Create a channel task; verify as a second test user.
3. Create a group task with join request; verify no credit until admitted.
4. View task timer; before/after delay.
5. Reaction task with personal update and manual fallback.
6. Manual screenshot review approve/reject.
7. Create/fund campaign; pause/resume; cancel/refund.
8. Cheque create/claim/duplicate/expiry.
9. Stars test-environment purchase; duplicate update; refund.
10. Referral bind and reward after settlement.
11. Bot removed from channel; pause; re-add; resume.
12. Auto task from a new channel post; duplicate delivery; budget exhaustion.
13. Language switch mid-campaign wizard.
14. Admin panel authorization and audit.

E2E must not use production chats or real money.

---

## 11. CI commands

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run alembic upgrade head
```

Additional checks (added in the phase that introduces them):

```bash
uv run python scripts/check_locales.py
uv run python scripts/check_no_hardcoded_ui.py
```

Recommended CI stages:

1. Static: Ruff format/lint, type check (mypy optional), secret scan.
2. Unit: fast, no DB.
3. Integration: PostgreSQL + Redis services.
4. Concurrency: real PostgreSQL, serialized CI job.
5. Localization: catalogs + action registry.
6. Migration: clean DB upgrade; previous-release upgrade.
7. Build: Docker image.
8. E2E (nightly/manual): staging bot.

Do not mark a phase done if integration/concurrency tests were skipped.

---

## 12. Test data and privacy

- Synthetic users/chats only.
- No real phone numbers, private chat contents, or production screenshots.
- Test cheque codes and integration keys are fake and rotated.
- Test payment charges use Telegram's test environment.
- Test DB/Redis are disposable and never production.
- Artifacts (logs, screenshots) are cleaned up.

---

## 13. Definition of done (per phase)

A phase is complete only when:

- code runs;
- migration applies to a clean DB;
- unit/integration/concurrency tests for the phase pass;
- lint/format pass;
- localization checks pass (when UI exists);
- acceptance scenarios for the phase are demonstrated;
- documentation and `PROGRESS.md` are updated;
- known limitations/risks are recorded;
- no unresolved critical financial/security issue remains.

File generation alone is not completion.

---

## 14. Test plan acceptance checklist

- [x] All 45 canonical acceptance scenarios mapped to test layers.
- [x] Task-type verifier test matrix.
- [x] Financial/concurrency tests.
- [x] Localization tests.
- [x] Security tests.
- [x] Operational tests.
- [x] CI commands and staging e2e plan.
- [x] Separate test DB/Redis and privacy rules.
- [x] Definition of done.
- [x] Phase 1–6 tests implemented; later-phase tests not started. Live Telegram and Mini App checks remain a manual staging task.

---

## 15. Phase 4 executed test record and staging checklist

### 15.1 Executed on 19 November 2026

Environment: Windows/PowerShell; Python 3.14.10 via uv; PostgreSQL 18.7 on `127.0.0.1:15432`; Redis 8.10.3 on `127.0.0.1:16379`.

| Layer | Tests | Result |
|---|---|---|
| Unit — verification states and error classification | `tests/test_verification.py` | passed |
| Unit — callbacks, stale/foreign ownership, RU/EN screens | `tests/test_earn_ui.py` | passed |
| Unit — rate limiter (fake Redis) and configuration | `tests/test_rate_limit.py` | passed |
| Unit — localized outbox sender | `tests/test_notifications.py` | passed |
| Mocked-Telegram handler flow (Start/already subscribed/temporary/Check/report) | `tests/test_earn_flow.py` | passed |
| Real PostgreSQL — listing/eligibility/hide/country/pagination | `tests/test_earn_postgres.py` | passed |
| Real PostgreSQL — attempt/reservation, repeated and concurrent Start | `tests/test_earn_postgres.py` | passed, 5 repeated runs per concurrency case |
| Real PostgreSQL — settlement, duplicate confirmation, fee waiver, referral funded/accrued | `tests/test_earn_postgres.py` | passed |
| Real PostgreSQL — release, expiry, unavailable campaign, temporary verification recovery | `tests/test_earn_postgres.py` | passed |
| Real PostgreSQL — permission loss/restoration, outbox retry/dead-letter | `tests/test_earn_postgres.py` | passed |
| Real PostgreSQL — language switch during an attempt | `tests/test_earn_postgres.py` | passed |
| Real Redis — fixed window enforcement | `tests/test_rate_limit.py` | passed |
| Full suite | `pytest -q` | **210 passed** |
| Ruff | `ruff check src tests`, `ruff format --check src tests` | passed |
| Alembic | `alembic check` | no new upgrade operations |
| Live Telegram | real bot token + controlled channel/group | **not executed — no credentials/test chat available** |

Mocked Telegram responses are **not** counted as live verification.

### 15.2 Manual staging checklist (not executed)

1. Create a controlled test bot and a private test channel plus a test supergroup; add the bot as administrator with member-list access.
2. Create one funded active channel campaign and one funded active group campaign through a controlled fixture/seed path; never seed production data.
3. Start the worker with a real `BOT_TOKEN`; confirm `allowed_updates` includes `my_chat_member`.
4. As a fresh Telegram user, open Earn, verify separate channel/group counts, empty states, pagination, Back, and Main Menu in RU and EN.
5. Open a card and confirm no attempt or reservation appears in the database. Press Start and confirm one attempt plus one `attempts_reserve` transaction.
6. Press Start again and confirm no second reservation. Confirm Check before joining returns "not subscribed" for the channel and a pending/unverified message for the group.
7. Join the channel/group, press Check, and confirm Telegram reports `member`/`administrator`/`creator`; verify one completion and the exact integer split.
8. Leave and retry Start; confirm an existing-subscription rejection when still a member, and no reward after leaving.
9. Remove the bot's admin rights and confirm the campaign/task become paused with `bot_lost_admin`, the owner receives an outbox notification, and the reservation remains.
10. Restore admin rights and confirm the campaign does not auto-resume.
11. Simulate 429/network/5xx with a controlled proxy or test harness; confirm a retry message, an open attempt, and no release/pause.
12. Let an attempt expire; confirm the worker releases it once to campaign escrow.
13. Hide a task and confirm it disappears without money/status changes; submit a report and confirm one linked row and a confirmation message.
14. Switch RU/EN during an active attempt and confirm the attempt still settles with unchanged amounts.
15. Exercise report/hide/Start/callback spam and confirm configured Redis rate limits respond with a retry message.

---

## 16. Phase 5 executed test record and staging checklist

### 16.1 Executed Phase 5 record (initial 23 November 2026; correction pass and freshness follow-up 24–25 November 2026)

Environment: Windows/PowerShell; Python 3.14.10; PostgreSQL 18.7 on `127.0.0.1:15432`; Redis 8.10.3 on `127.0.0.1:16379`. The initial run used a Python 3.15 host workaround; the correction pass and the freshness follow-up re-ran on the required Python 3.14.10. Local application-control policy blocks the unsigned SQLAlchemy C-extension DLLs, so the suite ran with SQLAlchemy's supported pure-Python fallback; native `asyncpg`, `pydantic-core`, and `greenlet` extensions loaded normally. This is a host test-environment workaround, not a deployment change.

| Layer | Tests | Result |
|---|---|---|
| Unit — public post URL/token/timer state/callback freshness | `tests/test_view_post.py` | passed |
| Unit — HMAC binding, callback freshness, stale/large payload bounds, missing secret | `tests/test_view_post.py`, `tests/test_config.py` | passed |
| Unit — RU/EN Earn home/card and locale parity | `tests/test_earn_ui.py`, locale catalog checks | passed |
| Mocked-Telegram handler flow (Start, early confirm, settle, duplicate, hide guard, rate limit) | `tests/test_view_post.py` | passed |
| Real PostgreSQL — listing/counts, start + reservation, repeated Start | `tests/test_view_post.py` | passed |
| Real PostgreSQL — early confirmation preserves attempt, settlement exactly once | `tests/test_view_post.py` | passed |
| Real PostgreSQL — defensive `confirm_after` guard in shared settlement | `tests/test_view_post.py` | passed |
| Real PostgreSQL — NULL gate fails closed with no completion, reward, fee, referral, or ledger row | `tests/test_view_post.py` | passed |
| Real PostgreSQL — modified, malformed, wrong-attempt, wrong-user, wrong-issued, and missing-secret tokens rejected | `tests/test_view_post.py` | passed |
| Unit — application freshness boundaries (900 s age, 60 s future skew) | `tests/test_view_post.py` | passed |
| Real PostgreSQL — application-layer freshness: stale and future callbacks rejected with no completion or ledger transaction; exact boundaries accepted | `tests/test_view_post.py` | passed |
| Real PostgreSQL — delay bounds, TTL fit, immutable persisted delay, default 10 | `tests/test_view_post.py`, `tests/test_config.py` | passed |
| Real PostgreSQL — expiry via confirmation and via the existing worker, repeated expiry harmless | `tests/test_view_post.py` | passed |
| Real PostgreSQL — concurrent confirmations settle exactly once | `tests/test_view_post.py` | passed |
| Real PostgreSQL — shared settlement/release/expiry with injected fixed clock | `tests/test_earn_postgres.py` | passed |
| Real Redis — fixed-window enforcement, including a confirmation scope | `tests/test_rate_limit.py` | passed |
| Full suite | `pytest -q` | **234 passed** (correction pass: 232; initial Phase 5 run: 223) |
| Ruff | `ruff check src tests`, `ruff format --check src tests` | passed |
| Babel | `pybabel compile` | catalogs compiled |
| Alembic | `alembic check` | no new upgrade operations |
| Live Telegram | real bot token + controlled public channel post | **not executed — no credentials/test chat available** |

Mocked Telegram responses are **not** counted as live verification.

The correction pass specifically verified: a `VIEW_POST` attempt with `confirm_after IS NULL` cannot settle or confirm and leaves the attempt and reservation intact; a missing `VIEW_CONFIRM_SECRET` rejects Start and confirmation; a modified token, altered attempt id, foreign user, changed issue time, malformed token, missing secret, and stale callback are rejected; the packed payload stays within 64 bytes even with large ids; delay values 0, 301, non-integer, and boolean are rejected before any attempt or reservation; and the persisted delay snapshot survives a later task-config change while a 300-second delay is rejected when it cannot fit inside the attempt TTL.

The freshness follow-up moved the freshness boundary into `ViewPostService.confirm()`: after authenticating the HMAC, the service compares `issued` with PostgreSQL `clock_timestamp()` and accepts only a 900-second maximum age with 60 seconds of permitted future skew. The tests verify that a stale or excessively future-dated callback with a valid HMAC raises `view_callback_stale`, creates no completion, posts no `attempt_settle` transaction, leaves the attempt `STARTED`, and leaves attempt escrow untouched. Exact boundary values (900 seconds old and 60 seconds ahead) are accepted; the settled-attempt boundary case returns a duplicate result with no second completion or ledger transaction. The confirmation keyboard now takes its issue time from the same database clock, while the handler check remains an early rejection only.

### 16.2 Manual staging checklist for view posts (not executed)

1. Create a controlled test bot and a public test channel with at least one post; ensure the post link has the public `t.me/<username>/<id>` form.
2. Seed one funded active `view_post` campaign with timed confirmation and a delay in the 1–300 second range; never seed production data.
3. Start the worker with a real `BOT_TOKEN` and `VIEW_CONFIRM_SECRET`; open Earn. Confirm a separate View posts count and empty/non-empty state in RU and EN.
4. Open a view-post card. Confirm it shows the public post link, minimum delay, reward, instructions, retention information, targeting, and the honest timed-confirmation disclaimer; confirm no attempt or reservation exists yet.
5. Press Start and confirm exactly one attempt with `confirm_after = clock_timestamp() + delay` and one gross reservation. Press Start again and confirm no second attempt/reservation.
6. Press `I Viewed It` immediately; confirm the remaining-time alert and that the attempt/reservation still exist.
7. Wait until the delay passes, press `I Viewed It`, and confirm one completion, the exact integer split, and the fee/referral entries.
8. Press the same button again or reuse the old message; confirm a duplicate result with no second completion or ledger transaction.
9. Let another attempt expire; confirm the worker releases it exactly once and that a later confirmation reports the localized expired result.
10. Try to hide a task with an active attempt; confirm the refusal. After settlement/expiry, hide it and confirm no money or task status changes.
11. Attempt malformed/invite/`/c/`/credential-bearing/non-Telegram targets; confirm they never appear and Start rejects them.
12. Switch RU/EN during an active attempt; confirm the attempt still settles once with unchanged amounts.
13. Exercise Start/confirm rapidly; confirm the configured Redis limits fail closed with a retry message.
14. Edit a copied callback token or attempt id, use another Telegram account, and replay an old message after 15 minutes; confirm each is rejected without a completion or ledger transaction. The stale replay must be rejected by the application service's database-clock freshness check, not only by the handler's early check.
15. Remove `VIEW_CONFIRM_SECRET`; confirm view-post Start is refused and an existing confirmation fails closed.

---

## 17. Phase 6 executed test record and staging checklist

### 17.1 Executed Phase 6 record (29 November 2026)

Environment: Windows/PowerShell; Python 3.14.10; PostgreSQL 18.7 on `127.0.0.1:15432`; Redis 8.10.3 on `127.0.0.1:16379`. The suite used SQLAlchemy's supported pure-Python fallback because local application-control policy blocks the unsigned C-extension DLLs; native `asyncpg`, `pydantic-core`, and `greenlet` extensions loaded normally. This is a host test-environment workaround, not a deployment change.

| Layer | Tests | Result |
|---|---|---|
| Unit — reaction normalization, allowed sets, removed/anonymous/mismatch handling | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — reaction personal update settles once; duplicate/out-of-order is idempotent | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — reaction target resolved from a public post URL when no message id is stored | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — automatic reaction tasks hidden/rejected when `message_reaction` is not requested | `tests/test_phase6_verifiers.py` | passed |
| Unit — `initData` HMAC, duplicate keys, malformed payload, non-ASCII hash, user/auth_date parsing | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — Web App valid `initData` settles once; wrong user/task/nonce, stale/future auth_date, tampered hash, and replay rejected | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — Premium Boost pass settles; no boost stays open; permission/API failure never settles or downgrades; `is_premium` alone does not pass | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — manual screenshot submission holds the reserve; owner approval settles once with `submission_id`; rejection releases once | `tests/test_phase6_verifiers.py` | passed |
| Unit — review callback remains valid for the 24-hour attempt TTL and rejects foreign actors | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — duplicate review is idempotent; automatic tasks are never downgraded; rollback leaves the reservation intact | `tests/test_phase6_verifiers.py` | passed |
| Mocked-Telegram handler flow — Start, screenshot prompt, upload, owner review, localized screens | `tests/test_phase6_verifiers.py` | passed |
| Config — allowed-update validation, fail-closed Web App default, freshness/nonce bounds | `tests/test_config.py` | passed |
| Locale completeness and placeholder parity | `tests/test_locales.py` | 17 passed |
| Full suite | `pytest -q` | **256 passed** (74.23 s final run) |
| Concurrency subset | `concurr`/`race`/`duplicate`/`parallel` across Earn, ledger, users, view-post, and Phase 6 suites | 23 passed, repeated 4 times |
| Ruff | `ruff check .`, `ruff format --check .` | passed; 109 files formatted |
| Babel | `pybabel compile` (ru, en) | catalogs compiled |
| Alembic | `alembic upgrade head`, `alembic check` | passed; no new upgrade operations |
| uv | `uv lock --check`, `uv sync --frozen --all-extras` | passed |
| Live Telegram | reaction delivery, `getUserChatBoosts`, Mini App `initData` | **not executed — no token, controlled chats, or Mini App endpoint** |
| CI | GitHub Actions | **not executed; no pass claimed** |

Mocked Telegram responses are **not** counted as live verification.

### 17.2 Manual staging checklist for Phase 6 (not executed)

1. Create a controlled test bot and a public test channel; add the bot as an administrator and enable `message_reaction` in the deployed update list.
2. Seed one funded automatic `reaction` task with a specific allowed reaction and one manual `reaction` task; confirm the catalogue counts and the automatic/manual labels in RU and EN.
3. Start the automatic reaction task, react with an allowed reaction from a second account, and confirm exactly one completion and ledger transaction. Remove the reaction first on another attempt and confirm no credit.
4. React with a non-allowed reaction, then with the allowed one; confirm only the matching event settles.
5. Remove `message_reaction` from `TELEGRAM_ALLOWED_UPDATES`; restart and confirm automatic reaction tasks disappear and Start is refused with a clear message, while manual reaction tasks remain.
6. Seed a funded manual `bot_action` task; Start, upload a screenshot, confirm `pending_review` and a held reservation, then approve as owner and confirm one settlement linked to the submission.
7. Reject a second submission with each reason code and confirm one release, no completion, and an idempotent repeat.
8. Seed a funded automatic `premium_boost` task in a channel where the bot is an administrator. Check with a non-boosting Premium account (no credit, attempt open), then boost and check again (one credit).
9. Repeat the boost check with a non-Premium account and confirm the task is not listed; confirm `is_premium` alone never settles.
10. Remove the bot's admin rights and confirm the boost check fails closed without settlement or silent manual fallback.
11. Seed a funded manual `web_app` task; Start, upload a screenshot, and complete owner review. Confirm `WEB_APP_ENABLED=false` hides automatic Web App tasks.
12. With a controlled Mini App endpoint and `WEB_APP_ENABLED=true` plus a 32+ character `WEB_APP_ATTESTATION_SECRET`, submit valid `initData` and a correctly bound attestation; confirm one settlement. Repeat with the same nonce, alter the attestation signature or payload, use a stale/future `auth_date`, an expired/over-long-TTL attestation, an attestation whose `expires_at` equals the current PostgreSQL second, another user, another attempt, another nonce, and a non-`completed` result; confirm each is rejected without nonce consumption, completion, or a ledger transaction.
13. Confirm no raw `initData`, bot token, nonce, attestation secret, or screenshot file reference appears in logs or user-facing errors.
14. Exercise Start, screenshot upload, boost check, and review rapidly; confirm the configured Redis limits fail closed.
15. Switch RU/EN during active attempts; confirm all four task types keep the same amounts and settle/release once.
16. Confirm Phase 7 screens (campaign wizard, My Campaigns, funding UI) are absent.
17. Start a reaction task, react once, remove the reaction, and then replay the earlier add update (or its `update_id`) with a lower id; confirm no credit. Confirm a reaction in the same second as Start behaves as documented.
18. Submit a photo and a document; confirm the submission transaction writes one `notification_outbox` row and the worker delivers the actual media with submission/task/performer context and both review buttons. Confirm the row becomes `sent`. Simulate a media send failure and confirm the original row becomes `failed`, no text prompt or review controls are sent, the submission stays `pending_review` with its reservation held, and a later successful retry marks the same row `sent`. Separately confirm a missing/invalid file reference fails closed with no message.
19. Remove `WEB_APP_ATTESTATION_SECRET` while `WEB_APP_ENABLED=true`; confirm startup fails. With the flag false or the secret absent, confirm automatic Web App tasks are hidden and Start is refused while manual Web App tasks still work.
20. Confirm the owner, an admin/moderator, and a stranger receive the expected review authorization; a rejection still requires a reason and settles/releases exactly once.

### 17.3 Phase 6 correction pass executed record (1 December 2026)

This record covers the intermediate correction commit. The final hardening behavior, including fail-closed media delivery, is recorded in 17.4.

Environment: Windows/PowerShell; Python 3.14.10; PostgreSQL 18.7 on `127.0.0.1:15432`; Redis 8.10.3 on `127.0.0.1:16379`; real `asyncpg` and `greenlet`; the host application-control policy blocked the `pybabel.exe` launcher, so the equivalent Babel `main()` entry point ran through the same interpreter. This is a host launcher workaround, not a product change.

| Layer | Tests | Result |
|---|---|---|
| Real PostgreSQL — reaction pre-start event rejected; same-second event accepted by documented policy | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — missing/naive timestamp and missing/non-positive `update_id` fail closed; attempt untouched | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — removal/mismatch persist the ordering watermark; a later older matching event cannot settle; a newer one can | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — watermark is read back in a new session | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — submission writes a durable outbox row; photo and document evidence delivered as media with context and review controls; row becomes `sent` | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — intermediate behavior: media failure fell back to text without leaking the file reference (superseded by 17.4 fail-closed behavior) | `tests/test_phase6_verifiers.py`, `tests/test_notifications.py` | passed at that commit |
| Real PostgreSQL — missing/tampered/wrong-context/expired/future/over-long-TTL attestations rejected before nonce consumption; valid attestation settles once | `tests/test_phase6_verifiers.py` | passed |
| Config — attestation secret required when enabled, 32-character floor, secret redacted | `tests/test_config.py` | passed |
| Full suite | `pytest -q` | **269 passed** (84.49 s) |
| Concurrency subset (Phase 6 duplicate reaction and duplicate approval) | real PostgreSQL, 3 consecutive runs | 2 passed each run |
| Ruff | `ruff check .`, `ruff format --check .` | passed |
| Babel | compile (ru, en) | catalogs compiled |
| Alembic | `alembic upgrade head`, `alembic check` | passed; no new upgrade operations |
| uv | `uv lock --check`, `uv sync --frozen --all-extras` | passed |
| Live Telegram | reaction delivery, media forwarding, `getUserChatBoosts`, attestation endpoint | **not executed — no token, controlled chats, or integrator** |
| CI | GitHub Actions | **not executed; no pass claimed** |

Mocked Telegram responses are **not** counted as live verification.

### 17.4 Phase 6 final hardening executed record (1 December 2026)

Environment: Windows/PowerShell; Python 3.14.10; PostgreSQL 18.7 on `127.0.0.1:15432`; Redis 8.10.3 on `127.0.0.1:16379`; Docker Desktop was started to restore the compose services. Babel ran through the module entry point because the host policy blocks the `pybabel.exe` launcher.

| Layer | Tests | Result |
|---|---|---|
| Real PostgreSQL — review-media failure leaves the original outbox row `failed` with `attempts=1`; no text or controls are sent; submission stays `pending_review` and escrow stays held | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — a later retry with successful media marks the same row `sent` and delivers two review buttons | `tests/test_phase6_verifiers.py` | passed |
| Real PostgreSQL — missing media reference fails closed at the outbox: row `failed`, no message, no media | `tests/test_phase6_verifiers.py` | passed |
| Sender — media failure raises `NotificationDeliveryError` and never falls back to text; missing/empty/non-string reference and review-without-media fail closed | `tests/test_notifications.py` | passed |
| Real PostgreSQL — attestation rejected at the exact expiration second; existing binding, tampering, TTL, and replay checks unchanged | `tests/test_phase6_verifiers.py` | passed |
| Full suite | `pytest -q` | **272 passed** (87.82 s) |
| Phase 6 + notifications targeted suite | `pytest tests/test_notifications.py tests/test_phase6_verifiers.py -q` | 37 passed |
| Concurrency subset (Phase 6 duplicate reaction and duplicate approval) | real PostgreSQL, 3 consecutive runs | 2 passed each run |
| Ruff | `ruff check .`, `ruff format --check .` | passed |
| Babel | compile (ru, en) | catalogs compiled |
| Alembic | `alembic upgrade head`, `alembic check` | passed; no new upgrade operations |
| uv | `uv lock --check`, `uv sync --frozen --all-extras` | passed |
| Live Telegram | reaction delivery, media forwarding, `getUserChatBoosts`, attestation endpoint | **not executed — no token, controlled chats, or integrator** |
| CI | GitHub Actions | **not executed; no pass claimed** |

Mocked Telegram responses are **not** counted as live verification.

---

## 18. Phase 7 executed test record and staging checklist

### 18.1 Executed Phase 7 record (2 December 2026)

| Layer / scenario | Test | Result |
|---|---|---|
| Unit — preview economics, gross/reward/fee/capacity, remainder and limits | `tests/test_campaigns.py` | passed |
| Unit — advertiser screens localized RU/EN; keyboards owned by the recipient | `tests/test_advertise_ui.py` | passed |
| Unit — foreign, stale, forged, and unknown advertiser/wizard callbacks rejected | `tests/test_advertise_ui.py` | passed |
| Real PostgreSQL — draft is private and unfunded; final confirmation funds escrow and activates the task | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — insufficient balance rolls back campaign, task, funding operation, and ledger rows | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — duplicate confirmation with the same key returns one campaign and one funding operation | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — pause hides the listing; resume restores it; terminal campaigns cannot resume | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — cancellation refunds unreserved escrow once; active reservation is preserved and refunded after release | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — owner-only detail/list access; other users see nothing | `tests/test_campaigns.py` | passed |
| Real PostgreSQL — statistics report budget, escrow, reserved, spent, refunded, completed, pending | `tests/test_campaigns.py` | passed |
| Concurrency — duplicate final confirmation funds once | `tests/test_campaigns.py` | 3 runs, passed |
| Concurrency — last-capacity attempt start has one winner | `tests/test_campaigns.py` | 3 runs, passed |
| Concurrency — pause/start race never overspends | `tests/test_campaigns.py` | 3 runs, passed |
| Concurrency — cancellation/start race leaves no stranded escrow | `tests/test_campaigns.py` | 3 runs, passed |
| Concurrency — duplicate cancellation refunds once | `tests/test_campaigns.py` | 3 runs, passed |
| Concurrency — settlement/completion race creates one completion | `tests/test_campaigns.py` | 3 runs, passed |
| Full suite | `pytest -q` | **295 passed** (115.53 s) |
| Phase 7 targeted suite | `pytest tests/test_campaigns.py tests/test_advertise_ui.py tests/test_start_flow.py -q` | 49 passed |
| Ruff | `ruff check .`, `ruff format --check .` | passed |
| Babel | compile (ru, en) | catalogs compiled |
| Alembic | `alembic upgrade head`, `alembic check` | passed; no new upgrade operations |
| uv | `uv lock --check`, `uv sync --frozen --all-extras` | passed |
| Live Telegram | channel/group join, reaction delivery, media forwarding, `getUserChatBoosts`, attestation endpoint | **not executed — no token, controlled chats, or integrator** |
| CI | GitHub Actions | **not executed; no pass claimed** |

Mocked Telegram responses are **not** counted as live verification.

### 18.2 Manual staging checklist (not executed)

1. Configure a bot token, `WEB_APP_ENABLED=false`, and a controlled public test channel/group with the bot as administrator.
2. Run the wizard for each task type; verify the target hint, preview economics, and that the final confirmation debits exactly the budget once.
3. Verify a draft never appears in Earn and a paused campaign disappears immediately; resume restores it only when the stored target is valid and escrow is sufficient.
4. Start an attempt, then cancel the campaign from another client; verify the campaign becomes `draining`, the reservation remains, and the owner receives one refund after the attempt settles or expires.
5. Tap Confirm, Pause, Resume, and Cancel twice quickly; verify no duplicate funding, refund, or notification.
6. Switch RU/EN and verify every screen, error, limitation, and notification is localized with matching placeholders.
7. Verify a second advertiser cannot open, pause, resume, or cancel the first advertiser's campaign by forging callback data.

### 18.3 Phase 7 correction pass executed record (3 December 2026)

| Layer / scenario | Test | Result |
|---|---|---|
| Unit — every statistic definition: total, completed, active, distinct pending review, failed, rejected subset, expired, cancelled, remaining capacity | `tests/test_phase7_corrections.py` | passed |
| Real PostgreSQL — empty campaign reports full capacity and funded balance | `tests/test_phase7_corrections.py` | passed |
| Real PostgreSQL — cancellation refund is visible in statistics | `tests/test_phase7_corrections.py` | passed |
| Unit — preflight success, non-admin bot, target not found, bot removed, chat-type mismatch, URL mismatch, invite-link rejection | `tests/test_phase7_corrections.py` | passed |
| Unit — reaction automatic gating, manual reaction without admin, Premium Boost admin requirement | `tests/test_phase7_corrections.py` | passed |
| Real PostgreSQL — missing/mismatched/expired approval leaves an unfunded draft with no ledger row | `tests/test_phase7_corrections.py` | passed |
| Real PostgreSQL — matching approval funds once; duplicate confirmation is idempotent without a new preflight | `tests/test_phase7_corrections.py` | passed |
| Unit — automatic verification fails closed instead of silently switching to manual | `tests/test_phase7_corrections.py` | passed |
| Unit — preview shows the actual target, instructions, total fee, and "not verified yet" note | `tests/test_phase7_corrections.py` | passed |
| Unit — retention is informational in RU and EN | `tests/test_phase7_corrections.py` | passed |
| Unit — public chat URLs accepted; invite, credential, non-Telegram, short `/c/`, extra-path, and malformed URLs rejected | `tests/test_phase7_corrections.py` | passed |
| Unit — bot action public username rules; strict public view-post; Web App HTTPS preservation | `tests/test_phase7_corrections.py` | passed |
| Existing Phase 7 financial and race suite | `tests/test_campaigns.py` | passed |
| Full suite | `pytest -q` | **327 passed** |
| Ruff | `ruff check .`, `ruff format --check .` | passed |
| Babel | compile (ru, en) | catalogs compiled |
| Alembic | `alembic upgrade head`, `alembic check` | passed; no schema change |
| Live Telegram target preflight | real channel/group admin checks, reaction updates, boost prerequisites | **not executed — no controlled targets; only fake-adapter tests and one real `getMe` check** |
| CI | GitHub Actions | **not executed; no pass claimed** |

The correction suite uses a fake `TelegramGateway` for target checks. That is unit coverage, not live Telegram verification.

### 18.4 Premium Boost manual verification record (5 December 2026)

| Layer / scenario | Test | Result |
|---|---|---|
| Unit — automatic Premium Boost with bot administrator preflight funds once | `tests/test_phase7_premium_boost.py` | passed |
| Unit/real PostgreSQL — automatic Premium Boost without admin is rejected before funding; no ledger, escrow, or publication | `tests/test_phase7_premium_boost.py` | passed |
| Unit — manual Premium Boost preflight succeeds without administrator rights | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — manual Premium Boost creation funds escrow and activates the task | `tests/test_phase7_premium_boost.py` | passed |
| Unit — wizard offers both automatic and manual Premium Boost choices | `tests/test_phase7_premium_boost.py` | passed |
| Unit — preview shows the selected mode and mode-specific limitations in RU/EN | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — manual Premium Boost task appears in the Earn catalogue | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — screenshot submission creates `pending_review` and holds the reservation | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — approval settles exactly once with one completion | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — rejection releases exactly once | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — duplicate confirmation funds once | `tests/test_phase7_premium_boost.py` | passed |
| Real PostgreSQL — unauthorized reviewer cannot approve | `tests/test_phase7_premium_boost.py` | passed |
| Full suite | `pytest -q` | **339 passed** (93.82 s) |
| Ruff | `ruff check .`, `ruff format --check .` | passed |
| Babel | compile (ru, en) | catalogs compiled |
| Live Telegram Premium Boost verification | real `getUserChatBoosts` against a boosted channel | **not executed — no controlled boosted channel or admin bot** |
| CI | GitHub Actions | **not executed; no pass claimed** |

Manual Premium Boost evidence is a screenshot reviewed by the campaign owner/moderator; it is not cryptographic proof and the bot does not call `getUserChatBoosts` for manual tasks.

---

## 19. Phase 8 executed test record — cheques (5 December 2026)

### 19.1 Service, security, and UI

| Layer / scenario | Test | Result |
|---|---|---|
| Unit — code generation, normalization, keyed digest, AES-GCM round-trip, claim-token binding | `tests/test_cheques.py` | passed |
| Unit — validation: minimum, maximum, activations, divisibility, expiry bounds | `tests/test_cheques.py` | passed |
| Real PostgreSQL — creation funds escrow and debits the creator exactly once | `tests/test_cheques.py` | passed |
| Real PostgreSQL — duplicate confirmation with the same code returns the funded cheque | `tests/test_cheques.py` | passed |
| Real PostgreSQL — claim credits one activation, sets status, and refuses a second claim | `tests/test_cheques.py` | passed |
| Real PostgreSQL — self-claim, cancelled, expired, exhausted, and underfunded rejections; a retry after the last activation stays idempotent | `tests/test_cheques.py` | passed |
| Real PostgreSQL — cancel/expiry refunds only the unclaimed remainder | `tests/test_cheques.py` | passed |
| Security — plaintext code absent from the cheque row and ledger metadata | `tests/test_cheques.py` | passed |
| Real PostgreSQL — creator list/detail isolation and pagination | `tests/test_cheques.py` | passed |
| Worker — due cheques expire and refund, non-due cheques do not | `tests/test_cheques.py` | passed |
| UI — menu opens cheque home | `tests/test_cheque_ui.py` | passed |
| UI — wizard amount → activations → preview → confirm → deep link | `tests/test_cheque_ui.py` | passed |
| UI — duplicate confirm does not double fund | `tests/test_cheque_ui.py` | passed |
| UI — claim preview then claim callback credits once and shows already-claimed | `tests/test_cheque_ui.py` | passed |
| UI — callback token bound to another user is rejected without editing the screen | `tests/test_cheque_ui.py` | passed |
| UI — cancel confirm refunds the unclaimed remainder | `tests/test_cheque_ui.py` | passed |
| Config — cheque secret required in production, minimum length, redacted summary | `tests/test_config.py` | passed |

### 19.2 Real-PostgreSQL concurrency

`tests/test_cheques_postgres.py` contains five scenarios, each parametrized over three iterations (15 tests per run). The file was run three times: **15 passed** each run, 45 scenario executions total.

| Scenario | Invariant |
|---|---|
| Last activation | Exactly one claimant wins; the loser sees exhausted; escrow and claims reconcile |
| Over-capacity | Claims never exceed `activation_limit`; no negative escrow |
| Duplicate request | The same user is credited once under concurrent retries |
| Claim vs cancel | Exactly one terminal outcome; total value is conserved |
| Claim vs expiry | Exactly one terminal outcome; no claim and refund both pay the same amount |

### 19.3 Repository-wide checks

| Check | Result |
|---|---|
| Full suite | **398 passed** (107.42 s) on Python 3.14.10, PostgreSQL 18.7, Redis 8.10.3 |
| Ruff | `ruff check src tests` and `ruff format --check src tests` passed |
| Babel | RU/EN catalogs compiled |
| Alembic | `alembic current`/`heads` at `9f2c7a1b4d6e`; `alembic check` reported no new operations |
| Live Telegram deep-link/claim | **not executed — no live bot run was performed** |
| CI | GitHub Actions | **not executed; no pass claimed** |

The test environment uses real PostgreSQL and Redis; the SQLAlchemy C-extension wheels were unavailable under host policy, so the pure-Python fallback was used. That is a local environment limitation, not a test-only mock of the database.

---

## 20. Phase 11 executed test record — mandatory subscription checks (13 December 2026)

### 20.1 Coverage groups

| Group | Scenarios |
|---|---|
| A. Owner lifecycle | Add public username/link; type check; bot-admin requirement; config creation; item add/dedupe; required/optional toggle; ordering up/down at edges; pause/resume rules; chat pause/resume/check; item/chat removal. |
| B. Private-link secrecy | AES-GCM ciphertext contains no plaintext; 32-byte keyed fingerprint; masked rendering; wrong-key decryption fails; missing codec fails closed; private link rejected as an add target; malformed public/private links rejected. |
| C. Multi-resource outcomes | Member/creator pass; left fail; 429 with `retry_after`; server/network temporary failures; `partial`; all-unresolved `error`; chat-not-found access update; paused-resource error; optional item does not block a pass; one check-run row per report. |
| D. Global gate safety | No selection → no policy; untrusted owner → no policy; paused config → no policy; optional-only config → no policy; trusted active config → gate; failing gate shows no menu; passing gate continues; unavailable gateway fails closed; untrusted selected config does not gate. |
| E. `my_chat_member` | Loss updates metadata and notifies once; duplicate update does not duplicate outbox; restoration does not auto-resume; owner-removed chat stays removed; notification count assertions. |
| F. Ownership/concurrency/idempotency | Cross-owner config/chat mutations rejected; five concurrent duplicate adds produce one row; four concurrent checks produce four independent runs. |
| G. Localization/UI | RU/EN owner, chat, and verify screens render without missing keys or placeholders; private link absent from all rendered text; stale/foreign callbacks rejected; unknown/invalid callback actions raise; five distinct rate-limit scopes; aggregate semantics asserted directly; handler home/open/optional/history flow; add-text flow persists a required item. |

### 20.2 Executed checks (13 December 2026, Python 3.14.10)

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

### 20.3 Staging checklist (not executed)

- [ ] Add a real public channel and a real public group where the bot is administrator; confirm type mismatch and non-admin rejection.
- [ ] Attach a real private invite link, confirm the owner screen shows only the mask, and confirm a participant receives a working URL button after a failed check.
- [ ] Verify a participant who is a member, one who is not, one with a pending join request, and one after a 429.
- [ ] Remove the bot from the chat and confirm the owner notification; restore rights and confirm no automatic resume; run Check access then Resume.
- [ ] Configure `MANDATORY_GLOBAL_CONFIG_ID` with a trusted admin-owned active config; confirm failing users see no menu and passing users do; unset it and confirm normal `/start`.
- [ ] Repeat Verify, Add, Pause/Resume, and callback clicks quickly to confirm rate limiting and idempotency.

Live Telegram was **not executed** in Phase 11. This is an honest limitation, not a claimed pass.

---

## 21. Phase 11 corrective-pass test record — pauses and access errors (13 December 2026)

### 21.1 Added regression scenarios

| Group | Scenarios |
|---|---|
| Manual pause | Pause a resource, run a successful Check Access, assert it stays paused with observed administrator metadata; participant verification remains blocked with `resource_paused`; explicit Resume enables it and a member passes. |
| Paused + `my_chat_member` | Pause, then deliver an administrator membership update twice; resource stays paused, `can_check_members` stays false, no resurrection, participant verification stays blocked. |
| Access loss/restoration | Loss blocks verification; restoration updates observed permission only; Resume before a fresh check fails; a fresh successful check records the observation but verification stays blocked; explicit Resume then enables a member pass. |
| Removed resources | Owner removal survives a later administrator update and a direct successful check; Resume fails; the resource is not resurrected. |
| In-flight check | A participant check snapshotted before a pause and later observing an access problem does not clear the pause. |
| Transient access-check errors | `RATE_LIMITED` (with `retry_after`), `NETWORK`, `SERVER`, `UNKNOWN`, and `INVALID_REQUEST` leave a healthy resource `ok`, keep `can_check_members` true, keep `bot_member_status = administrator`, and surface the classified error. The same failures leave an existing blocked resource blocked with its metadata unchanged. A later successful check updates observed permissions normally. |
| Definitive access errors | `CHAT_NOT_FOUND` → `chat_not_found`; `BOT_NOT_ADMIN` → `missing_rights`; `BOT_REMOVED` → `kicked`. Each sets `can_check_members = false`, leaves `removed_at` null, and surfaces `telegram_<failure>`. |
| Duplicate/out-of-order updates | Duplicate `my_chat_member` updates do not duplicate outbox rows; a stale loss can block conservatively but cannot reactivate; a stale restoration cannot clear a pause or re-enable a blocked resource. |
| Concurrency | Check Access racing a later Pause never ends `ok` and verification stays blocked; Resume attempted before an in-flight Check Access completes fails with `resume_needs_check`, then succeeds after the check. Both cases repeated three times. |

`SubscriptionVerifier` membership semantics remain covered by the existing verification tests and were not changed.

### 21.2 Executed checks (13 December 2026, Python 3.14.10)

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

No migration was added. The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used the supported pure-Python fallback; PostgreSQL and Redis were real.

### 21.3 Staging checklist (not executed)

- [ ] Pause a real managed channel, run Check access, confirm it stays paused, then Resume and confirm participant checks work.
- [ ] Remove bot administrator rights, confirm the owner notification, restore rights, confirm no automatic resume, then run Check access and Resume.
- [ ] Confirm an owner-removed chat is not resurrected by a later membership event.
- [ ] Induce a 429 and a network failure and confirm the resource's stored access state and bot status are unchanged.

Live Telegram was **not executed** in this corrective pass. This is an honest limitation, not a claimed pass.

---

## 22. Phase 11 corrective-pass test record — stale policy after membership checks (13 December 2026)

### 22.1 Added race scenarios

Every scenario uses a fake gateway that blocks inside `getChatMember` (not only `getBotChatMember`) with `asyncio.Event`s, commits a PostgreSQL mutation while the check awaits Telegram, releases a successful response, and asserts the final report, the user-facing gate decision, the persisted check-run row, and the mutated PostgreSQL state. No sleeps are used.

| Group | Scenarios |
|---|---|
| Resource pause | Pause a resource during the membership call; report is `error`/`policy_changed`, resource stays `paused`, `can_check_members = false`, check run stores `snapshot_valid = false` and `candidate_result = pass`. |
| Config pause | Deactivate the config during the call; report is `error`/`policy_changed`, config stays inactive, run is `error`. |
| New required item | Add a second required item during the call; report is `error`/`policy_changed`, both items persist, run is `error`. |
| Required/optional change | Toggle the sole item in both directions during the call; report is `error`/`policy_changed`, the new flag persists. |
| Resource removal | Owner-remove the resource during the call; chat keeps `removed_at`, item is deleted, report and gate deny. |
| Config item removal | Remove the item without removing the chat; chat stays `ok`, item is gone, report is `error`/`policy_changed`. |
| Item replacement | Remove the old item and add a replacement during the call; the stale PASS is rejected and only the replacement remains in the policy. |
| Chat identity change | Change the managed chat's `telegram_chat_id` during the call; report is `error`/`policy_changed`. |
| Ordering | Reorder two items during the call; results stay attached to managed-chat ids and the unchanged policy still evaluates normally. |
| Global gate | Config pause, new required item, resource removal, and trusted-admin revocation during the call all return `blocked = True`, show the unavailable/verify screen, and persist an `error` run. A policy that becomes unresolved after the gate's entry check also denies. |
| Control | No mutation during a blocked successful call still returns `PASS`; the gate control grants access with no menu; ordering does not mis-associate results. |

Existing Phase 11 access-state tests were rerun unchanged: manual pause/Resume, transient vs definitive failures, restoration while paused, removed resources, and Check Access vs Pause/Resume races. A resource already blocked in the snapshot (no in-flight mutation) is reported as `error`/`resource_unavailable`; a concurrent mutation is `error`/`policy_changed`.

### 22.2 Executed checks (13 December 2026, Python 3.14.10)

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

No migration was added. The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used the supported pure-Python fallback; PostgreSQL and Redis were real. Live Telegram was **not executed**.

### 22.3 Staging checklist (not executed)

- [ ] Run a participant check while an operator pauses the resource/config and confirm the participant is denied rather than passed.
- [ ] Add a required resource or revoke the global config owner's admin role during a check and confirm the gate denies.
- [ ] Confirm an item replacement or resource removal during a check produces an auditable `error` run and no menu access.

---

## 23. Phase 11 corrective-pass test record — optional resources remain non-gating (15 December 2026)

### 23.1 Added regression scenarios

All tests use real PostgreSQL and the existing fake gateways; concurrency cases use `asyncio.Event` barriers and no sleeps.

| Scenario | Assertion |
|---|---|
| Optional resource paused before verification | Healthy required resource still yields aggregate `PASS`; optional item is recorded as `permanent_failure`/`resource_paused`; run is `pass` with `snapshot_valid = true`; optional stays `paused`, `can_check_members = false`. |
| Optional resource with `can_check_members = false` | Required resource still passes; optional item is `bot_not_admin`/`bot_cannot_check`; run is `pass`; optional lifecycle remains `ok` with `can_check_members = false`. |
| Optional resource definitive Telegram access error | Required resource passes; optional item is `chat_not_found`; run is `pass`; optional persisted as `chat_not_found` with `can_check_members = false`. |
| Subsequent check after optional was marked blocked | Optional resource persisted as `missing_rights`, `can_check_members = false`; required resource still yields `PASS`; optional item is `bot_not_admin`/`access_not_confirmed`. |
| Optional paused during in-flight `getChatMember` | Required resource passes; optional Telegram result is `pass`; run remains `pass` with `snapshot_valid = true`; optional chat stays `paused`, `can_check_members = false`. |
| Required paused during in-flight `getChatMember` with optional present | Aggregate fails closed as `error`/`policy_changed`; per-item candidate statuses stay `pass`; run stores `snapshot_valid = false`, `candidate_result = pass`; required chat stays paused, optional unchanged. |
| Required/optional flag change during in-flight check (both directions) with mixed policy | Aggregate is `error`/`policy_changed`; item mapping change persists; run is `error` with `snapshot_valid = false`. |
| Optional item removed during in-flight check | Aggregate is `error`/`policy_changed`; item disappears from PostgreSQL; old optional chat stays `ok`; run is `error`. |
| Optional item replaced during in-flight check | Aggregate is `error`/`policy_changed`; items become required + replacement optional; old optional chat stays `ok`; run is `error`. |
| Optional resource owner-removed during in-flight check | Aggregate is `error`/`policy_changed`; item removed; optional chat is `removed_at` + `paused` + `can_check_members = false`; run is `error`. |

Existing Phase 11 required-resource, config, trusted-admin, gate, lifecycle, and access-state tests were rerun unchanged.

### 23.2 Executed checks (15 December 2026, Python 3.14.10)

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

No migration was added. The host application-control policy blocks unsigned SQLAlchemy C-extension modules, so tests used the supported pure-Python fallback; PostgreSQL and Redis were real. Live Telegram was **not executed**.

### 23.3 Staging checklist (not executed)

- [ ] Confirm a config with a healthy required resource and a paused/blocked optional resource still shows a pass for a subscribed participant.
- [ ] Confirm an optional access error is visible per item without hiding the main menu for a subscribed required resource.
- [ ] Confirm a required-resource pause during verification still denies access.
