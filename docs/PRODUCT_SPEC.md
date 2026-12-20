# PR Point — Product Specification (Phase 0)

**Status:** Approved product baseline — implemented incrementally  
**Version:** 1.0  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (19 November 2026):** Registration, locale selection, main menu, and the account profile are implemented (Phase 3). Earn, advertise, cheque, Stars, referral payout, mandatory-subscription, statistics, support, and admin flows are **not** implemented; menu entries for them are explicitly marked unavailable. Schema for most future tables exists.

> This document restates the approved product baseline for implementation and review. It does not replace the canonical technical specification. If this document and the canonical specification conflict, the canonical specification wins; the conflict must be recorded in `docs/DECISIONS.md`.

---

## 1. Product definition

PR Point is a Telegram mutual-promotion marketplace. One account can act in both roles:

- **Performer:** completes promotion tasks published by other users and earns internal Points.
- **Advertiser:** spends Points to promote channels, groups, posts, bots, Web Apps, and supported channel boosts.

Points are an internal, non-withdrawable unit. PR Point is not a bank, wallet, or cash-out service. The product must never imply that Points can be converted to money in v1.

### 1.1 Product goals

1. Make the earn → verify → settle → spend loop understandable and safe.
2. Preserve the useful PR GRAM interaction patterns while using original PR Point identity, copy, code, and economics.
3. Keep every financial movement atomic, auditable, and idempotent.
4. Be honest about Telegram limitations: never claim to verify more than Telegram actually verifies.
5. Ship Russian and English from the first release.
6. Operate as a modular monolith that a small team can run on one VPS.

### 1.2 Non-goals for v1

- Withdrawals, fiat/crypto conversion, or cash rewards.
- Proving that a human actually read or understood a post.
- Reading arbitrary private chat history of another bot.
- Covert device fingerprinting, IP collection, or precise geolocation.
- Microservices, Kubernetes, multi-region deployment, or a pre-emptive Rust service.
- A full public website or separate web admin dashboard. The architecture must allow one later.
- Quests/achievements as a launch-blocking module.

---

## 2. Roles and permissions

| Role | Capabilities | Restrictions |
|---|---|---|
| User | Earn, advertise, create cheques, top up, manage account | One account per Telegram user |
| Advertiser | Own campaigns, review submissions, manage budget | Cannot complete own tasks; cannot review own submission as a performer |
| Moderator | Review escalated submissions/reports, moderate content | No direct balance edits; actions audited |
| Administrator | Manage users, campaigns, economy settings, payments, moderation, support | Financial changes only via compensating ledger transactions with reason |
| System worker | Outbox, expiry, retention, auto-task, reconciliation jobs | Not a Telegram role; no user-facing authority |

Role checks are always server-side. Callback data never grants authority.

### 2.1 User statuses

- `active` — normal use.
- `restricted` — can finish existing attempts; cannot create campaigns/cheques or top up until restored. Used for abuse review. Withdrawals do not exist in v1.
- `suspended` — cannot use product flows; support route remains available.
- `anonymized` — profile data removed/pseudonymized; financial and audit records retained.

Every status change records actor, reason, timestamp, and an `admin_audit_logs` entry.

---

## 3. Core user journeys

### 3.1 First start

1. User opens the bot with `/start` or a deep link.
2. Bot validates the Telegram user, creates/updates the account, and resolves the locale.
3. Bot parses a bounded start payload (`ref_<opaque>`, `cheque_<opaque>`).
4. Referral is attached only on first registration, never to self, never twice.
5. Mandatory subscription gate is applied if enabled.
6. Greeting and the localized persistent ReplyKeyboard are rendered.

### 3.2 Earn a task

1. User opens **Earn**.
2. Catalogue applies eligibility filters and stable pagination.
3. User opens a task card. The card describes the exact verification method.
4. User performs the action and requests verification, or submits evidence.
5. A task-specific verifier returns a result.
6. The settlement service atomically records completion, reward, fee, referral carry, and notifications.
7. User can continue to the next task, hide the task, or report it.

### 3.3 Advertise

1. Advertiser chooses a task type and target.
2. System resolves the target and checks bot permissions.
3. Advertiser enters instructions, gross cost, budget, filters, retention, and content locale.
4. Preview shows advertiser cost, performer net reward, platform fee, verification mode, capacity, and refund rules.
5. On confirmation, one transaction reserves the full budget in campaign escrow and publishes the campaign/task.
6. Advertiser manages pause/resume/budget/cancel and reviews submissions.

### 3.4 Cheque

1. Creator enters total amount and activation count.
2. System rejects non-divisible combinations.
3. System reserves the full amount in cheque escrow and returns an opaque deep link.
4. A claimant opens the link; one atomic transaction transfers one activation amount.
5. Creator can cancel only the unclaimed remainder.

### 3.5 Top up with Telegram Stars

1. User chooses a Points package.
2. System creates an immutable order and sends an `XTR` invoice.
3. `pre_checkout_query` is validated and answered within Telegram's deadline; it never credits Points.
4. Points are credited only on a valid `successful_payment`, once per charge.
5. A qualifying top-up creates a 24-hour fee-waiver entitlement.
6. Refunds use `refundStarPayment` plus compensating ledger entries.

---

## 4. Navigation and UX requirements

### 4.1 Main menu

Persistent **ReplyKeyboard** with stable action IDs and localized labels:

