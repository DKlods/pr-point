# PR Point — Product & Technical Specification

**Document:** PR Point Product Requirements, Software Architecture and Delivery Plan  
**Version:** 1.1 (final baseline for implementation)  
**Date:** 18 November 2026  
**Status:** Approved baseline for Phase 0; implementation starts from an empty repository  
**Primary technical language:** English  
**Initial product locales:** Russian (`ru`) and English (`en`)  
**Primary runtime:** Python 3.14 + aiogram 3.x  

> This document is the canonical source of truth for PR Point implementation. It consolidates the owner's observed PR GRAM workflows, the supplied project discussion, the approved product direction, and technical verification. It does not claim that code, database schema, or infrastructure already exist.

---

## Document control

### Requirement labels

- **MUST** — required for the first public release unless explicitly marked as a later phase.
- **SHOULD** — recommended; may be deferred with a recorded reason.
- **MAY** — optional extension.
- **Telegram constraint** — behavior limited by Telegram Bot API permissions or available updates.
- **Owner decision** — business value that must not be silently changed by an implementation agent.
- **Open decision** — a point for which the source material does not provide an exact value. The agent must propose a safe default and record it; it must not invent a fact.

### Source hierarchy

When requirements conflict, use this order:

1. Explicit decisions in this specification.
2. Owner's observed workflows and statements in the supplied PR Point project discussion.
3. Current official Telegram and framework documentation.
4. Implementation agent's engineering judgment, recorded in `docs/DECISIONS.md`.

Do not silently replace user-visible flows with a different product concept. Improvements are welcome when they preserve the observed workflow and are recorded as an explicit decision.

---

## Table of contents