| Action ID | Russian | English |
|---|---|---|
| `menu.earn` | 💰 Заработать | 💰 Earn |
| `menu.advertise` | 📢 Рекламировать | 📢 Advertise |
| `menu.cheques` | 🧾 Чеки | 🧾 Cheques |
| `menu.account` | 👤 Мой кабинет | 👤 My Account |
| `menu.mandatory_subscriptions` | 🔎 ОП / Проверка подписки | 🔎 Mandatory Subscription |
| `menu.statistics` | 📊 Статистика | 📊 Statistics |
| `menu.useful_links` | 🔗 Полезные ссылки | 🔗 Useful Links |
| `menu.instructions` | 📖 Инструкция | 📖 How to Use |

Optional **Our Projects / Наши проекты** is data-driven and empty by default.

### 4.2 Navigation rules

- ReplyKeyboard labels are localized. A central registry maps every localized label to a stable action ID; handlers never compare translated strings.
- InlineKeyboard is used for contextual actions only.
- Every sub-flow has Back and Cancel. Cancel clears FSM state and releases temporary reservations.
- Stale callbacks return an expired-screen notice and refresh; they never execute an old financial action.
- Prefer editing an existing message over flooding the chat.
- All action buttons are idempotent or protected against duplicate clicks.

### 4.3 Task card actions

Only type-appropriate actions are shown:

- Open channel / group / post / bot / Web App.
- Check subscription or membership.
- I viewed it (early click shows remaining time; settlement only after the delay).
- Send screenshot.
- Task rules.
- Hide task.
- Report task.
- Next task.

A subscription card must never show a view-post action, and vice versa.

---

## 5. Earn module requirements

Requirement IDs are used by `docs/TEST_PLAN.md`.

| ID | Requirement |
|---|---|
| EAR-01 | Catalogue shows only active, eligible, funded tasks with remaining capacity. |
| EAR-02 | Owner cannot see/complete own task. |
| EAR-03 | One-time tasks are unique per `(task_id, user_id)`. |
| EAR-04 | At most one active attempt per user/task under the task policy. |
| EAR-05 | Hidden tasks are excluded until unhidden, subject to a configurable cooldown. |
| EAR-06 | Premium filter uses current Telegram `is_premium`, refreshed from updates. |
| EAR-07 | Country filter uses the user's declared country, never geolocation. |
| EAR-08 | Pagination and ordering are stable; page size is configurable (initial 10). |
| EAR-09 | Internal errors are never shown as raw database/Telegram errors. |
| EAR-10 | Every task type has its own verifier, validation, UI, copy, and tests. |
| EAR-11 | A shared settlement service runs only after a verifier returns a validated result. |
| EAR-12 | Retention tasks hold the reserve; they do not pay immediately. |

### 5.1 Task type matrix

| Type | Verification | Honest description | Automatic only when |
|---|---|---|---|
| `subscribe_channel` | `getChatMember` | Subscription check, not proof of attention | Bot is administrator in the target channel |
| `subscribe_group` | `getChatMember` | Group membership check | Bot has sufficient admin rights; join request ≠ admitted |
| `view_post` | Persistent timer + explicit confirmation | Timed confirmation, not verified reading | Always; timer is server-side |
| `reaction` | Personal `message_reaction` update | Reaction check | Bot admin + `allowed_updates` includes `message_reaction`; otherwise manual |
| `bot_action` | Screenshot/manual by default | Manual review unless the destination bot provides authenticated integration | Documented server-to-server integration |
| `web_app` | Server-validated `initData` | Server-validated Mini App action | Signature, `auth_date`, user, task, nonce, replay all valid |
| `premium_boost` | `getUserChatBoosts` | Actual boost check, separate from Premium eligibility | Bot has required admin rights; otherwise manual |

`with_conditions` is a modifier, not a task type. It can add Premium-only, country, retention, reaction-set, or instruction conditions.

### 5.2 Task-specific rules

**Channel subscription**

- Resolve and store the immutable `chat_id`.
- Require the PR Point bot to be an administrator with sufficient rights before publication.
- Accept `member`, `administrator`, `creator`; accept `restricted` only when `is_member=true`; reject `left`/`kicked`.
- On bot access loss, pause affected campaigns with `pause_reason=bot_lost_admin` and remove tasks from Earn.

**Group subscription**

- Separate UI and verifier from channels.
- A pending join request is not membership; do not award until `getChatMember` confirms admission.
- Handle join-request groups explicitly in copy and state.

**View post**

- Create a persistent attempt with `started_at`, `confirm_after`, `expires_at`, nonce, and reservation.
- Default delay is 10 seconds within the accepted 1–300 second range, configurable per deployment and optionally pinned per task. An out-of-range or non-integer task value is rejected before an attempt is created or funds move.
- Never use `asyncio.sleep()` in a handler as the timer; PostgreSQL `clock_timestamp()` is authoritative for creation, the gate, confirmation, settlement, expiry, and release.
- Confirmation requires an HMAC-authenticated callback bound to the attempt, the authenticated user, the stored nonce, and the issue time, plus an active reservation and `clock_timestamp() >= confirm_after`. A missing `confirm_after` fails closed.
- An early press preserves the attempt and shows the remaining time; expiry releases the reservation exactly once.
- Advertiser UI says "timed confirmation", never "verified view".

**Reaction**

- Advertiser chooses any enabled reaction or a specific set.
- Automatic path requires the bot to be a chat administrator and `message_reaction` in `allowed_updates`.
- Validate chat, message, user, reaction set, and that the reaction was not removed before settlement.
- If personal updates are unavailable, declare screenshot/manual review before funding.

**Bot action**

- Default is screenshot + manual review.
- Auto-verification requires an authenticated integration from the destination bot.
- PR Point cannot read another bot's private chat history.

**Web App**

- Validate Telegram `initData` HMAC, `auth_date`, Telegram user, task, nonce, and replay state on the server.
- Never trust client-submitted `user_id`, `is_completed`, `points`, or result.
- Default `auth_date` maximum age: 5 minutes. Nonce is single-use with a 15-minute TTL.

**Premium Boost**

- `is_premium` is eligibility only; it is not proof of a boost.
- Use `getUserChatBoosts` only with required admin rights.
- Otherwise require screenshot and manual review; declare the mode before start.

**Retention**

- Show the condition and duration before start.
- Retention is configurable from **1 to 30 days** in v1; the same limit is enforced in the UI, domain validation, database constraint, and tests.
- Hold the reserved amount until the retention period ends.
- Re-check via API where supported; otherwise declare manual verification.
- On failure, release the reserve to the campaign (or owner if the campaign is closed). Never create a negative user balance or claw back spent Points.

Phase 5 does not implement the multi-day retention hold. A `view_post` card may display an advertiser-requested retention period, but it is labelled as information only and is not enforced; settlement proceeds after the timed confirmation.

### 5.3 Phase 4 delivered behaviour (subscription tasks)

Phase 4 implements `subscribe_channel` and `subscribe_group` end to end; every other task type remains unavailable and is not shown as a fake catalogue item.

- **Catalogue** — separate Channels and Groups entries, real eligible counts, stable newest-first pagination, page/per-page display, and category-specific empty states. A task with an active attempt stays visible so the user can reach Check. Hidden and completed tasks are excluded. Eligibility is computed from active task/campaign status, target type, remaining capacity, campaign escrow, owner, Premium, country, and prior completion.
- **Card** — target, instructions, performer reward, verification description, retention, country/premium targeting, status, and Start or Check. Viewing a card reserves nothing.
- **Explicit Start** — validates the task/campaign, capacity, escrow, self-task, prior completion, active attempt, Premium, country, and target chat/type; then resolves the target, confirms the bot is an administrator, and checks the user's current membership. Only after these pass does it create the attempt and reserve the gross amount in one transaction.
- **Already subscribed** — `member`, `administrator`, or `creator` means no reward is due for an existing subscription, so Start is refused without a reservation.
- **Verification** — official `getChatMember`. `restricted` requires `is_member=true`. Channel `left`/`kicked` are "not subscribed". For groups, `left` is shown as an unverified/pending join state and never pays until Telegram reports admitted membership.
- **Failures** — 429, network, and 5xx are temporary: the user is asked to retry, the attempt remains open, and nothing is released or paused. Missing chat, bot removed, and confirmed admin loss pause affected campaigns with `pause_reason=bot_lost_admin` and notify the owner. A generic 400/403 is classified by method and message, not assumed to be permission loss.
- **Settlement** — locks the attempt/task/campaign/accounts, re-checks ownership, status, capacity, and reservation, resolves the base-rate/waiver decision at settlement, posts balanced integer entries, creates exactly one completion and one `task_attempt_settlement:{attempt_id}` transaction, updates counters/status, records the 10% referral reward (funded or accrued), and enqueues outbox events. Duplicate confirmation returns the existing completion.
- **Release and expiry** — permanent failure, cancellation, unavailability, or expiry closes the attempt and releases the reservation exactly once to campaign escrow. The worker also expires due attempts. Draining blocks new attempts while outstanding attempts may still settle or release.
- **Access restoration** — `my_chat_member` updates access metadata but never auto-resumes a paused campaign; the owner must act and pass fresh verification.
- **Country and Premium** — only the explicitly stored `users.country_code` and stored `is_premium` attribute are used; geolocation is never inferred.
- **Hide/report** — Hide is idempotent and changes no money/state. Report stores a localized reason with an optional bounded comment, is linked to task/reporter, rejects rapid duplicates, and confirms submission. No full moderation dashboard is added.
- **Rate limits** — Redis fixed windows guard Start, Check/verification, report, hide, and callback traffic. Values are environment-configurable. PostgreSQL remains authoritative and Redis loss fails closed for these entry points.
- **Private targets** — invite links are secrets. Phase 4 neither generates invite links nor exposes their full URLs in buttons or logs.

### 5.4 Phase 5 delivered behaviour (timed view posts)

Phase 5 implements `view_post` end to end for public Telegram posts; every other later task type remains unavailable and is never shown as a fake catalogue item.