- [1. Executive decision](#1-executive-decision)
- [2. Product concept and scope](#2-product-concept-and-scope)
- [3. Reference UX and required navigation](#3-reference-ux-and-required-navigation)
- [4. Users, roles, onboarding, and preferences](#4-users-roles-onboarding-and-preferences)
- [5. Earn: task catalogue and task-specific verification](#5-earn-task-catalogue-and-task-specific-verification)
- [6. Advertise: campaigns, creation, and management](#6-advertise-campaigns-creation-and-management)
- [7. Points economy and ledger](#7-points-economy-and-ledger)
- [8. Cheques](#8-cheques)
- [9. My Account, referrals, levels, and quests](#9-my-account-referrals-levels-and-quests)
- [10. Telegram Stars top-ups](#10-telegram-stars-top-ups)
- [11. Mandatory Subscription Check](#11-mandatory-subscription-check-оп)
- [12. Auto tasks from channels](#12-auto-tasks-from-channels)
- [13. Internationalization and localization](#13-internationalization-and-localization-mandatory-from-v1)
- [14. Architecture and technology stack](#14-architecture-and-technology-stack)
- [15. Data model and database invariants](#15-data-model-and-database-invariants)
- [16. Moderation, reports, and support](#16-moderation-reports-and-support)
- [17. Admin tools and statistics](#17-admin-tools-and-statistics)
- [18. Security, anti-fraud, reliability](#18-security-anti-fraud-reliability)
- [19. Deployment and operations](#19-deployment-and-operations)
- [20. Testing and quality gates](#20-testing-and-quality-gates)
- [21. Implementation roadmap](#21-implementation-roadmap)
- [22. Owner decisions and open items](#22-owner-decisions-and-open-items)
- [23. Official technical references](#23-official-technical-references)
- [24. Final acceptance statement](#24-final-acceptance-statement)

---

# 1. Executive decision

PR Point will be built as a **Python modular monolith**, with one shared domain model and separate runtime processes where useful (`bot`, `worker`, `web/api`). The first release will not use microservices and will not be written in Rust.

### Approved baseline

| Area | Decision |
|---|---|
| Product | Telegram mutual-promotion marketplace named PR Point |
| Internal currency | Points / Поинты |
| Withdrawals | Not supported |
| Primary language | Python 3.14.x |
| Telegram framework | Latest stable aiogram 3.x compatible with the locked runtime |
| Database | PostgreSQL |
| ORM and migrations | SQLAlchemy 2.x + Alembic |
| PostgreSQL driver | asyncpg, subject to compatibility testing in the lockfile |
| Cache / ephemeral coordination | Redis |
| API for Web Apps / integrations | FastAPI, introduced with the corresponding feature phase |
| Localization | aiogram I18n + gettext/Babel; `ru` and `en` from the first release |
| Bot navigation | Persistent ReplyKeyboard for the main menu; InlineKeyboard for contextual navigation/actions |
| Architecture | Modular monolith; shared codebase, independently runnable bot and worker processes |
| Deployment | Docker Compose on a Linux VPS for initial production |
| Durable financial state | PostgreSQL double-entry ledger; Redis is never the source of truth for money |

### Why Python instead of Rust

Rust is a strong systems language and has advantages in CPU-intensive workloads, memory usage, and compile-time guarantees. Those benefits do not justify choosing it for this first version:

- PR Point is mostly I/O-bound: Telegram API calls, PostgreSQL queries, Redis, payment updates, and user-driven workflows.
- Python `asyncio` and aiogram are a direct fit for that workload.
- aiogram provides mature routing, FSM, middlewares, generated Telegram API methods, and built-in localization support.
- The current aiogram documentation advertises Bot API 10.4 support, while the current teloxide 0.17.0 documentation advertises Bot API 9.1. Rust can call newer API methods through lower-level HTTP requests, but that adds integration work that is avoidable here.
- Python is faster to iterate on with the intended AI-assisted development workflow and easier for the owner to inspect and maintain.

**Rust is not banned.** It may be considered later for a specific CPU-heavy component only after profiling demonstrates a real bottleneck and a narrow service boundary is defined. Do not rewrite the bot pre-emptively and do not introduce Rust microservices in v1.

### Performance principle

Do not promise a user capacity based on the language name. Capacity must be established through load tests and measured against Telegram limits, database latency, pool saturation, worker throughput, and error rates. Start with a well-structured asynchronous Python service; scale horizontally only where measurements justify it.

---

# 2. Product concept and scope

## 2.1 What PR Point is

PR Point is a Telegram platform for mutual promotion. Users can both:

- **Performers:** complete promotion tasks created by other users and earn Points.
- **Advertisers:** spend Points to promote their own Telegram channels, groups, posts, bots, and supported Web App actions.

One person can be both performer and advertiser using one account.

The product should reproduce the useful interaction patterns observed in PR GRAM while using its own name, visual identity, copy, implementation, and economic rules. PR GRAM is a UX and functional reference, not a source of code or proprietary assets.

## 2.2 Core user journey

1. A user opens the bot using `/start`.
2. The bot creates or updates the user's account, resolves referral/deep-link data, and selects a locale.
3. The user opens **Earn** and sees available, eligible tasks.
4. The user selects a task and follows its task-specific flow.
5. The task is verified automatically when Telegram supports reliable verification, otherwise it is submitted for manual review.
6. On successful settlement, the performer receives Points and the platform fee/referral accounting is recorded atomically.
7. The performer may create an advertising campaign or a cheque with the earned Points.
8. Users can top up Points through Telegram Stars.

## 2.3 Included product modules

- `/start`, user registration, language selection, referral deep links.
- Main menu and contextual navigation.
- Earn tasks and filters.
- Advertise: campaign creation and campaign management.
- My Tasks: campaign list, edit, pause, resume, delete, pending submissions.
- Cheques: personal and multi-activation cheques.
- My Account: balance, level, history, referrals, settings.
- Telegram Stars top-ups and payment support.
- Mandatory Subscription Check (ОП) as a separate feature.
- Auto tasks from new channel posts.
- Reaction, bot action, Web App, Premium Boost workflows.
- Reports, disputes, moderation, support, admin tools.
- Public, user, and admin statistics.
- Russian and English localization from launch.
- Terms, privacy policy, rules, help, news channel, support links, and optional project/bot directory.

## 2.4 Out of scope for v1

- Withdrawal or conversion of Points into fiat, cryptocurrency, or another external asset.
- Direct cash rewards to performers.
- Guaranteeing that a user actually reads a post or pays attention to its contents.
- Automatically inspecting the private chat history of an unrelated third-party bot.
- Collecting covert device fingerprints, IP addresses, or precise geolocation from a Telegram bot.
- Microservices, Kubernetes, multi-region deployment, or premature Rust components.
- A full public website or separate web admin dashboard. The architecture should leave room for them, but the first control plane can be Telegram-based.

---

# 3. Reference UX and required navigation

The owner demonstrated the PR GRAM bot through its Telegram interface. The observed interaction principles that PR Point should preserve are:

- A persistent **ReplyKeyboard** at the bottom of the chat, not an InlineKeyboard pretending to be the main menu.
- Contextual InlineKeyboard buttons within task cards, forms, lists, and management screens.
- The user is greeted by their Telegram first name where available.
- Task categories are visibly separated. A channel subscription must never open the group-join workflow, and a view task must never be handled as a subscription.
- The user can move to the target, return to the bot, verify or submit evidence, move to the next item, hide a task, or report a task.
- Campaign creators can manage tasks after publication, see their status and spend, and review screenshots.
- Forms should be short, step-based, cancellable, and resumable where safe.
- The bot should edit an existing message where practical instead of flooding the chat with duplicate menus.

## 3.1 Main menu

The main menu must expose these product sections. The exact row layout may be tuned after testing Telegram screen sizes, but the labels and actions must remain clear.

| Stable action ID | Russian label (`ru`) | English label (`en`) |
|---|---|---|
| `menu.earn` | 💰 Заработать | 💰 Earn |
| `menu.advertise` | 📢 Рекламировать | 📢 Advertise |
| `menu.cheques` | 🧾 Чеки | 🧾 Cheques |
| `menu.account` | 👤 Мой кабинет | 👤 My Account |
| `menu.mandatory_subscriptions` | 🔎 ОП / Проверка подписки | 🔎 Mandatory Subscription |
| `menu.statistics` | 📊 Статистика | 📊 Statistics |
| `menu.useful_links` | 🔗 Полезные ссылки | 🔗 Useful Links |
| `menu.instructions` | 📖 Инструкция | 📖 How to Use |

An optional **Our Projects / Наши проекты** page may show configured partner bots or project statistics. It should be data-driven and must not require code changes for each link.

## 3.2 Navigation rules

- Every sub-flow must have consistent `Back` and `Cancel` behavior.
- `Cancel` clears the current FSM state and releases any temporary reservation created by that flow.
- A stale callback must not execute an old financial operation. It should return an expired-screen message and refresh the screen.
- Callback payloads contain stable action/entity identifiers, never translated UI labels or trusted financial amounts.
- ReplyKeyboard labels are localized; because ReplyKeyboard sends text, map labels centrally to stable action IDs. Never scatter string comparisons for translated button labels throughout handlers.
- All action buttons must be idempotent or protected against duplicate clicks.

---

# 4. Users, roles, onboarding, and preferences

## 4.1 Roles

- **User:** one account can perform tasks and create campaigns.
- **Advertiser:** a user acting as the owner of one or more campaigns.
- **Moderator:** reviews assigned reports/submissions and moderates content. No direct financial balance editing by default.
- **Administrator:** manages users, campaigns, economy settings, payments, moderation, support, and project configuration.
- **System worker:** performs scheduled, payment, and notification jobs. It is not a Telegram user role.

Role checks must be server-side. Never trust callback data to determine whether a user is an administrator or campaign owner.

## 4.2 `/start` registration

On `/start`:

1. Validate the Telegram user object exists.
2. Create the user if absent; otherwise update safe profile fields (`username`, name, `language_code`, Premium flag if supplied, and `last_seen_at`).
3. Parse a bounded and validated deep-link start payload. Support at least `ref_<opaque_code>` and `cheque_<opaque_code>`; add other namespaces only when a feature needs them.
4. Attach a referral only on first registration and only if valid, not self-referral, and not already set.
5. Resolve preferred locale using the locale rules in Section 13.
6. Check global mandatory subscription rules if enabled.
7. Render the greeting and localized main ReplyKeyboard.

Do not expose numeric Telegram IDs inside bearer-style referral codes. Use opaque random public codes mapped to internal records. Telegram start parameters have length constraints; validate against the official Bot API documentation.

## 4.3 Country and Premium fields

- `is_premium` is an eligibility attribute, not proof of a Boost.
- Telegram Bot API does not give the bot a trustworthy country/precise geolocation for a normal user. Country is a **user-declared preference** selected in the profile.
- Store country as ISO 3166-1 alpha-2, with the selection timestamp and optional cooldown metadata.
- The interface must say “selected country” rather than imply GPS verification.
- Country changes may be rate-limited to reduce abuse of country targeting.

## 4.4 Account status

Recommended statuses: `active`, `restricted`, `suspended`, `deleted/anonymized` (if privacy workflow requires it). Every ban/restriction must have a reason, actor, timestamp, and audit entry.

---

# 5. Earn: task catalogue and task-specific verification

This is the core of PR Point. Each task type MUST have a separate verifier/strategy, separate input validation, separate UI, and separate tests. A shared settlement service may be used only after a verifier returns a validated result.

## 5.1 Task catalogue

| Type code | Russian display | English display | Verification method |
|---|---|---|---|
| `subscribe_channel` | Подписка на канал | Subscribe to Channel | `getChatMember`, with required bot admin access |
| `subscribe_group` | Вступление в группу | Join Group | `getChatMember`, with required bot admin access |
| `view_post` | Просмотр публикации | View a Post | Timer and explicit confirmation; not proof of actual reading |
| `reaction` | Реакция на публикацию | React to a Post | `message_reaction` event when technically available; otherwise screenshot review |
| `bot_action` | Действие в боте | Complete a Bot Action | Owner's API integration if available; otherwise screenshot/manual review |
| `web_app` | Задание в Web App | Web App Task | Validated Telegram Mini App `initData` plus server-side action verification, or manual fallback if specified |
| `premium_boost` | Буст канала | Boost a Channel | `getUserChatBoosts` when permissions allow; otherwise screenshot/manual review |

`with_conditions` is NOT a task type. It is a modifier/condition set attached to a supported task type (for example Premium-only, selected countries, retain subscription for N days, allowed reaction types, or a specific instruction).

## 5.2 Common task eligibility rules

Show a task only if all applicable checks pass:

- Task/campaign is active and not expired or under moderation hold.
- Budget is available and the task has remaining capacity.
- The performer is not the campaign owner.
- The performer has not already completed the task.
- The performer does not have another incompatible pending attempt/submission.
- The performer has not hidden the task.
- Premium filter matches current Telegram user data.
- Selected-country filter matches the user's saved country (if the task has one).
- Any age/reputation restriction is explicitly documented, configurable, and disclosed.

Use stable ordering and pagination. The initial page size may be 10 tasks and must be configurable. Never expose internal database errors in the user interface.

## 5.3 Channel subscription — `subscribe_channel`

### Advertiser setup

1. Ask for a public channel username/link or a supported private channel invite reference.
2. Resolve and validate the target chat and store its immutable `chat_id`.
3. Verify that the PR Point bot itself is an administrator in the target channel with sufficient rights.
4. If the bot lacks the required role/rights, block publication and display instructions to add it as an administrator.
5. Validate the target can be checked before accepting Points or publishing a campaign.

### Performer flow

1. Display task card with target, reward, campaign rules, optional retention period, and any filters.
2. `Open Channel` sends the user to the target.
3. User returns and presses `Check Subscription`.
4. Bot calls Telegram `getChatMember(chat_id, user_id)`.
5. Accept membership statuses that actually indicate membership (`member`, `administrator`, `creator`; handle `restricted` only when `is_member=true`). Reject `left` and `kicked`.
6. On success, use the common atomic settlement flow. On non-membership, explain how to complete the task.

### Permissions and failure handling

Telegram guarantees reliable `getChatMember` results for other users when the bot is an administrator in the chat. Do not silently fall back to a screenshot for subscription tasks if the expected setup is a verifiable bot-admin workflow.

Listen to `my_chat_member` and handle permission errors. If the bot loses necessary access:

- Pause affected campaigns/tasks with `pause_reason=bot_lost_admin`.
- Remove those tasks from Earn listings.
- Notify the owner.
- Keep unused budget reserved until the owner cancels or resumes the campaign.
- Provide `Check Access`; resume only after a fresh successful permission check and an explicit owner action.

## 5.4 Group join — `subscribe_group`

This is a separate type, not a channel task alias.

- Use group/supergroup-specific validation and copy.
- Verify bot membership/administrator permissions in the target group before publication.
- The performer opens the group, joins, returns, and presses `Check Membership`.
- Use `getChatMember` to validate actual membership.
- If the group uses join requests, submitting a request is NOT the same as being admitted. Do not award Points until Telegram confirms that the user is an actual member. A pending join request remains pending or the user is told to return after approval.
- Handle bot permission loss using the same pause mechanism but retain a group-specific reason/context.

## 5.5 View post — `view_post`

Telegram does not expose a trustworthy signal that a human actually read a public channel post. The task is a timed interaction, not a verified reading receipt.

Flow:

1. Performer opens a task and clicks `Open Post`.
2. Create a persistent `task_attempt` with `started_at`, `expires_at`, unique nonce, and reserved task cost.
3. The confirmation action becomes eligible after a configurable minimum delay (initial default: 10 seconds).
4. On `I Viewed It`, server checks attempt ownership, nonce, timestamp, expiry, active task, and reservation.
5. If valid, settle the attempt.
6. If too early, show remaining time; if expired, release reservation and close attempt.

Do not use a handler-blocking `asyncio.sleep(10)`. Store time in PostgreSQL; Redis may cache ephemeral state but cannot be the sole source of truth. Advertiser UI must identify the method as “timed confirmation”, never “verified view”.

## 5.6 Reaction — `reaction`

Reaction tasks may allow:
- any reaction from the enabled set; or
- one or more specific reactions chosen by the advertiser.

Preferred automatic workflow:

1. Advertiser selects a target post and allowed reaction(s).
2. Backend checks whether Telegram can deliver the personal `message_reaction` update for the target chat and this bot.
3. The bot must have the required administrator permissions and request the relevant update type in `allowed_updates`.
4. On the matching event, validate target chat/message, user, required reaction, current attempt, and that the reaction has not been removed before settlement.
5. Settle once, using a unique idempotency key.

Fallback workflow:

- If personal reaction updates are unavailable for that target, clearly declare manual screenshot verification before the advertiser funds the task.
- Performer sends a screenshot; create `task_submission(status=pending_review)`.
- Campaign owner reviews it, with moderator escalation and mandatory rejection reason.

Do not assume aggregate/anonymous reaction-count updates identify the user. Do not promise automation if the Bot API setup has not been tested.

## 5.7 Bot action — `bot_action`

Examples include starting a third-party bot, pressing a named button, completing a captcha, or carrying out an owner-defined action.

- Advertiser provides a destination and precise instructions.
- Default verification is screenshot + manual review.
- Automatic verification is permitted only if the destination bot owner provides a documented, authenticated server-to-server integration/callback.
- PR Point cannot read arbitrary private chat history or infer that a user completed an action in another bot without cooperation from that bot.
- Store the integration's key encrypted, limit its scope, mask it in the admin UI, and never log it.

## 5.8 Web App — `web_app`

- Advertiser supplies a valid Telegram Mini App URL and conditions.
- The performer opens the Web App, where Telegram provides `initData`.
- Backend validates the official `initData` signature and `auth_date`, rejects stale payloads, checks the Telegram user, task ID, nonce, and replay state.
- Never trust a client-submitted `user_id`, `is_completed`, `points`, or task result without server validation.
- Where an external Mini App cannot send a trusted completion callback, use the explicitly declared manual review flow.

## 5.9 Premium Boost — `premium_boost`

Separate two concepts:

- `is_premium`: whether a user has Telegram Premium and is eligible for the task.
- actual boost status: whether this user has boosted the target channel.

A Premium subscription alone is not proof of a Boost. Use `getUserChatBoosts(chat_id, user_id)` only when the bot has required target-chat administrator permissions. If a reliable API check is unavailable, require a screenshot and manual review. Display the actual verification mode before the user starts.

## 5.10 Retention conditions

For tasks requiring the performer to stay subscribed or keep a reaction for N days:

- Show the condition and duration before the performer starts.
- Do not pay the final reward immediately if retention is mandatory.
- Hold the attempt's reserved amount in a pending state until the retention period expires.
- Re-check membership/reaction where the API supports it.
- If the condition remains satisfied, settle; otherwise release the reserved amount back to the campaign.
- Do not retroactively take back Points already spent by a user. A configurable retention flow should hold settlement rather than create negative balances.
- If a condition cannot be technically checked at the end of the period, it must be described as manual or unsupported, not promised as automatic.

## 5.11 Task card actions

Depending on type, cards may show:
- Open target / Open post / Open bot / Open Web App.
- Check subscription / Check membership.
- I viewed it (after timer gate).
- Send screenshot.
- Task rules.
- Hide task.
- Report task.
- Next task.

All actions must be type-specific and localized. Never show `Check Subscription` for a view-post task.

---

# 6. Advertise: campaigns, creation, and management

## 6.1 Campaign model

Separate the advertiser's **campaign** (budget, targeting, owner, billing rules) from the executable **task**. A manual campaign usually creates one task; an auto campaign may generate one task per new post.

A campaign contains:
- owner;
- target type/resource and verification mode;
- budget and per-completion gross cost;
- targeting filters;
- retention conditions;
- campaign status and pause reason;
- notification preferences;
- creation/update/expiry timestamps.

A task contains:
- campaign ID;
- specific target resource and message/post ID when applicable;
- task type;
- user-facing instructions and their source locale;
- verifier metadata;
- task status and completion cap.

## 6.2 Advertise menu

- Create Task / Create Campaign
- My Tasks / My Campaigns
- Pending Reviews
- Campaign Statistics
- Auto Tasks (where enabled)

## 6.3 Creation wizard

Use an FSM wizard with a clear progress indicator and `Back`/`Cancel`.

1. Select task type.
2. Enter target link/resource.
3. Resolve and validate the target.
4. Check bot permissions and determine whether automatic/manual verification is supported.
5. Enter advertiser instructions (with a declared content locale).
6. Choose gross advertiser cost per accepted completion (initial allowed range 1–1,000 Points).
7. Enter total budget (initial maximum 1,000,000 Points; minimum must cover at least one completion).
8. Choose optional filters: Premium-only, selected countries, optional reputation/age constraints if enabled.
9. Choose retention period/extra conditions where relevant.
10. Preview the exact user reward, platform fee, advertiser cost, maximum completions, verification mode, filters, and refund rules.
11. Confirm publication.
12. In one PostgreSQL transaction: validate balance, reserve full campaign budget, create campaign/task, save immutable fee policy snapshot and audit/outbox events.

No Points are reserved before final confirmation. If any operation fails, no partial campaign or financial movement remains.

## 6.4 Budget and commission display

The v1 economic model treats the configured per-completion amount as the advertiser's **gross cost**. The performer receives 90% by default; the platform fee is the remainder.

Example with a 100 Point gross cost:
- advertiser's budget decreases by 100 Points;
- performer receives 90 Points;
- platform treasury receives 10 Points;
- referral reward (if eligible) is calculated separately from platform treasury.

The preview must show both `Advertiser cost: 100 Points` and `You will receive: 90 Points`. Do not label the gross amount simply as the performer reward.

## 6.5 My Tasks / Campaign management

Each row/card displays:
- task type and target;
- active/paused/completed/rejected state and pause reason;
- total campaign budget, available campaign escrow, pending attempt reservations, spent amount, refunded amount;
- confirmed completions and remaining capacity;
- pending manual reviews;
- gross cost, performer net reward, and fee policy;
- created/updated/expiry time.

Owner actions:
- Pause;
- Resume after validation;
- Increase budget;
- View pending submissions;
- Edit allowed fields;
- Enable/disable notifications;
- View statistics;
- Cancel/delete with refund preview.

Do not permit changing task type, target resource, or verifier method in-place after activity begins. Use a new campaign or a controlled admin-reviewed revision. Changes to price/filters must not retroactively change an already-started attempt or pending submission. Snapshot relevant settings on attempt creation.

## 6.6 Pause, resume, cancellation, and refunds

- Pause: hide task from new performers; existing valid attempts may finish according to a defined grace policy.
- Resume: only if access, target, budget, and policy validations pass.
- Campaign cancellation: stop new attempts and return unused campaign escrow.
- Pending manual submissions and pending retention settlements remain reserved until approved/rejected/expired according to configured deadlines.
- When a submission is rejected, its reservation is released back to campaign escrow.
- When a submission is approved, the reservation is settled to performer and platform accounts.
- On expiry, unfinished attempts are closed and their reservations released.
- Refund/return is idempotent and audit-logged.

---

# 7. Points economy and ledger

## 7.1 Initial owner-provided values

These are configurable defaults, not constants embedded in code.

| Parameter | Initial value | Notes |
|---|---:|---|
| Top-up conversion | 1 Telegram Star = 10 Points | Product price packs and rate configurable |
| Platform fee | 10% of gross completion cost | Waiver may reduce it to zero for eligible settlements |
| Performer share | 90% of gross completion cost | Integer Points; exact rounding rule below |
| Referral reward | 10% of performer's settled net reward | Paid from platform treasury, not minted from advertiser budget |
| Minimum/maximum gross cost per completion | 1–1,000 Points | Admin-configurable |
| Maximum campaign budget | 1,000,000 Points | Admin-configurable |
| Minimum cheque amount | 10 Points | Admin-configurable |
| Commission waiver | Successful single top-up of at least 50 Stars grants 24 hours without campaign fee | Configurable and auditable |
| Withdrawals | Disabled | Must not be implemented in v1 |

The source discussion suggests that Premium-related referral rewards may differ from regular referrals, but exact amounts/conditions were not provided. V1 defaults to the same 10% rate for all referrals. Keep separate configurable standard/Premium rates and eligibility fields so the owner can set different values later without a schema redesign.

## 7.2 Integer-only arithmetic

- Points are stored as integer `BIGINT` values.
- Never use `float` for balances, fees, rewards, or payment conversion.
- For gross cost `G` and fee rate `r` basis points:
  - `platform_fee = floor(G * r / 10000)`
  - `performer_reward = G - platform_fee`
- This ensures `performer_reward + platform_fee == G` and a positive performer payout for every positive gross amount.
- With a 10% fee and small gross amounts below 10 Points, the rounded fee is zero; this is the explicit v1 rounding rule. Do not silently round the fee up and accidentally reduce a 1-Point task reward to zero.

## 7.3 Referral carry

Referral reward is calculated as a percentage of the settled performer reward and funded from platform treasury. Because Points are integers, store a fractional remainder numerator (for example, basis-point units) per referrer or per referred user. Accumulate the remainder and credit whole Points when it reaches the threshold. This avoids silently dropping fractional rewards on small tasks. Do not use floating point.

Referral rewards are not created for:
- Stars top-ups;
- cheque claims;
- refunds;
- manual admin balance adjustments;
- unsettled/retention-pending task attempts.

## 7.4 Wallet accounts and double-entry ledger

Use wallet accounts such as:
- user available Points;
- campaign escrow;
- attempt/submission escrow;
- cheque escrow;
- platform treasury;
- optional payment-clearing account for accounting reconciliation.

Every financial transaction has a set of signed ledger entries whose sum is exactly zero. All entries are immutable; corrections use compensating transactions, not editing old entries.

Example flows:

**Campaign funding (1,000 Points):**
- user available: -1,000;
- campaign escrow: +1,000.

**Reserve one attempt (100 Points):**
- campaign available escrow: -100;
- attempt escrow: +100.

**Settle (default 100 gross):**
- attempt escrow: -100;
- performer available: +90;
- platform treasury: +10.

**Cheque creation (500 Points):**
- user available: -500;
- cheque escrow: +500.

**Cheque claim (100 Points):**
- cheque escrow: -100;
- claimant available: +100.

**Campaign cancellation:**
- remaining campaign escrow: negative;
- owner available: positive by exactly the same amount.

## 7.5 Atomicity and idempotency

Every financial operation MUST:
1. Have a unique idempotency key derived from the domain event.
2. Start a database transaction.
3. Lock relevant rows (`SELECT ... FOR UPDATE`) or use conditional atomic updates.
4. Re-check ownership, status, budget, and available balance inside the transaction.
5. Insert a ledger transaction and balanced entries.
6. Update the associated task/campaign/cheque/payment status.
7. Insert required notification/outbox events in the same transaction.
8. Commit once.
9. Send Telegram notifications after commit through the outbox worker.

Duplicate Telegram updates, callbacks, worker retries, or simultaneous requests must never create duplicate credits or exceed a campaign/cheque limit.

---

# 8. Cheques

Cheques are internal Points transfers/gifts. The creator funds them at creation time; activation does not deduct from the creator again.

## 8.1 Types

- Personal cheque: one activation.
- Multi-cheque: more than one activation; total amount is divided among the permitted activations.

V1 requires the total amount to be exactly divisible by activation count. Reject non-divisible combinations with a clear message instead of losing the remainder. A future version may distribute remainders explicitly if desired.

## 8.2 Creation flow

1. `Cheques` → `Create Cheque`.
2. Enter total amount (minimum default 10 Points).
3. Enter number of activations (1=personal, more than 1=multi).
4. Validate exact divisibility and sufficient available balance.
5. Show amount per activation, total amount, activation count, expiry date, and cancellation rules.
6. Generate an opaque cryptographically random code using Python `secrets`.
7. Store only a safe lookup representation/hash where practical; never use sequential IDs as bearer secrets.
8. In one transaction, reserve Points in cheque escrow and create cheque.
9. Generate Telegram deep link using the configured bot username and `start=cheque_<opaque_code>`.

## 8.3 Claim flow

Validate:
- cheque exists and is active/partially claimed;
- cheque has not expired;
- activation limit not reached;
- claimant is not the creator;
- claimant has not already claimed it;
- claimant is allowed by any configured safety restriction.

Perform an atomic transaction with row lock/conditional update:
- insert unique `(cheque_id, user_id)` claim;
- transfer one activation amount from cheque escrow to claimant available account;
- increment claim count;
- transition to `partially_claimed` or `fully_claimed`;
- insert ledger and outbox records.

## 8.4 Cheque management

`My Cheques` displays creator's cheques, link, amount, activation progress, expiry, status, and remaining escrow. The creator may cancel an unused/partially used cheque. Only the unclaimed reserved amount is refundable. All refund and expiry operations are idempotent.

## 8.5 Required anti-abuse

- Expiry timestamp (`expires_at`) with a configurable default.
- Rate limit claim attempts per user and cheque/IP-independent Telegram identity.
- Unique claim per user/cheque.
- Atomic limit enforcement under concurrent claims.
- Self-claim prohibition.
- Opaque random code and safe logging (never log the full bearer code).
- Duplicate deep-link update handling.

---

# 9. My Account, referrals, levels, and quests

## 9.1 My Account

Show:
- internal PR Point user ID;
- Telegram username/name where available;
- saved locale and language switch;
- selected country;
- Premium indicator when Telegram provides it;
- available and reserved Points;
- current level and progress;
- completed task count;
- campaigns created;
- referral link and referral count.

Actions:
- Top Up Points;
- Transaction History;
- My Referrals;
- My Tasks;
- Levels & Benefits;
- Language;
- Country;
- Privacy/Support.

## 9.2 Transaction history

Paginated view of task earnings, campaign funding, task settlement, fee, referral bonus, cheque creation/claim/refund, Stars top-up/refund, admin adjustment, and campaign refund. Show date, amount, status, type, and human-readable reference. Never expose secrets or internal notes.

## 9.3 Referral program

- Generate `?start=ref_<opaque_code>`.
- Bind a referral only on a user's first valid registration.
- No self-referrals, cycles, rebinding, or duplicate reward per completion.
- Award only after the referred user's task settlement is final (including retention period if applicable).
- No reward for top-ups, cheque claims, refunds, or admin adjustments.
- Store a unique reward record linked to the exact settlement.
- Provide share button and referral statistics.
- Keep `standard` and `Premium` rate configuration separate, with equal 10% defaults until owner chooses otherwise.

## 9.4 Levels

Implement data-driven levels, not a hardcoded formula as the permanent architecture. Each level can define:
- stable code/name;
- threshold (confirmed completions or other approved criteria);
- user-facing description;
- benefits/limits such as active campaigns or cheque limits;
- sort order and activation date.

Initial release must show current level and progress. The names and threshold values observed in the reference bot should be treated as UX inspiration; exact PR Point names/values remain owner-configurable.

## 9.5 Quests and achievements

Daily/weekly quests, streaks, milestones, and bonus challenges are a later module. The initial schema may reserve a clean extension point, but quests must not block the launch of the core marketplace. Never hardcode rewards in UI-only logic; quest rewards use the same ledger service.

---

# 10. Telegram Stars top-ups

Telegram Stars are the supported payment rail for digital goods/services inside Telegram. Do not label a paid Points top-up as a charitable donation if the user receives Points in exchange. Use transparent wording such as `Top Up Points` and clearly disclose the amount, terms, and payment support route.

## 10.1 Payment flow

1. User chooses a Points package.
2. Backend creates a `star_order` with immutable Stars amount, Points amount, user, payload, and expiry.
3. Bot sends invoice in currency `XTR` with the required Stars invoice configuration.
4. On `pre_checkout_query`, verify order, payload, user, amount, currency, expiry, and status; answer within Telegram's deadline.
5. Credit Points only after a valid `successful_payment` update.
6. Store Telegram charge identifiers and payload; make charge ID unique.
7. Process duplicate updates idempotently.
8. Create ledger entries and a top-up entitlement event in one DB transaction.
9. Provide `/paysupport` and support tickets for payment questions.
10. Implement refunds according to the current official Telegram Stars methods/rules; reflect refund with compensating ledger entries and entitlement adjustment.

Never credit Points on `pre_checkout_query` alone. Never trust a client-provided amount. Use the immutable database order as the source of truth.

## 10.2 Commission waiver

Initial rule: one successfully paid top-up of at least 50 Stars grants a 24-hour no-platform-fee entitlement. The event begins at successful payment time. Store entitlement start/end, source order, status, and revocation/adjustment history. A refunded qualifying order must be handled by the configured policy (revoke future unused entitlement; do not rewrite already-settled past transactions).

The waiver applies only to eligible task settlements occurring during the entitlement window. The campaign preview explains how the fee is applied. Record the applied fee rate on each settlement for audit.

---

# 11. Mandatory Subscription Check (ОП)

ОП is a separate subscription-gating feature. It is not an Earn task category and must not share task completion records or reward logic.

## 11.1 Use cases

A user/owner can connect one or more channels or groups and configure them as required subscriptions. A participant opens the check, joins each required resource, and asks PR Point to verify membership. PR Point shows per-resource status and the aggregate result.

## 11.2 Resource setup

- Owner chooses `Add Channel/Group`.
- Supplies public username/link or a supported private invite reference.
- PR Point resolves the chat and checks that the bot has sufficient rights.
- Store owner, immutable chat ID, type, title, username, access state, and invite-link metadata.
- For private chats, use official invite-link methods where applicable and authorized.
- Provide Check Access, Pause, Resume, and Remove actions.
- Alert owner if the bot loses required rights.

## 11.3 Participant verification

- Show a localized list of required resources.
- Provide a join/open link for each resource.
- On Verify, call `getChatMember` for each target.
- Display per-resource results and overall pass/fail.
- A pending join request is not successful membership. Pass only after Telegram confirms actual membership.

## 11.4 Unclear third-party bot token feature

The reference demonstration showed an API-token field, but its protocol and purpose were not established. Do not implement a generic field that asks users to paste third-party bot tokens into chat. Before implementing it, the owner must define the exact integration, scopes, authentication, revocation, and security model. If a future integration needs secrets, encrypt at rest, mask in UI, never log, and expose revocation.

---

# 12. Auto tasks from channels

Advertisers can connect their channel and configure an auto campaign. Each new channel post can become a `view_post` task with the campaign's reward, budget, targeting, and limits.

## 12.1 Flow

1. Advertiser connects a channel and grants PR Point the necessary admin access.
2. Advertiser configures default per-post gross cost, budget cap, schedule/limits, filters, and whether auto tasks are active.
3. Telegram delivers a `channel_post` update for new posts.
4. Worker validates campaign and post, applies moderation/policy filters, then creates one task.
5. Unique key `(chat_id, source_message_id)` prevents duplicate task creation.
6. If budget is exhausted, pause the auto campaign and notify owner.
7. If a post becomes unavailable/invalid, close or pause its task under a documented policy.

## 12.2 Telegram constraint

Do not invent a `getChatHistory` Bot API method. PR Point cannot poll an arbitrary historical channel archive through such a method. The supported v1 route is to process new `channel_post` updates while the bot is correctly added/administered. The bot must be connected before the post arrives. Existing posts should be added through a manual post-link flow that validates the target and applicable permissions.

---

# 13. Internationalization and localization (mandatory from v1)

## 13.1 Language policy

- Technical specification, source code identifiers, database identifiers, API contracts, log event codes, and AI-agent instructions: **English**.
- User interface from first public release: **Russian (`ru`) and English (`en`)**.
- Russian is the initial fallback/default locale unless the owner changes this setting.
- Future locales must be addable without changing business logic or database domain models.

## 13.2 Locale resolution

Use this precedence:

1. Explicit user-selected locale saved in `users.locale`.
2. Supported Telegram `from_user.language_code` detected during first registration.
3. Configured fallback locale (`ru` initially).

Once a user manually selects a language, subsequent Telegram language changes must not overwrite the saved preference. Provide a manual language selector in My Account at any time.

## 13.3 Implementation

Use aiogram's I18n/L10n support with GNU gettext and Babel for catalog generation/compilation, unless Phase 0 demonstrates a concrete issue and records an alternative such as Fluent.

Suggested structure:

```text
locales/
  messages.pot
  ru/LC_MESSAGES/messages.po
  ru/LC_MESSAGES/messages.mo
  en/LC_MESSAGES/messages.po
  en/LC_MESSAGES/messages.mo
```

Use centralized translation keys/message IDs. Handlers and services must not contain user-facing hardcoded English or Russian strings. Machine logs use stable English event codes, not localized UI text.

## 13.4 What must be localized

- ReplyKeyboard and InlineKeyboard labels;
- `/start`, greetings, instructions, rules, empty states;
- all task types, cards, instructions generated by PR Point, filters, and wizard prompts;
- validation errors, Telegram permission errors, payment status, balance messages;
- campaign and cheque flows;
- moderation and support messages;
- notifications, statistics, profile, levels, referrals;
- admin messages that are sent to end users;
- future Web App and website UI.

## 13.5 Pluralization, formatting, and consistency

- Use proper gettext plural forms for Russian and English (for example, 1 task / 2 tasks; 1 задание / 2 задания / 5 заданий).
- Use locale-aware number/date/time formatting.
- Use placeholders consistently and validate placeholder parity across catalogs.
- Never concatenate translated fragments to form sentences; translate complete messages or use safe named placeholders.
- Keep stable semantic action IDs separate from localized button text.
- Callback data and database enum values remain language-neutral.

## 13.6 User-generated content

Advertiser-authored text and instructions are not automatically translated. Store `content_locale` on campaigns/tasks and show a clear language label where helpful. In the future, offer optional machine translation as a separate feature with a visible original/translated toggle; never silently rewrite advertiser content.

## 13.7 Add a future language

Adding a locale must require only:
1. Create the new locale catalog.
2. Extract messages from source to update the `.pot` template.
3. Translate all message IDs.
4. Compile `.po` to `.mo`.
5. Add the locale metadata to supported-locale configuration.
6. Run translation completeness, placeholder, pluralization, keyboard, and flow tests.
7. Enable the locale in the language selector.

No business handler, database schema, financial logic, or task verifier may need to change merely because a new language is added.

## 13.8 Localization CI checks

CI must fail if:
- required message IDs are missing in `ru` or `en`;
- placeholders differ between the source and translation;
- invalid plural forms exist;
- a keyboard action maps to no stable action ID;
- a user-visible hardcoded string is found in designated presentation modules (allowlist only for proper names/protocol codes).

---

# 14. Architecture and technology stack

## 14.1 Modular monolith

Use one repository and one domain layer. Separate runtime processes may include:
- `bot`: Telegram updates, commands, callbacks, user workflows;
- `worker`: durable outbox, expiry, moderation timeout, auto-task jobs, retention checks;
- `api`: FastAPI endpoints for Telegram Web Apps and authenticated integrations;
- `scheduler`: one logically elected scheduler/dispatcher for periodic jobs (may run inside worker in v1).

These are not separate microservices. They share domain services, models, settings, and the same PostgreSQL database. Avoid distributed transactions and network hops between internal modules.

## 14.2 Approved stack

| Concern | Technology | Rules |
|---|---|---|
| Runtime | Python 3.14.x | Pin a tested patch/toolchain; check every dependency in CI |
| Telegram | aiogram 3.x (current documented baseline 3.32.0 at spec date) | Pin exact compatible version in lockfile; no aiogram 2.x |
| Async runtime | asyncio | All I/O must be async; no blocking work in handlers |
| HTTP API | FastAPI + supported ASGI server | Introduce with Web App/integration phase |
| Database | PostgreSQL (currently supported stable major) | Production source of truth |
| ORM | SQLAlchemy 2.x async | Explicit transactions and constraints |
| Driver | asyncpg | Lock and test on chosen Python/Postgres versions |
| Migrations | Alembic | Migrations only; no `create_all()` in production |
| Cache / FSM / rate limits | Redis | Ephemeral state only; no wallet truth in Redis |
| Settings | Pydantic Settings v2 | Environment validation |
| Localization | gettext + Babel via aiogram I18n | RU/EN at launch |
| Tests | pytest, pytest-asyncio | Unit, integration, concurrency, end-to-end |
| Code quality | Ruff; mypy or pyright if beneficial | CI checks required |
| Dependency lock | uv + `uv.lock` | Reproducible local/CI installs |
| Containers | Docker + Docker Compose | Non-root app user; persistent DB volume |
| Logs | Python structured logging | No secrets or tokens in logs |

Do not copy exact package versions from this document into production blindly. At Phase 0, verify current stable releases, Python support, Telegram Bot API coverage, transitive dependencies, security advisories, and compatibility. Commit an exact lockfile. Do not use unbounded `latest` production images.

## 14.3 Suggested repository structure

```text
pr-point/
  pyproject.toml
  uv.lock
  README.md
  .env.example
  .gitignore
  Dockerfile
  compose.yaml
  alembic.ini
  alembic/
    env.py
    versions/
  docs/
    PRODUCT_SPEC.md
    ARCHITECTURE.md
    DATA_MODEL.md
    ECONOMY.md
    STATE_FLOWS.md
    TELEGRAM_LIMITATIONS.md
    LOCALIZATION.md
    SECURITY.md
    TEST_PLAN.md
    DEPLOYMENT.md
    DECISIONS.md
  locales/
    messages.pot
    ru/LC_MESSAGES/
    en/LC_MESSAGES/
  src/pr_point/
    __init__.py
    bot/
      app.py
      routers/
        start.py
        earn.py
        advertise.py
        cheques.py
        account.py
        mandatory_subscriptions.py
        statistics.py
        help.py
        admin/
      keyboards/
      middlewares/
      states/
      localization/
    api/
      app.py
      routes/
      auth/
    domain/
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
    application/
      services/
      ports/
      dto/
    infrastructure/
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
  tests/
    unit/
    integration/
    e2e/
    contract/
```

The agent may adjust folder names if it improves cohesion, but must preserve the architectural boundaries and document changes.

## 14.4 Layer responsibilities

- **Routers/handlers:** parse Telegram updates, enforce presentation-level routing, call application services, render localized results.
- **Application services:** orchestrate user workflows and transactions.
- **Domain:** business rules, statuses, verification contracts, money rules; no dependency on Telegram update objects.
- **Repositories:** database queries and persistence.
- **Infrastructure:** Telegram API adapter, Redis, SQLAlchemy, outbox sender, payment adapters.
- **Workers:** retries, scheduled events, retention checks, expiries, outbox delivery.

No Telegram handler may directly modify wallet balances. No domain service may trust callback amounts or client-provided user IDs.

## 14.5 Telegram update delivery

- Local development may use long polling with one active poller per bot token.
- Production may begin with long polling on a single instance or webhook after HTTPS is configured.
- Do not run multiple competing long-polling receivers for the same token.
- If webhook replicas are introduced, deduplicate Telegram `update_id` and make all handlers idempotent.
- Explicitly configure the required `allowed_updates`, including relevant membership/reaction/channel-post events.
- Respect Telegram `retry_after`, transport errors, and method-specific permissions.

---

# 15. Data model and database invariants

The following is the logical baseline. During Phase 0, create a complete ERD and field-level schema with keys, indexes, constraints, on-delete policies, and migrations before business implementation.

## 15.1 Core tables

| Table | Purpose / important fields |
|---|---|
| `users` | Internal ID, Telegram ID UNIQUE, username/name, `locale`, `locale_source`, `country_code`, `is_premium`, status, `referrer_id`, public referral code, timestamps |
| `user_preferences` | Optional notification, privacy, display and filter preferences |
| `wallet_accounts` | Account owner type/ID, Points currency, account type; UNIQUE account identity |
| `ledger_transactions` | Operation type, idempotency key UNIQUE, reference, actor, timestamp, metadata |
| `ledger_entries` | Transaction ID, account ID, signed integer amount; transaction sum must be zero |
| `campaigns` | Owner, target, total budget, fee policy snapshot, targeting, content locale, status, pause reason, expiration |
| `tasks` | Campaign ID, task type, target chat/post/bot/Web App, instructions, verifier mode, status, completion limit |
| `task_attempts` | Task/user, nonce, started/expiry timestamps, state, reservation amount/reference |
| `task_submissions` | Attempt/task/user, screenshot file ID, `file_unique_id`, text, review status, reviewer, reason, timestamps |
| `task_completions` | Task/user, verifier result, gross cost, performer reward, fee, status; UNIQUE per task/user where one-time |
| `user_hidden_tasks` | User/task composite unique |
| `cheques` | Creator, opaque code hash, amount, activation limit/count, expiry, status, escrow account |
| `cheque_claims` | Cheque/user, amount, claim timestamp; UNIQUE(cheque_id, user_id) |
| `star_orders` | User, Stars amount, Points amount, payload, status, charge IDs UNIQUE, refund state |
| `referral_rewards` | Referrer, referred user, settlement ID UNIQUE, reward amount and carry details |
| `referral_carries` | Integer numerator remainder for precise fractional reward accumulation |
| `managed_chats` | Owner, chat ID, chat type, title, username, bot access/rights, invite metadata |
| `mandatory_subscription_configs` | Owner, config name, active status and policy |
| `mandatory_subscription_items` | Config ID, managed chat ID, ordering, required flag |
| `auto_campaign_posts` | Auto campaign/task, chat ID, source message ID; UNIQUE(chat_id, source_message_id) |
| `levels` | Level code/name/threshold/order/benefits |
| `quests` / `user_quest_progress` | Later-stage quests and progress |
| `reports` | Reporter, target, reason, status, moderator, decision |
| `support_tickets` | User, category, related order/campaign/cheque, state, assignee |
| `notification_outbox` | Durable messages to send, payload key, retries, next attempt, sent timestamp |
| `admin_audit_logs` | Actor, action, entity, reason, safe before/after metadata, timestamp |
| `settings` | Typed project settings with version/actor/timestamps |
| `processed_updates` | Telegram update IDs / external event IDs for idempotent processing where required |

## 15.2 Required database constraints

- `users.telegram_id` UNIQUE and NOT NULL.
- All Points fields use integer/BigInteger, never floating point.
- No negative available balances or escrow accounts.
- `ledger_transactions.idempotency_key` UNIQUE.
- `ledger_entries.transaction_id` and account references use foreign keys.
- Each completed one-time task is unique per `(task_id, user_id)`.
- Only one active/pending attempt per user/task as defined by task policy.
- `cheque_claims(cheque_id, user_id)` UNIQUE.
- `star_orders.telegram_payment_charge_id` UNIQUE when populated.
- `auto_campaign_posts(chat_id, source_message_id)` UNIQUE.
- Every cheque activation count is within `[0, activations_limit]`.
- Campaign budget invariants prevent `spent + reserved + available` from exceeding funded amount.
- Every ledger transaction's entries sum to zero. Enforce with a deferred constraint/transactional service and reconciliation tests; a row-level CHECK alone cannot enforce a cross-row sum.
- Admin/owner foreign keys and delete policies are explicit. Financial/ledger records are never cascade-deleted.

## 15.3 Entity status enums

**Campaign:** `draft`, `validating`, `active`, `paused`, `completed`, `rejected`, `cancelled`, `expired`.  
**Task:** `draft`, `active`, `paused`, `completed`, `cancelled`, `unavailable`, `rejected`.  
**Attempt:** `started`, `waiting`, `submitted`, `pending_retention`, `settled`, `failed`, `expired`, `cancelled`.  
**Submission:** `pending_review`, `approved`, `rejected`, `needs_resubmission`, `escalated`, `expired`.  
**Cheque:** `active`, `partially_claimed`, `fully_claimed`, `expired`, `cancelled`.  
**Star order:** `created`, `invoice_sent`, `pre_checkout_passed`, `paid`, `failed`, `refunded`, `support_review`.  
**User:** `active`, `restricted`, `suspended`, `anonymized`.

Statuses must be separate enums per entity. Do not reuse a generic `TaskStatus` for cheques, payments, and users.

---

# 16. Moderation, reports, and support

## 16.1 Manual-review workflow

Manual review applies to:
- reactions when automatic personal reaction updates are unavailable;
- bot actions without trusted integration;
- Premium Boost when the API verification cannot be used;
- Web App tasks without server-verifiable completion;
- any additional owner-defined workflow explicitly configured as manual.

Workflow:
1. Performer sends the required screenshot or evidence.
2. Verify that the performer has a valid task attempt and an available reservation.
3. Store Telegram `file_id`, `file_unique_id`, task/attempt/user IDs, timestamp, and optional caption.
4. Set submission to `pending_review` and notify campaign owner.
5. Owner sees screenshot, instructions, task rules, performer, and submission time.
6. Owner chooses Approve, Reject, or Request Resubmission where policy allows.
7. Reject requires a reason from a predefined list or a short custom note.
8. Approve triggers atomic settlement; reject releases the reservation.
9. All review actions are idempotent and audited.

## 16.2 Review deadline

Initial review target: 24 hours. Do not auto-approve silently merely because the owner did not review. On timeout:
- remind advertiser;
- escalate to moderator/admin queue;
- let an administrator approve/reject or close and release the reserve under a documented policy.

The owner must not be able to hold performer funds indefinitely without an escalation path.

## 16.3 Reports and disputes

Performers can report a task with a reason (broken link, impossible condition, misleading instruction, inappropriate content, suspected fraud, other). Owners/moderators can flag campaigns. Reports have states, assignee, action, and audit history. Repeated serious reports may pause a campaign automatically pending review.

## 16.4 Support

Expose localized links and commands for:
- Help / Instructions;
- Rules / Terms;
- Privacy Policy;
- News channel;
- Support chat or ticket;
- `/paysupport` for payment issues.

Support tickets can link to a payment order, cheque, campaign, task, or review decision.

---

# 17. Admin tools and statistics

## 17.1 Initial admin interface

A protected Telegram admin panel is acceptable for v1. The system must be designed so a web admin can be added later without changing domain services.

Admin sections:
1. Dashboard and system health.
2. User lookup by Telegram ID/username; restrict, suspend, restore.
3. Campaign/task lookup, pause, reject, and cancellation/refund preview.
4. Moderation queue and reports/disputes.
5. Wallet/ledger inspection and controlled corrections.
6. Stars orders, payment support, refunds.
7. Economy settings (fee, rate, limits, commission waiver, referral settings).
8. Levels/quests and localized copy settings where practical.
9. Useful links, news channel, help text, supported locales.
10. Broadcast tools with rate limits and compliance controls.
11. Immutable admin audit log.

Direct SQL editing of wallet balances is forbidden. Admin financial changes must create compensating ledger transactions with a reason and actor.

## 17.2 User statistics

- tasks completed;
- Points earned/spent/top-up/refunded;
- active/completed campaigns;
- pending reviews;
- referral count and rewards;
- cheque creation/claims;
- progress to next level.

## 17.3 Public statistics

Display explicitly defined totals/periods, such as registered users, active users in period, active campaigns, confirmed tasks, and cheques claimed. Do not present lifetime counts as active-now values.

## 17.4 Admin metrics

- DAU/WAU/MAU;
- registration → earn browse → attempt → completion funnel;
- campaign funding/escrow/spend/refunds;
- ledger totals and reconciliation differences;
- Stars order counts, amounts, failures, refunds;
- pending review count and age;
- task success/failure by verifier type;
- Telegram API error categories and retry-after;
- paused campaigns by reason;
- report/fraud rates;
- worker/outbox queue health.

---

# 18. Security, anti-fraud, reliability

## 18.1 Threat model

Protect against:
- duplicate Telegram updates/callbacks;
- simultaneous claims of the last task budget slot or cheque slot;
- forged callback payloads and Web App client data;
- self-completion and self-referral;
- repeated screenshot submissions;
- task spam and payment payload manipulation;
- compromised admin accounts or overly broad bot-token exposure;
- lost Telegram permissions;
- worker crashes and notification delivery failures.

## 18.2 Minimum anti-fraud controls

- Database uniqueness constraints and transactional settlement.
- Idempotency keys for every payment, attempt settlement, cheque claim, refund, and admin adjustment.
- Redis rate limits for callbacks, checks, cheque codes, submission attempts, campaign creation, and support spam.
- Nonce and expiry for attempts and Web App actions.
- Screenshot deduplication signals such as `file_unique_id` plus task/user/context; do not treat them as conclusive proof.
- User/task and budget velocity limits.
- Suspicious-pattern scoring and moderator escalation (configurable, explainable signals).
- Self-completion, self-cheque claim, self-referral, and duplicate reward prevention.
- Campaign and user restriction controls.

Do not implement IP/device fingerprinting by assuming Telegram provides those values. Any future web-origin signals require separate privacy analysis and disclosure.

## 18.3 Telegram error classification

- `429`: respect `retry_after`.
- Transient network/5xx: bounded retry with exponential backoff and jitter.
- `400`/`403`: classify by method and context; do not assume every error means bot lost admin rights.
- Access-loss events: pause affected campaigns with a clear reason.
- Repeated invalid payload/callback: reject and log a safe event code.

## 18.4 Outbox and retries

Create `notification_outbox` rows in the same database transaction as domain/financial changes. Worker sends Telegram notifications after commit. Use retry/backoff, dead-letter state, and safe correlation IDs. A Telegram send failure must not roll back a completed financial settlement.

## 18.5 Data and privacy

- Store only data needed for product operation.
- Publish Terms, Privacy Policy, retention/deletion rules, and support route.
- Define screenshot retention and purge policy.
- Encrypt sensitive integration secrets at rest; use a managed secret key from environment/secret manager.
- Never log bot tokens, payment secrets, full bearer cheque codes, or raw integration credentials.
- Back up PostgreSQL and test restore before public launch.

---

# 19. Deployment and operations

## 19.1 Local development

Target environment: Windows 11 developer workstation with Git, editor/AI coding agent, Python, and Docker Desktop. PostgreSQL and Redis should run in Docker Compose rather than requiring manual Windows service setup.

Use `uv` with `pyproject.toml` and `uv.lock` for reproducible dependency management. Provide PowerShell and Bash commands in README.

## 19.2 Production

Start with one Linux VPS and Docker Compose:
- bot container;
- worker container;
- API container when needed;
- PostgreSQL container or managed PostgreSQL;
- Redis container;
- reverse proxy/TLS if webhook or API endpoints are exposed.

Requirements:
- non-root containers;
- internal Docker network for DB and Redis;
- PostgreSQL not publicly exposed;
- `.env`/secrets outside Git;
- health checks and restart policy;
- database migrations as an explicit release step;
- daily backups and a tested restore process;
- log rotation and alerting;
- rollback procedure;
- staging bot/token separate from production.

## 19.3 Scaling path

1. Single bot receiver + worker on one VPS.
2. Tune DB indexes, connection pools, and worker batch sizes from metrics.
3. Move to webhook and more workers if update handling/throughput requires it.
4. Scale read-heavy statistics separately or use cached aggregates.
5. Only consider extracting a component/service after profiling and a written architecture decision.

Do not run several polling receivers for one token. If multiple webhook instances are introduced, deduplicate `update_id` and make processing idempotent.

---

# 20. Testing and quality gates

## 20.1 Test layers

- Unit tests: domain rules, task verifiers, fee calculations, locale resolution, cheque math.
- Integration tests: PostgreSQL constraints/transactions/locks, Redis rate limits, Telegram adapter mocks/contracts.
- Concurrency tests: simultaneous task settlement, concurrent cheque activation, duplicate updates, double approval.
- End-to-end tests: realistic bot flows using a staging bot and controlled chats.
- Localization tests: catalog completeness, placeholder parity, plural forms, keyboards, language switching mid-FSM.
- Operational tests: restart, DB outage, Redis outage, outbox retry, backup restore.

## 20.2 Minimum acceptance scenarios

### Onboarding and localization
1. New RU Telegram user gets Russian by locale detection.
2. New EN Telegram user gets English.
3. Unsupported/absent Telegram language falls back to RU.
4. Manual language selection persists on the next `/start`.
5. Switching locale during an FSM flow does not corrupt stored form data.
6. All buttons/messages for both locales are translated; no missing keys.
7. ReplyKeyboard labels route to the correct stable action IDs in both languages.

### Tasks
8. Channel campaign creation fails without bot admin rights and takes no Points.
9. Channel subscription verifies a user via `getChatMember`.
10. Group join uses distinct UI and verifier.
11. Pending join request is not rewarded as admitted membership.
12. Bot permission loss pauses affected campaigns.
13. View task cannot complete before the delay and cannot claim actual view proof.
14. Reactions are auto-verified only when a matching personal update is received; otherwise manual review is shown.
15. Bot action cannot be auto-verified without an authenticated target integration.
16. Web App rejects invalid, stale, and replayed `initData`/nonce.
17. Premium-only filter and actual boost proof are separate checks.
18. Retention task holds and releases or settles the correct reserve.

### Advertise/economy
19. Campaign creation atomically funds escrow.
20. Two simultaneous users cannot consume more than the remaining campaign budget.
21. Duplicate completion callback does not duplicate Points.
22. Pending screenshot submission keeps a reserve until review.
23. Approve settles exactly once; reject releases exactly once.
24. Cancel returns only unused/resolved campaign reserve.
25. Fee waiver applies only during the eligible window and is recorded on settlement.
26. Ledger entries sum to zero for every transaction.
27. Reconciliation detects no unexplained balance difference.

### Cheques
28. Personal cheque activation.
29. Multi-cheque activation with exact division.
30. Non-divisible amount/count is rejected with a clear message.
31. Self-claim and repeat claim are rejected.
32. Concurrent claims cannot exceed activation count.
33. Expired/cancelled cheque cannot be claimed.
34. Duplicate deep-link/update cannot duplicate credit.
35. Claim attempt rate limit works.

### Stars/referrals/admin/ops
36. `pre_checkout_query` never credits Points.
37. Valid `successful_payment` credits one order once.
38. Duplicate payment update does not credit again.
39. Refund creates a compensating ledger transaction.
40. Referral reward applies only after an eligible settled task.
41. Admin adjustment requires reason and audit record.
42. Non-admin cannot invoke admin callbacks.
43. Worker restart resumes outbox jobs safely.
44. Restore backup into a clean test environment.
45. No secrets in logs or repository.

## 20.3 CI commands

Provide working scripts and keep them green:

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run alembic upgrade head
```

Add a localization validation command. Integration tests must use a separate disposable test database and Redis, never production credentials/data.

## 20.4 Definition of Done

A phase is complete only when code runs, migration applies to a clean DB, tests pass, quality checks pass, acceptance criteria are demonstrated, documentation is updated, and known limitations are recorded. File generation alone is not completion.

---

# 21. Implementation roadmap

Each phase produces a tested, reviewable increment. Do not skip ahead by generating all handlers in one response.

| Phase | Scope | Deliverable / exit criteria |
|---|---|---|
| 0 | Requirements validation and architecture | ERD, diagrams, status transitions, Telegram capability matrix, localization plan, economy calculations, risk register, decisions log. No business code yet. |
| 1 | Repository and infrastructure skeleton | Python package, uv lock, config, logging, Docker Compose, PostgreSQL/Redis health checks, aiogram entrypoint, tests/lint, `.env.example`. |
| 2 | Database, migrations, wallet ledger | SQLAlchemy models, Alembic, accounts, ledger, idempotency, reconciliation tests, concurrency tests. |
| 3 | Users, `/start`, language, navigation | Registration, deep links, referral binding, RU/EN, ReplyKeyboard action registry, basic account. |
| 4 | Channel/group task verifiers | Separate task types, permission validation, getChatMember checks, my_chat_member pause, atomic completion. |
| 5 | View-post flow | Timed attempts, persistent timestamps, TTL/expiry, hide/report/next. |
| 6 | Reaction, bot action, Web App, Boost | Capability checks, reaction updates, screenshot review, signed initData, actual Boost verifier/fallback. |
| 7 | Advertiser campaigns | Creation wizard, preview, escrow, My Campaigns, pause/resume/edit restrictions, cancellation/refunds, stats. |
| 8 | Cheques | Personal/multi, expiry, atomic claims, idempotency, rate limits, exact split. |
| 9 | Account, referrals, levels | History, referral binding/rewards/carry, configurable levels/progress. |
| 10 | Telegram Stars | Packages, invoices, pre-checkout, successful payment, duplicate protection, refunds, `/paysupport`, waiver entitlement. |
| 11 | Mandatory Subscription Check | Managed chats, private/public resources, multi-chat checks, owner settings, access-loss handling. |
| 12 | Auto tasks | Channel connection, channel_post updates, duplicate prevention, budgets, post availability handling. |
| 13 | Admin, reports, support, analytics | Protected admin UI, audit, support, moderation, operational/user metrics. |
| 14 | Hardening and release | Load/concurrency/security tests, backup restore, monitoring, production deploy, runbook, rollback plan. |

### Phase 0 artifacts are mandatory

Before business code, create:
- `docs/PRODUCT_SPEC.md`;
- `docs/ARCHITECTURE.md`;
- `docs/DATA_MODEL.md`;
- `docs/ECONOMY.md`;
- `docs/STATE_FLOWS.md`;
- `docs/TELEGRAM_LIMITATIONS.md`;
- `docs/LOCALIZATION.md`;
- `docs/SECURITY.md`;
- `docs/TEST_PLAN.md`;
- `docs/DECISIONS.md`;
- `PROGRESS.md`.

Phase 0 must explicitly state that the repository was empty or record what was found; it must not claim that code has been implemented.

---

# 22. Owner decisions and open items

The following are not blockers for Phase 0. The agent must propose defaults, identify consequences, and record each in `docs/DECISIONS.md`.

1. Exact row layout and final copy of the RU/EN main menu.
2. Supported country list and country-change cooldown.
3. Whether standard and Telegram Premium referrals receive different rates; initial default is equal 10%.
4. Exact level names, thresholds, and associated limits/benefits.
5. Default cheque expiry and whether creators can choose it.
6. Exact retention periods and conditions available to each task type.
7. Whether campaigns are charged only gross cost or whether owner wants an additional creator-facing surcharge. Baseline in this document: entered per-completion amount is gross advertiser cost; preview shows the performer's 90% net amount.
9. Meaning of the unexplained third-party API-token field observed in the reference ОП interface. Do not implement until protocol is known.
10. Whether an admin web dashboard or public Web App is needed in the first release; baseline is bot-first.
11. Screenshot retention duration and deletion policy.
12. Default pending-review escalation behavior after 24 hours.
13. Which channels/bots appear in the optional Our Projects / Useful Links directory.

Do not ask the owner to repeat information already in this spec or source discussion. Only ask a question when the answer changes architecture or financial behavior and cannot be safely defaulted.

---

# 23. Official technical references

Re-check these sources when implementing each integration. Telegram and framework capabilities change over time.

- Telegram Bot API: <https://core.telegram.org/bots/api>
- Telegram Bot API changelog: <https://core.telegram.org/bots/api-changelog>
- Telegram Stars payments: <https://core.telegram.org/bots/payments-stars>
- Telegram Mini Apps: <https://core.telegram.org/bots/webapps>
- aiogram documentation: <https://docs.aiogram.dev/en/latest/>
- aiogram I18n: <https://docs.aiogram.dev/en/latest/utils/i18n.html>
- Python release status: <https://www.python.org/downloads/> and <https://devguide.python.org/versions/>
- Python asyncio: <https://docs.python.org/3/library/asyncio.html>
- SQLAlchemy 2.x: <https://docs.sqlalchemy.org/en/20/>
- Alembic: <https://alembic.sqlalchemy.org/en/latest/>
- PostgreSQL documentation: <https://www.postgresql.org/docs/current/>
- Redis documentation: <https://redis.io/docs/latest/>
- asyncpg: <https://github.com/MagicStack/asyncpg>
- Rust teloxide: <https://docs.rs/teloxide/latest/teloxide/>
- Rust SQLx: <https://docs.rs/sqlx/latest/sqlx/>

### Telegram facts to preserve

- `getChatMember` for another user is reliably available when the bot is an administrator in the chat.
- `my_chat_member` updates describe changes in the bot's own membership/rights.
- `message_reaction` personal updates require the appropriate admin status and explicit `allowed_updates`; aggregate anonymous reaction counts do not identify the performer.
- `getUserChatBoosts` checks the user's boosts in a chat and requires appropriate admin access.
- New channel posts are delivered through `channel_post` updates when the bot is configured/authorized to receive them.
- There is no general Bot API method named `getChatHistory` for reading arbitrary historical chat messages.
- Digital goods/services sold inside Telegram must follow Telegram Stars requirements. Credit after `successful_payment`, not after pre-checkout alone.
- Web App `initData` must be validated on the backend according to Telegram's documented signing algorithm.

---

# 24. Final acceptance statement

PR Point v1 is ready for public launch only when the core Earn, Advertise, wallet/ledger, cheque, Stars, moderation, localization, ОП, auto-task, and admin workflows pass their acceptance tests; no unresolved critical financial/security issue remains; the production deployment has monitoring and a tested backup restore; and the owner has approved the remaining business decisions.

**The central engineering rule:** no button directly credits or debits a balance. A task-specific verifier validates the action, then a single atomic settlement service records the completion and balanced ledger entries. This principle applies to all task types, cheques, Stars, referrals, refunds, and admin adjustments.