- **Catalogue** — Earn gains a separate **View posts** entry with a real eligible count, stable newest-first pagination, and a category-specific empty state. Channels and Groups are unchanged. Only tasks whose campaign target is a public `t.me/<username>/<message_id>` post, with `TIMED_CONFIRMATION` on both campaign and task, can appear. Malformed, invite, `/c/`, fragment-bearing, credential-bearing, non-Telegram, or non-timed targets are excluded and rejected by Start.
- **Card** — title, public post link, instructions, net performer reward, verification description, minimum delay, retention information, Premium/country targeting, status, and the type-specific action. The card explicitly states that Telegram has no reading receipt and that this is a timed confirmation, not verified reading. Opening a card never reserves funds.
- **Explicit Start** — validates task/campaign status, capacity, campaign escrow, owner, prior completion, active attempt, Premium, declared country, publication target, public post URL, and timed-confirmation mode; then creates the attempt and the gross reservation in one transaction. A repeated or concurrent Start returns the existing attempt without a second reserve.
- **Server-side timer** — the attempt persists `started_at`, `confirm_after = clock_timestamp() + delay`, `expires_at`, a unique nonce, and the delay snapshot in `verifier_payload`. The default delay is 10 seconds (`view_post_confirm_delay_seconds`); deployment and task delays must be integers in the 1–300 second range, otherwise Start is rejected before an attempt or reservation exists. PostgreSQL `clock_timestamp()` supplies attempt creation, `confirm_after`, `expires_at`, confirmation, settlement, expiry, and release; no handler sleeps and no client timestamp is trusted.
- **Confirmation** — the dedicated `I Viewed It` callback carries the attempt id, a 16-hex HMAC token, the page, and the issue time. The button's issue time is taken from PostgreSQL when the card is rendered. The token is computed with a server-side `VIEW_CONFIRM_SECRET` over the attempt id, authenticated user id, stored nonce, and issue time, and compared with `hmac.compare_digest()`. The service derives ownership from the authenticated Telegram update, validates attempt ownership, token, callback freshness against the database clock (maximum age 900 seconds, permitted future skew 60 seconds), active status, expiry, reservation, task type, and the server-side `confirm_after` gate. The bot's own freshness check is only an early rejection. A stale, excessively future-dated, modified, or expired callback raises `view_callback_stale` before any settlement or release branch. A missing gate raises `view_gate_missing` and fails closed without completion, reward, fee, referral, or ledger posting. Settlement re-checks the same gate defensively and runs through the Phase 4 atomic settlement path, including waiver-at-settlement, the 10% referral reward, idempotency keys, and balanced integer ledger entries.
- **Missing secret** — view-post Start is rejected and confirmation fails closed when `VIEW_CONFIRM_SECRET` is absent. Production configuration requires a secret of at least 32 characters.
- **Early press** — returns the remaining whole seconds, preserves the attempt and reservation, and never credits or closes anything.
- **Expiry** — `I Viewed It`, Check, and the existing worker route expiry through the shared exactly-once release path. Repeated or reprocessed expiry is harmless; an expired confirmation returns a localized expired result.
- **Hide** — blocked while an active attempt exists (`hide_blocked_active`) so a funded reservation cannot be stranded. Hiding after the attempt closes remains idempotent and moves no money.
- **Next** — no silent auto-start exists. A user must open a card and press Start explicitly.
- **Rate limits** — Start and confirmation use configurable Redis fixed windows and fail closed, like the other Earn entry points.
- **Retention** — advertiser-requested retention is displayed honestly as information and is **not** enforced or held in Phase 5. No multi-day hold, no false claim of verification.
- **Secrets** — only public post URLs are rendered; invite links, `/c/` links, nonces, tokens, and the HMAC secret are never logged or exposed as page content.

### 5.5 Phase 6 delivered behaviour (reaction, bot action, Web App, Premium Boost)

Phase 6 implements the remaining four task types with explicit capability gates and honest fallbacks. Every attempt still follows Start → reserve → verify → settle/release, and every completion/release uses the Phase 4 atomic settlement path.

**Common catalogue and card rules**

- Earn now has separate **Reactions**, **Bot actions**, **Web Apps**, and **Premium boosts** entries with real eligible counts and category-specific empty states.
- Only tasks whose declared verification mode is actually available in this deployment are listed. An automatic task is hidden and rejected by preflight when its capability is missing; it is never silently converted to manual.
- A manual task's card shows the manual-review verification label, a "Send screenshot" action while the attempt is active, and a pending-review notice after evidence is submitted.
- Opening a card still reserves nothing. Start is the only action that creates an attempt and reserves the gross amount.

**Reaction**

- Automatic mode requires `message_reaction` in `TELEGRAM_ALLOWED_UPDATES` and the bot to be an administrator in the target chat. If either is missing, automatic reaction tasks are hidden and Start is rejected with a localized explanation.
- The advertiser may configure "any enabled reaction" or up to eight specific reactions in `verifier_config.allowed_reactions`. Invalid configuration is rejected by preflight and cannot start.
- Only personal `MessageReactionUpdated` events with a real `user` are considered. Anonymous `actor_chat` updates and aggregate `message_reaction_count` updates never settle.
- The service validates target chat, target message (stored id or public post URL), current attempt ownership, and a non-empty `new_reaction` containing an allowed reaction. A removed reaction, an empty update, an unknown reaction, a mismatch, or an event for a settled attempt never credits.
- Duplicate and out-of-order updates are harmless because settlement is idempotent per attempt.
- If personal updates are unavailable, the task must be declared manual before funding; manual mode uses the screenshot review flow.

**Bot action**

- The only delivered verification is screenshot + manual review. No third-party bot token is accepted, no private chat history is read, and opening a link or launching a bot is not treated as proof.
- The performer opens the destination bot, completes the instructions, and uploads one screenshot or document. The submission is stored with `pending_review`; the reservation stays held.
- The campaign owner (or an admin/moderator) approves or rejects. Approval settles once; rejection requires a reason and releases once. Duplicate review actions are idempotent.
- Review buttons remain usable for up to the maximum attempt TTL (24 hours), so an owner is not forced to decide within the short navigation window. An expired attempt is released instead of settled.
- Automatic bot-action verification remains unimplemented because no authenticated destination integration exists in this phase.

**Web App**

- The server validates Telegram `initData` with HMAC-SHA256, compares the hash in constant time, and checks `auth_date` against the PostgreSQL clock (5-minute maximum age, 60-second future skew).
- The service then validates the Telegram user, attempt ownership, task type/mode, task id, stored single-use nonce, nonce issue time, 15-minute TTL, attempt status, expiry, and replay state.
- A valid `initData` proves Telegram identity and payload integrity, not that an arbitrary business action occurred. The recorded verifier result therefore sets `business_action_attested=false`.
- Automatic confirmation requires a live server-side integrator that calls `WebAppService.confirm`. No such endpoint is deployed in this phase, so `WEB_APP_ENABLED` defaults to `false`; automatic Web App tasks are hidden, and only explicitly declared manual Web App tasks are listed.
- Client-supplied `user_id`, `is_completed`, `points`, or task result is never trusted.

**Premium Boost**

- Premium status (`users.is_premium`) is an eligibility filter only. It never proves a boost.
- Automatic mode calls `getUserChatBoosts(chat_id, user_id)` only after the bot's administrator status is confirmed. A positive boost settles; an empty result means "no active boost" and keeps the attempt open for retry.
- Permission, missing-chat, rate-limit, network, server, and unknown API errors are classified and never settle. They do not silently switch the task to manual.
- Manual mode never calls the API; it uses the screenshot review flow.

**Manual evidence and review**

- Evidence is stored as a `task_submissions` row with `pending_review`, the Telegram `file_id`/`file_unique_id`, task/attempt/user ids, timestamp, and an optional bounded caption.
- Only the campaign owner or an admin/moderator can review. The performer cannot approve their own evidence.
- Approval passes the `submission_id` into settlement so the completion is linked to the reviewed evidence. Rejection releases the reservation exactly once with a reason code.
- `needs_resubmission`, automatic escalation/expiry, and a full moderator queue are not implemented in this phase.

**Still out of scope**

- No Phase 7 advertiser wizard, My Campaigns, funding UI, or dashboard.
- No multi-day retention hold.
- No production Mini App completion endpoint.
- No automatic bot-action integration.

---

## 6. Advertise module requirements

| ID | Requirement |
|---|---|
| ADV-01 | Campaign and task are separate entities. |
| ADV-02 | Creation wizard is step-based, cancellable, and supports Back. |
| ADV-03 | Target and bot permissions are validated before any Points are reserved. |
| ADV-04 | The full campaign budget is escrowed in one transaction at final confirmation. |
| ADV-05 | No partial campaign or financial movement remains after a failure. |
| ADV-06 | Preview shows gross advertiser cost, performer net reward, fee, capacity, verification mode, filters, and refund rules. |
| ADV-07 | Fee policy is snapshotted on the campaign and each settlement. |
| ADV-08 | Task type, target, and verifier mode cannot change in place after activity begins. |
| ADV-09 | Pause hides the task from new performers; existing valid attempts follow the defined grace policy. |
| ADV-10 | Resume requires fresh access, target, budget, and policy validation. |
| ADV-11 | Cancel refunds only unused, unreserved escrow; pending reservations remain until resolved, and the campaign stays `draining` until none remain. |
| ADV-12 | Reject releases the reservation exactly once; approve settles exactly once. |
| ADV-13 | My Tasks shows budget, available escrow, reserved, spent, refunded, completions, remaining capacity, pending reviews, and timestamps. |
| ADV-14 | A campaign stops accepting new attempts when capacity/budget is exhausted and enters `draining`; `completed` requires zero outstanding reservations. |
| ADV-15 | `draining` returns to `active` only after an automatic capacity/budget recovery and never after a human pause or cancel. |

### 6.1 Campaign creation wizard

1. Select task type.
2. Enter target.
3. Resolve and validate target.
4. Check bot permissions and verification capability.
5. Enter instructions and content locale.
6. Enter gross cost per completion (1–1,000 Points default).
7. Enter total budget (minimum one completion; maximum 1,000,000 Points default).
8. Select filters (Premium-only, countries, reputation/age if enabled).
9. Select retention/conditions where relevant.
10. Preview exact economics and rules.
11. Confirm.
12. Atomically validate balance, reserve budget, create campaign/task, snapshot fee policy, write audit/outbox.

### 6.2 Budget and commission display

The configured per-completion amount is the advertiser's **gross cost**.

Example for 100 Points:

- advertiser budget decreases by 100;
- performer receives 90;
- `platform_fee_revenue` receives 10;
- referral reward, if eligible, is paid from `marketing_budget` (or accrued in `referral_payable` when unfunded) as a separate ledger transaction.

The UI must show both "Advertiser cost: 100 Points" and "You will receive: 90 Points". Never label gross cost as the performer reward.

### 6.3 Editing restrictions

After activity starts, do not allow in-place changes to:

- task type;
- target resource;
- verifier method.

Price/filter changes must not retroactively change an existing attempt, submission, or retention hold. Snapshot relevant settings on the attempt.

---

## 7. Economy requirements

Canonical formulas and examples are in `docs/ECONOMY.md`.

| ID | Requirement |
|---|---|
| ECO-01 | Points are integer `BIGINT`; no floating point for balances, fees, rewards, or conversion. |
| ECO-02 | All financial movements use one wallet/ledger service. |
| ECO-03 | Every ledger transaction has a unique idempotency key and entries summing to zero. |
| ECO-04 | Ledger entries are immutable; corrections use compensating transactions. |
| ECO-05 | No negative available or escrow balances. |
| ECO-06 | Platform fee = `floor(gross * fee_bps / 10000)`. |
| ECO-07 | Performer reward = `gross - platform_fee`. |
| ECO-08 | Referral reward = configured rate (default 10%) of the settled performer reward, funded from `marketing_budget`; if unfunded, accrued as a non-spendable `referral_payable`, with integer carry. |
| ECO-09 | Campaign escrow, attempt escrow, cheque escrow, refund escrow, marketing budget, and all user balances are never negative. |
| ECO-10 | Campaign/cheque refunds are idempotent and audit-logged. |
| ECO-11 | A referral is never paid from a user balance or an escrow, and never by an unexplained negative treasury balance. |
| ECO-12 | A Stars refund reserves Points before the external call; an unknown outcome is reconciled, never blindly retried. |
| ECO-13 | Fee waiver applies only to eligible settlements inside the entitlement window and is recorded on settlement. |
| ECO-14 | Withdrawals are disabled in v1. |

Initial configurable defaults:

| Parameter | Value |
|---|---:|
| 1 Telegram Star | 10 Points |
| Platform fee | 10% of gross |
| Performer share | 90% of gross (remainder after integer fee) |
| Referral reward | 10% of performer net |
| Gross cost per completion | 1–1,000 Points |
| Campaign budget maximum | 1,000,000 Points |
| Cheque minimum | 10 Points |
| Fee waiver | One paid top-up ≥50 Stars → 24 hours |
| Withdrawals | Disabled |

---

## 8. Cheque requirements

| ID | Requirement |
|---|---|
| CHQ-01 | Personal (1 activation) and multi-activation cheques are supported. |
| CHQ-02 | Total amount must divide exactly by activation count; otherwise reject clearly. |
| CHQ-03 | Full amount is reserved in cheque escrow at creation. |
| CHQ-04 | Code is opaque, generated with `secrets`, and never a sequential ID. |
| CHQ-05 | `expires_at` is mandatory (default 30 days in v1). |
| CHQ-06 | `(cheque_id, user_id)` is unique. |
| CHQ-07 | Creator cannot claim own cheque. |
| CHQ-08 | Atomic transaction with row lock prevents over-claims. |
| CHQ-09 | Claim attempts are rate-limited. |
| CHQ-10 | Duplicate deep links/updates are idempotent. |
| CHQ-11 | Cancel/expiry refunds only unclaimed escrow. |

**Phase 8 status (5 December 2026):** CHQ-01 to CHQ-11 are implemented. The menu offers Create and My Cheques. Creation is a three-step wizard (total, activations, preview/confirm) and funds the full amount at confirmation. The claim path opens a confirmation screen from `/start`; it never credits automatically. Expiry is fixed at 30 days in the v1 UI. The creator sees the deep link and can cancel an active or partially claimed cheque; the unclaimed remainder returns immediately. The creator cannot claim their own cheque. RU/EN copy and catalogs are complete. Live Telegram claim verification was not executed; see `docs/TEST_PLAN.md`.

---

## 9. Account, referrals, and levels requirements

| ID | Requirement |
|---|---|
| ACC-01 | Account shows internal ID, Telegram identity, locale, country, Premium indicator, available/reserved Points, level/progress, completions, campaigns, referral link/count. |
| ACC-02 | Transaction history is paginated and shows type, amount, status, date, and safe reference. |
| ACC-03 | Referral binds only on first valid registration; no self/cycle/rebind. |
| ACC-04 | Referral rewards are created only for settled task completions, never top-ups/cheques/refunds/admin adjustments. |
| ACC-05 | One reward per settlement, with integer carry preserved. |
| ACC-06 | Levels are data-driven: code, threshold, localized description key, benefits, order, active flag. |
| ACC-07 | Level progress is shown; rewards use the ledger service. |
| ACC-08 | Quests/achievements are deferred and must not block launch. |

---

## 10. Telegram Stars requirements

| ID | Requirement |
|---|---|
| STR-01 | Top-ups use `XTR` and one price item. |
| STR-02 | The order/payload is created and stored server-side before invoice send. |
| STR-03 | `pre_checkout_query` is answered within 10 seconds; it never credits Points. |
| STR-04 | Points are credited only on `successful_payment`. |
| STR-05 | `telegram_payment_charge_id` is unique; duplicate updates are no-ops. |
| STR-06 | Every order has `/paysupport` and a support route. |
| STR-07 | Refunds use `refundStarPayment` and compensating ledger entries. |
| STR-08 | A qualifying top-up creates a 24-hour fee waiver; refund policy revokes unused future entitlement only. |
| STR-09 | The product is presented as a Points top-up/digital service, not a donation. |

---

## 11. Mandatory Subscription Check (ОП)

| ID | Requirement |
|---|---|
| OPS-01 | ОП is a standalone feature, not an Earn task and not a reward source. |
| OPS-02 | Owner can add one or more channels/groups as required resources. |
| OPS-03 | Bot permissions are checked before a resource is activated. |
| OPS-04 | Participant sees per-resource status and aggregate result. |
| OPS-05 | A pending join request is not success. |
| OPS-06 | Access loss is detected and surfaced to the owner. |
| OPS-07 | Third-party bot-token input is not implemented until the owner defines the protocol and security model. |

### 11.1 Phase 11 delivered behaviour

- The owner screen is reachable from the persistent menu item `menu.mandatory_subscriptions`. It lists managed chats, their required/optional role and order, and the aggregate owner controls.
- An owner adds a public `@username`, a public `t.me` link, or a numeric chat ID. The bot resolves the chat through `getChat`, verifies the type (channel vs group/supergroup), and requires administrator status through `getBotChatMember` before persisting.
- Private invite links cannot be used as add targets. For an already known private chat, the owner may attach an encrypted invite link; screens show only `https://t.me/+••••••••`.
- Owner actions: add, open, check access, pause/resume one chat, mark required/optional, move up/down, remove from the list, remove the chat, pause/resume the config, and view recent checks. Ownership is enforced in the service layer on every query.
- Participants see a localized resource list with per-resource status, join links for unresolved resources, and a Verify action. Required items gate; optional items are recorded and shown but never block.
- Per-resource outcomes are `pass`, `not_member`, `pending_request`, `bot_not_admin`, `chat_not_found`, `bot_removed`, `rate_limited`, `temporary_failure`, `invalid_request`, and `permanent_failure`. Aggregate outcomes are `pass`, `fail`, `partial`, and `error`.
- A global gate is **disabled by default**. It exists only when an operator sets `MANDATORY_GLOBAL_CONFIG_ID` to an active config owned by a trusted `admin` user and containing at least one required item. No trusted policy means `/start` behaves exactly as before.
- A failed or unavailable gate never shows the main menu and never grants access. Owners and administrators can still reach management screens to repair resources, and unrelated callbacks are not gated.
- Access loss from `my_chat_member` is surfaced to the owner through the durable outbox. Restoration updates metadata but never auto-resumes; a fresh access check and an explicit Resume are required.
- ОП remains separate from Earn: no `task_completions`, no Points, no ledger posting, and no referral or settlement effect.


---

## 12. Auto tasks from channels

| ID | Requirement |
|---|---|
| AUTO-01 | Owner connects a public channel (public username required) where the bot is a member. Selection uses `KeyboardButtonRequestChat` (`chat_is_created=true`, `bot_is_member=true`) and authenticated `ChatShared`. A bot already in the channel may bootstrap without a prior `my_chat_member`. The selected public username is stored as an owner-verified snapshot after confirming the canonical chat id. Membership loss or an observed missing/changed username disables ingestion, pauses affected auto campaigns/tasks, and never auto-resumes; the owner must explicitly re-verify the same canonical chat id and, where applicable, explicitly resume. |
| AUTO-02 | Each new `channel_post` while the source and an active auto campaign are enabled is eligible for exactly one `view_post` task (`per_post_limit=1`) after durable ingestion and worker revalidation. Campaigns activate immediately after owner confirmation/funding; no schedules, intervals, or historical scanning. New task URLs are built only from the owner-verified public username snapshot. |
| AUTO-03 | `(source_chat_id, source_message_id)` is canonical and retained permanently; identities are never recycled and usernames are never used as keys. At most one active auto campaign per source channel is enforced by PostgreSQL; replacing it requires explicit owner action. Old task URL snapshots are never silently rewritten; stale or mismatched URLs are never rendered or accepted by Starts, including after the channel is renamed and re-verified. |
| AUTO-04 | Temporary reservation pressure (`C < M` and `C + A >= M`) does not pause the auto campaign or deactivate the AutoCampaign and never increments `queue_epoch`: new Starts are rejected while every remaining completion slot is reserved, posts defer under queue policy, and capacity reopens when a reservation is released. Permanent exhaustion (`C >= M`) stops new ingestion/task creation, deactivates the AutoCampaign, increments `queue_epoch`, keeps existing reservations settleable, completes only after all active reservations resolve, and refunds the spendable remainder exactly once. Queue size (default 100 non-terminal rows per campaign) and deferral age (default 24h) bound work; at capacity new work is terminal `deferred_queue_full` with a compact tombstone and a rate-limited owner notice. Old-epoch work never processes after resume. |
| AUTO-05 | `edited_channel_post` immediately blocks new Starts for the affected post/task and persists the edit revision; already-started attempts remain eligible under existing verification/expiry/settlement rules. Post deletion/unavailability follows the documented close/pause policy. |
| AUTO-06 | No `getChatHistory`; historical posts use a manual link flow. |
| AUTO-07 | The owner auto-campaign wizard exposes title, total budget, gross cost per completion, the derived maximum completions `floor(B0/G)`, optional campaign expiry, country targeting, and Premium-only, and shows all fields in a preview before confirmation. The wizard has no scheduling, custom text, or retention controls; the manual advertiser wizard is preserved. |

---

## 13. Localization requirements

| ID | Requirement |
|---|---|
| L10N-01 | Russian and English are available from first release; fallback is `ru`. |
| L10N-02 | Resolution order: saved `users.locale` → Telegram `language_code` (first registration) → fallback. |
| L10N-03 | Manual choice always wins and is never overwritten by Telegram changes. |
| L10N-04 | Every UI string, button, validation error, notification, and admin-to-user message is localized. |
| L10N-05 | Advertiser content is not auto-translated; `content_locale` is stored and shown. |
| L10N-06 | Callback data, enum values, logs, and action IDs are language-neutral. |
| L10N-07 | Russian and English plural rules are correct. |
| L10N-08 | CI fails on missing IDs, placeholder mismatch, invalid plurals, unmapped keyboard actions, and hardcoded UI strings. |
| L10N-09 | Switching locale mid-FSM preserves form data and re-renders the current screen. |

---

## 14. Moderation, reports, and support

| ID | Requirement |
|---|---|
| MOD-01 | Manual review stores Telegram `file_id`, `file_unique_id`, task/attempt/user, timestamp, and caption. |
| MOD-02 | Only a valid attempt with an available reservation can create a submission. |
| MOD-03 | Approve settles once; reject releases once; reject requires a reason. |
| MOD-04 | 24-hour review target; reminders and moderator escalation. Never auto-approve solely because time elapsed. |
| MOD-05 | Reports have reason, status, assignee, decision, and audit history. |
| MOD-06 | Support tickets can link to orders, cheques, campaigns, tasks, and decisions. |
| MOD-07 | `/paysupport` is always available for payment issues. |

---

## 15. Admin and statistics requirements

| ID | Requirement |
|---|---|
| ADM-01 | Telegram admin panel is protected by server-side role checks. |
| ADM-02 | Admins can look up users, restrict/suspend/restore, inspect campaigns/tasks, review moderation, inspect ledger, handle payments, edit economy settings, manage links/locales, broadcast with limits, and view audit. |
| ADM-03 | Direct SQL balance editing is forbidden; adjustments use compensating ledger transactions with reason/actor. |
| ADM-04 | Admin audit log is immutable. |
| ADM-05 | Public statistics show explicitly defined periods; no lifetime count presented as active-now. |
| ADM-06 | Admin metrics cover funnel, escrow, ledger reconciliation, Stars, review age, verifier success, Telegram errors, paused campaigns, reports, and outbox health. |

---

## 16. Non-functional requirements

| Area | Requirement |
|---|---|
| Architecture | Modular monolith; one domain layer; bot/worker/API processes; no microservices. |
| Runtime | Python 3.14.x, asyncio, aiogram 3.x. |
| Data | PostgreSQL is the source of truth; Redis is ephemeral only. |
| Reliability | Durable outbox; retries with backoff; idempotent handlers; transactional settlement. |
| Security | Server-side authorization; no secrets in logs; encrypted integration/cheque secrets; rate limits. |
| Performance | No unmeasured capacity promises; load-test before launch. |
| Localization | RU/EN from launch; future locales require no business-logic changes. |
| Observability | Structured logs with stable event codes; metrics; health checks; alerting. |
| Deployment | Docker Compose on one Linux VPS initially; non-root; private DB/Redis network; backups and tested restore. |
| Privacy | Minimum data; published policy; screenshot retention and purge policy. |

---

## 17. Out of scope for v1 (explicit)

- Withdrawals and external currency conversion.
- Direct cash rewards.
- Verified human reading/attention.
- Arbitrary third-party bot history inspection.
- Covert fingerprinting or geolocation.
- Microservices/Kubernetes/multi-region.
- Full public website or web admin console.
- Generic third-party bot-token input in ОП.
- Quest/achievement launch dependency.

---

## 18. Acceptance summary

Phase 0 acceptance was documentation-only:

1. Repository inspection is recorded and confirms no implementation code exists.
2. The canonical specification has been read in full.
3. Current Telegram Bot API and aiogram capabilities are verified against official sources.
4. Exact dependency versions are pinned after an actual install/import/live connectivity test.
5. `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/ECONOMY.md`, `docs/STATE_FLOWS.md`, `docs/TELEGRAM_LIMITATIONS.md`, `docs/LOCALIZATION.md`, `docs/SECURITY.md`, `docs/TEST_PLAN.md`, `docs/DECISIONS.md`, and `PROGRESS.md` exist.
6. ERD and sequence diagrams exist for every task type, campaign funding/settlement, cheque claim, Stars purchase, and locale selection.
7. Risks and open owner decisions are listed with safe defaults.
8. Ledger conservation and all status transitions are documented and reviewed.
9. No business code had been written at the Phase 0 gate; Phase 1–3 now add infrastructure, ledger, and registration/menu/profile code.
10. Work stops for owner review.

---

## 19. Glossary

| Term | Meaning |
|---|---|
| Points / Поинты | Internal non-withdrawable currency |
| Gross cost | Advertiser's cost per accepted completion |
| Net reward | Performer's share after platform fee |
| Escrow | Reserved Points held for a campaign, attempt, or cheque |
| Settlement | Final atomic completion accounting |
| Verification mode | How a task result is established |
| Retention | Requirement to keep a subscription/reaction for N days |
| ОП | Mandatory Subscription Check |
| Outbox | Durable notification queue written in the same transaction as domain changes |
| Fee waiver | Temporary zero-fee entitlement after a qualifying top-up |
