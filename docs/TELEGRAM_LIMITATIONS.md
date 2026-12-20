# PR Point — Telegram Limitations and Capability Matrix (Phase 0)

**Status:** Draft for owner review — Phase 0 artifact  
**Date:** 19 November 2026  
**Verified against:** Telegram Bot API **10.4** (changelog entry 9 November 2026) and aiogram **3.32.0** (`__api_version__ = "10.4"`)  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)

> Telegram capabilities change. Re-check the official pages before implementing each integration. This document records what PR Point may claim and what it must not claim.

---

## 1. Official sources consulted

| Source | Used for |
|---|---|
| <https://core.telegram.org/bots/api> | Update types, methods, objects, payment fields |
| <https://core.telegram.org/bots/api-changelog> | Bot API 10.4 baseline |
| <https://core.telegram.org/bots/payments-stars> | Stars invoices, pre-checkout, successful payment, refunds, `/paysupport` |
| <https://core.telegram.org/bots/webapps> | Mini App `initData` validation |
| <https://core.telegram.org/bots/features> | Deep-link parameter rules |
| <https://core.telegram.org/bots/faq> | Broadcast/rate-limit guidance |
| <https://docs.aiogram.dev/en/latest/> | aiogram 3.32.0 / Bot API 10.4 |
| <https://docs.aiogram.dev/en/latest/utils/i18n.html> | gettext/Babel I18n behavior |
| <https://pypi.org/pypi/aiogram/json> | aiogram 3.32.0 metadata |
| <https://pypi.org/pypi/asyncpg/json>, other PyPI JSON endpoints | dependency compatibility |

Verification date: 19 November 2026.

---

## 2. Capability matrix

| Capability | What Telegram actually provides | PR Point requirement | Honest UI claim |
|---|---|---|---|
| Channel subscription | `getChatMember(chat_id, user_id)`; only guaranteed for another user if the bot is an administrator in the chat | Bot must be channel admin; accept member/admin/creator; restricted only if `is_member=true` | "Subscription check" |
| Group membership | `getChatMember`; join requests are separate; admin rights required for reliability | Separate verifier/UI from channels; do not award on a pending join request | "Membership check" |
| Bot permission changes | `my_chat_member` update for the bot's own membership/rights | Pause affected campaigns with `bot_lost_admin`; resume only after fresh check + owner action | "Bot access lost; owner action required" |
| View post | No trustworthy "human read" signal | Persistent timer + explicit confirmation; default 10s | "Timed confirmation", never "verified view" |
| Reaction | `message_reaction` personal update only if bot is chat admin and `allowed_updates` includes it; not received for reactions by bots; anonymous reactions use `message_reaction_count` | Auto only when personal update matches; otherwise screenshot/manual | "Reaction check" vs "manual review" |
| Bot action | No API to read another bot's private chat history or infer actions without cooperation | Manual screenshot by default; auto only with authenticated destination integration | "Manual review" vs "verified by partner" |
| Web App | `initData` signed query string; server-side HMAC/Ed25519 validation; `auth_date` freshness | Validate signature, freshness, user, task, nonce, replay | "Server-validated Web App action" |
| Premium Boost | `getUserChatBoosts(chat_id, user_id)`; requires administrator rights in the chat | Separate `is_premium` eligibility from actual boost; otherwise screenshot/manual | "Boost check" vs "manual review" |
| Auto tasks | `channel_post` for new posts; `edited_channel_post` for edits; no historical history method | Require bot in channel as admin; process only new posts; manual link for old posts | "New-post auto task" |
| Stars top-up | `XTR`, one price item, empty provider token for digital goods; pre-checkout answer within 10s; credit on `successful_payment`; refund via `refundStarPayment` | Immutable order, idempotent credit, `/paysupport` | "Points top-up (digital service)" |
| Country targeting | No trustworthy country/geolocation for a normal user | User-declared country only | "Selected country" |
| User timezone | Not provided | Store UTC; display UTC by default or a user setting later | "UTC" |
| Deep links | `?start=` payload; A-Z, a-z, 0-9, `_`, `-`; up to 64 chars | `ref_`/`cheque_` namespaces within limit; opaque codes | n/a |
| Broadcast | ~30 messages/sec free; 1/sec per chat; 20/min per group; paid broadcasts can raise limits | Outbox throttling/backoff; no bulk spam | n/a |

---

## 3. Detailed constraints

### 3.1 `getChatMember` and membership

Official wording: **"The method is only guaranteed to work for other users if the bot is an administrator in the chat."**

Implications:

- A channel task must not be published unless the bot is an administrator with sufficient rights.
- A group task must check bot membership/rights before publication.
- `getChatMember` returns one of: `creator`, `administrator`, `member`, `restricted`, `left`, `kicked`.
- `restricted` is supergroup-specific and has `is_member`. Accept it only when `is_member=true`.
- `left` and `kicked` are not membership.
- A join request (`chat_join_request`) is **not** admission. `getChatMember` may still return `left` until an admin approves. Do not award Points on a pending request.
- Do not substitute a screenshot for a subscription task that is supposed to be verifiable. If the required admin setup is missing, block publication or declare manual mode explicitly before funding.

### 3.2 `my_chat_member`

- Describes changes in the **bot's own** membership/rights, not a performer's.
- Use it to detect demotion/removal from a target chat.
- On loss: pause affected campaigns/tasks with `pause_reason=bot_lost_admin`, remove from Earn, notify owner, keep unused budget reserved.
- Resume only after a fresh successful permission check and an explicit owner action.
- Do not assume every 400/403 means access loss; classify by method and context.

### 3.3 Reactions

Official update field description:

- `message_reaction`: bot must be an administrator in the chat and must explicitly specify `"message_reaction"` in `allowed_updates`.
- The update is **not received for reactions set by bots**.
- `MessageReactionUpdated.user` is optional; anonymous reactions may carry `actor_chat` instead. Anonymous aggregate updates use `message_reaction_count` and are grouped/delayed up to a few minutes.
- A reaction can be removed; validate `new_reaction` and settle only when a required reaction is present.
- Do not claim that an anonymous count identifies a performer.
- If personal updates are unavailable for the target, declare screenshot/manual review before the advertiser funds the task.

### 3.4 Boosts

- `getUserChatBoosts(chat_id, user_id)` returns the boosts added by a user and **requires administrator rights in the chat**.
- `is_premium=true` only proves Telegram Premium eligibility; it does **not** prove a boost.
- If the API check is unavailable, use screenshot/manual review and say so before start.

### 3.5 Channel posts and auto tasks

- `channel_post` delivers a new incoming channel post.
- `edited_channel_post` delivers edits for posts known to the bot.
- Telegram does **not** provide a general `getChatHistory` method for arbitrary historical chat messages. Do not invent one.
- A bot must be a member of the channel before the post arrives to receive it; administrator rights are not required for `channel_post` receipt (Phase 12 auto sources are separate from admin-verifier `ManagedChat` rows). Existing posts require a manual post-link flow that validates the target and permissions.
- Phase 12 owner confirmation uses `KeyboardButtonRequestChat` with `chat_is_created=true` and `bot_is_member=true`, consumed once from the authenticated `ChatShared` update bound to the pressing Telegram user. A stale selection never overwrites a newer `left`/`kicked` observation.
- The channel's public username can be absent from an update or change between posts. The canonical identity is `(chat_id, source_message_id)`, never the username. The owner-verified username snapshot (`verified_username`) is the only source for new task URLs; a stored username is never used as a fallback. An observed missing or changed username marks the source stale and disables ingestion: affected active `AutoCampaign` rows are deactivated with an epoch bump, pending work is cancelled, active campaigns/tasks are paused, and the owner is notified through the outbox. Already-started attempts are untouched. Old task URL snapshots are never rewritten; stale or mismatched URLs are hidden from the catalogue and rejected by Starts even after re-verification. The owner restores operation only by explicitly re-selecting the same canonical chat id through a fresh `ChatShared`, which replaces the verified snapshot without auto-resuming work.
- `channel_post` and `edited_channel_post` are critical updates applied in one PostgreSQL transaction with a durable `(bot_id, update_id)` inbox claim before any domain lock; the polling runner never advances the offset past an uncommitted critical update.
- An `edited_channel_post` blocks new Starts for the affected post/task immediately; attempts already in progress keep the existing verification/settlement rules.
- Telegram does not reliably deliver a "channel post deleted" update, and no universal deletion update exists for this workflow. PR Point therefore does **not** promise instant detection. Treatment:
  - `edited_channel_post` is handled where it is delivered;
  - active tasks are validated periodically (best effort) by `getChat`/`getChatMessage`-style checks that exist for the target; if the target is unavailable, the API returns an error and the task is paused, not silently settled;
  - a target that is deleted or inaccessible marks the task `unavailable` and notifies the owner with a manual pause/review path;
  - already-started attempts are **not** invalidated retroactively: a pending attempt is reviewed, expired, or settled according to its evidence; its reservation is released exactly once if the target cannot be verified;
  - unreserved budget is not refunded while a review is open; it is refunded after the attempt resolves;
  - the owner may close/pause the campaign; the platform never claims real-time deletion detection.
- Unique `(chat_id, source_message_id)` prevents duplicate task creation.
- Reservation pressure is distinct from exhaustion: while `C < M` and `C + A >= M`, the campaign and `AutoCampaign` stay active, new Starts are rejected, and posts defer under queue policy until a reservation resolves. Permanent exhaustion (`C >= M`) stops new work and finalizes only after active reservations resolve; the completion remainder is refunded once.

### 3.6 Web App `initData`

Official validation:

```text
data_check_string = all received fields except hash/signature,
                    sorted alphabetically, key=value, separated by \n
secret_key        = HMAC_SHA256(bot_token, "WebAppData")
expected_hash     = hex(HMAC_SHA256(data_check_string, secret_key))
```

Rules:

- Compare `hash` in constant time.
- Check `auth_date` freshness (PR Point default: 5 minutes).
- Validate Telegram user, task, nonce, and replay state server-side.
- Never trust client-supplied `user_id`, `is_completed`, `points`, or task result.
- For third-party validation, use the documented Ed25519 signature and public key; production key: `e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d`, test key: `40055058a4ee38156a06562e52eece92a771bcd8346a8c4615cb7376eddf72ec` (hex).
- `initData` can be replayed if stored; use a single-use nonce and a replay table with TTL.

### 3.7 Telegram Stars

Official rules:

- Digital goods/services sold inside Telegram use Stars with currency `XTR`.
- `provider_token` is an empty string for digital goods.
- `sendInvoice` prices must contain exactly one item for Stars.
- `pre_checkout_query` must be answered within **10 seconds**.
- Credit only after `successful_payment`; never on pre-checkout.
- Store `telegram_payment_charge_id`; it is needed for refunds.
- Refunds use `refundStarPayment(user_id, telegram_payment_charge_id)`.
- `refundStarPayment` is an external, non-transactional side effect. PR Point reserves the refundable Points in PostgreSQL **before** the call, commits, and only then calls Telegram. An unknown outcome is reconciled with `getStarTransactions`; it is never retried blindly.
- A refund request whose Points were already spent cannot be reserved automatically and must go to `support_review`; no negative user balance is created.
- `getStarTransactions` is paginated; store and match `telegram_payment_charge_id`. Do not assume it returns every historical transaction without paging.
- A confirmed refund is idempotent per `(star_order_id, refund_operation_id)`; duplicate updates or retries return the stored state.
- Bots must respond to `/paysupport` and handle payment disputes.
- Do not call a paid Points top-up a "donation" when the user receives Points.
- `successful_payment` can be followed by a chargeback outside Telegram's control; account for dispute/refund states.
- Do not assume a fixed Stars-to-fiat value; PR Point's 1 Star = 10 Points is an internal product setting, not a Telegram exchange rate.

### 3.8 Deep links and start payloads

- Allowed characters: `A-Z a-z 0-9 _ -`.
- Maximum length: **64 characters**.
- PR Point namespaces: `ref_<opaque>` and `cheque_<opaque>`.
- Cheque code: 20 random bytes → 32 lowercase base32 chars; `cheque_` (7) + 32 = 39 chars, within limit.
- Do not put numeric Telegram IDs or sequential IDs in bearer-style codes.
- A start payload is user-controlled input; validate length, charset, existence, status, and ownership inside the transaction.

### 3.9 Updates and idempotency

- Telegram delivers updates at least once; duplicates are possible.
- `update_id` increases sequentially, but **if there are no new updates for at least a week, the next identifier may be chosen randomly** (official docs). Do not build security on monotonicity.
- `update_id` is a **delivery** identifier, not a financial identity. It is used in `processed_updates` for short-term duplicate detection and purged after 30 days. Financial idempotency uses stable domain keys (`stars_payment:{charge_id}`, `cheque_claim:{cheque_id}:{user_id}`, `task_attempt_settlement:{attempt_id}`).
- A duplicate delivery after an `update_id` reset is absorbed by the domain key, not by the update table.
- Long polling: exactly one poller per bot token. Multiple pollers compete and lose updates. PR Point enforces this with a PostgreSQL session-level advisory lock per bot token on a dedicated non-pooled connection acquired before the first `getUpdates`; a second instance fails closed. A dedicated liveness monitor probes that connection while a long poll is blocked and signals loss; the runner cancels the blocked `getUpdates`, revalidates ownership immediately after any response and before each critical update, never processes or acknowledges a batch after loss, never advances the offset, and stops without silent reacquire.
- Critical updates (`channel_post`, `edited_channel_post`, `my_chat_member`, `message` with `chat_shared`) are never passed through aiogram `_process_update` or detached tasks. Each is applied in one transaction whose first statement is the inbox claim `(bot_id, update_id)`; a failed transaction rolls back the claim and leaves the offset unchanged. Duplicate deliveries are absorbed by the inbox and domain idempotency. Unrelated updates keep the best-effort dispatcher path.
- Webhook: if multiple replicas, deduplicate `update_id` and make handlers idempotent.
- Set a webhook `secret_token` and verify `X-Telegram-Bot-Api-Secret-Token` if webhook is used.
- Configure `allowed_updates` explicitly; omitting needed types means silent non-delivery.

### 3.10 Rate limits

Official Bot FAQ guidance:

- In a single chat, avoid more than one message per second.
- In a group, bots cannot send more than 20 messages per minute.
- Bulk notifications are limited to about 30 messages per second unless paid broadcasts are enabled.
- Paid broadcasts require eligibility and cost Stars; do not rely on them for v1.

On `429`, read `retry_after` and reschedule. Do not busy-loop. Use outbox throttling per chat and global concurrency limits.

### 3.11 User data limits

- Telegram does not provide trustworthy country or precise geolocation.
- Telegram does not provide a user timezone.
- `language_code` is optional and may be absent/unsupported.
- `is_premium` is optional and may change; refresh it from updates and do not treat it as permanent.
- Usernames can be absent or change; never use username as a primary key. Auto sources use the canonical chat/post identity plus an owner-verified username snapshot, and a missing or changed username fails closed to stale until explicit re-verification.
- Phone numbers are not available unless the user explicitly shares a contact via a keyboard button; PR Point does not need this.
- The bot cannot read another bot's private chat history or infer actions inside it without that bot's cooperation.
- The bot cannot read arbitrary private user chats it is not part of.

### 3.12 Screenshots and evidence

- A screenshot is not cryptographic proof.
- `file_unique_id` is stable for the same file and useful for duplicate detection, but not conclusive.
- Store `file_id`, `file_unique_id`, task/attempt/user, timestamp, and caption.
- Never claim a screenshot proves a human performed an action.
- Apply retention/purge policy and access controls.
- Do not log screenshot URLs or file paths with secrets.

### 3.13 Private channel invite links

- Private invite links can contain bearer tokens.
- Store only AES-GCM ciphertext plus a keyed fingerprint; never a plaintext column and never log the full link.
- Mask the link in admin/support UI; reveal only to the owner or an `admin` role, and audit the reveal.
- Check bot rights before using a private target.
- Provide a replacement/revocation workflow: the old link must be revoked in Telegram when possible, otherwise the owner is instructed to revoke it and the link is marked compromised.
- A user may not be able to join without the invite; show the correct link and handle `chat_not_found`/`kicked`.

### 3.14 Message edits and deletions

- `edited_message`/`edited_channel_post` are not guaranteed to fire for every field change.
- Deletions are not generally delivered for channels.
- Tasks referencing a deleted/edited post may become invalid; implement a validation/close policy and do not settle based on stale content.

### 3.15 Bot privacy mode and groups

- In groups, privacy mode affects which messages a bot receives.
- PR Point does not need to read arbitrary group messages; it uses commands/callbacks and `getChatMember`.
- If a group requires reading messages for a task, that is not supported in v1 without a documented, consented integration.

### 3.16 Payments support

- `/paysupport` is mandatory for digital goods.
- Support must be able to link a ticket to a `star_order`.
- Refund policy must comply with Telegram's developer terms.
- Do not promise instant refunds when the Points have been spent.

---

## 4. What PR Point must never claim

- "We verified that the user read the post." (Only timed confirmation.)
- "Premium means the user boosted the channel." (Separate checks.)
- "A join request means the user joined." (Only actual membership.)
- "We can read any channel's history." (No `getChatHistory`.)
- "We can verify actions in another bot without its integration." (No.)
- "A screenshot is definitive proof." (No.)
- "Anonymous reaction counts identify the performer." (No.)
- "Points can be withdrawn or converted to money." (Disabled in v1.)
- "The bot knows the user's country/GPS." (User-declared only.)
- "All updates arrive exactly once." (At-least-once; idempotency required.)

---

## 5. Failure handling matrix

| Telegram condition | PR Point behavior |
|---|---|
| `429 retry_after` | Respect delay; reschedule outbox/job; no duplicate credit |
| 5xx/network | Bounded exponential backoff with jitter; safe user retry message |
| 400 bad request | Fix payload/code; log safe event; do not retry blindly |
| 403 bot not admin | Classify; pause affected campaigns if membership/rights lost |
| Bot kicked/demoted (`my_chat_member`) | Pause with `bot_lost_admin`; notify owner; remove from Earn |
| Chat not found | Mark target unavailable; pause/close affected tasks |
| User blocked bot | Notification permanently failed; financial state unchanged |
| Join request pending | Do not settle; tell user to wait for approval |
| Reaction removed | Do not settle; if already settled, investigate fraud policy |
| `getUserChatBoosts` forbidden | Use declared manual mode; do not silently switch |
| Invalid/stale `initData` | Reject; no credit; safe error |
| Duplicate `successful_payment` | Return existing result; no double credit |
| Chargeback/dispute | `support_review`; compensating ledger only per policy |
| Webhook retry | Deduplicate update; idempotent handler |
| Update `update_id` reused after long gap | Rely on domain idempotency, not just `update_id` |

---

## 6. Implementation rules derived from limitations

1. Each task type has a capability check before publication and a verifier at completion.
2. If automatic verification is not available, the UI must declare manual review **before** the advertiser funds the task.
3. A subscription task never silently falls back to a screenshot when the bot-admin setup is expected.
4. A view task never claims reading proof.
5. A Premium flag never substitutes for a boost check.
6. A join request never substitutes for membership.
7. A screenshot never substitutes for a cryptographic/API proof when such proof is available.
8. No invented Bot API methods.
9. `allowed_updates` is explicit and tested.
10. Every handler is idempotent because Telegram delivery is at-least-once.

---

## 7. Telegram acceptance checklist

- [x] Bot API 10.4 / aiogram 3.32.0 verified.
- [x] `getChatMember` admin requirement documented.
- [x] `my_chat_member` pause/resume documented.
- [x] `message_reaction` conditions and anonymous limitation documented.
- [x] `getUserChatBoosts` admin requirement documented.
- [x] `channel_post` and no-history limitation documented.
- [x] Stars invoice/pre-checkout/successful/refund/`/paysupport` documented.
- [x] Web App `initData` validation documented.
- [x] Deep-link 64-character limit documented.
- [x] Rate limits and `429` documented.
- [x] No country/timezone assumption.
- [x] No screenshot overclaim.
- [ ] Live staging verification with a real bot (later phase).

---

## 8. Phase 4 implementation record

### 8.1 Update subscription

`allowed_updates` is explicit: `message`, `callback_query`, `my_chat_member`. `my_chat_member` is handled from the bot's own membership update, not from user membership updates.

### 8.2 Membership interpretation

| `getChatMember` status | `is_member` | Channel | Group |
|---|---|---|---|
| `member` | any | pass | pass |
| `administrator` | any | pass | pass |
| `creator` | any | pass | pass |
| `restricted` | `true` | pass | pass |
| `restricted` | `false` | not subscribed | not admitted |
| `left` | — | not subscribed | join request/unverified |
| `kicked` | — | not subscribed | not admitted |

A `left` status cannot prove whether a join request is pending. Phase 4 therefore never pays a group task on `left`; the user must retry after Telegram reports admitted membership.

### 8.3 Error classification

Classification uses the failing method plus the Bot API message:

| Condition | Class | Product result |
|---|---|---|
| `429` / `TelegramRetryAfter` | `rate_limited` | temporary retry message with `retry_after` |
| network exception | `network` | temporary retry message |
| 5xx / `TelegramServerError` | `server` | temporary retry message |
| chat missing / `peer_id_invalid` | `chat_not_found` | pause target, owner notice |
| bot kicked/not a member/blocked | `bot_removed` | pause target, owner notice |
| explicit rights/administrator failure | `bot_not_admin` | pause target, owner notice |
| invalid participant/user | `invalid_request` | no reward, attempt released |
| other 400/403/unknown | `unknown` | permanent failure, no reward |

A generic 400/403 is not automatically treated as permission loss. Temporary classes never pause a campaign, release a reservation, or turn into a successful completion.

### 8.4 Live verification status

No real bot token or controlled test chat was available. Live Telegram membership verification was **not executed**. All verification tests in this phase use injected/mocked gateway responses and are reported separately from live results. The manual staging checklist is in `docs/TEST_PLAN.md` §15.

### 8.5 Private invite links

Bot API cannot discover a private chat without an invite link or prior context. Phase 4 does not call `createChatInviteLink` and does not expose stored invite links in buttons or logs. Targets whose URL is a `/+…` or `/joinchat/…` link are shown without an Open button.

---

## 9. Phase 5 implementation record

### 9.1 No reading signal

The Bot API still exposes no trustworthy "this user read this post" event. A `message` update is delivered to the bot, not a read receipt for another channel's post; `getChatMember` says nothing about reading; and message-view counters are aggregate and anonymous. Phase 5 therefore implements a **timed confirmation**:

- the card and confirmation copy say explicitly that Telegram provides no reading receipt;
- the reward is paid for pressing `I Viewed It` after the server-side delay, not for proof of reading;
- no advertiser-facing or user-facing label claims "verified view".

### 9.2 Persisted timer

`confirm_after`, `started_at`, and `expires_at` live in PostgreSQL. All attempt, gate, confirmation, settlement, expiry, and release decisions use `clock_timestamp()` (not transaction-start `now()`), because row locks can be held while the wall clock advances. A handler never sleeps, and no client-supplied timestamp is accepted. Redis is not used as the timer source of truth. Tests inject a fixed clock; production wiring does not accept a caller-supplied clock or `now` argument.

### 9.3 Callback authentication

The confirmation callback (`vc`) carries the attempt ID, a 16-hex HMAC token, the page, and an issue timestamp. The token is `HMAC-SHA256` over `view_confirm:v1:<attempt_id>:<user_id>:<nonce>:<issued>` using the configured `VIEW_CONFIRM_SECRET`, truncated to 16 hex characters, and verified with `hmac.compare_digest()`. The Telegram owner is not stored in the payload; the service derives it from the authenticated update and checks it against the attempt. The packed callback remains under Telegram's 64-byte limit. Freshness uses the existing 900-second callback window with 60 seconds of permitted future skew, and the application service re-checks the issue time against `clock_timestamp()` before any status, settlement, or release branch; the handler-level check is only an early rejection. The HMAC also binds the issue time, so an edited timestamp fails. A missing secret fails closed. The nonce, token, and secret are never logged or rendered as page text.

### 9.4 Public post targets only

Only `http(s)://t.me/<public_username>/<message_id>`-shaped links are accepted. Invite links (`/+…`, `/joinchat/…`), `/c/…` links, fragments, embedded credentials, non-standard ports, and non-Telegram hosts are rejected before listing and before Start. Such targets are never exposed as buttons, page text, or logs.

### 9.5 Live verification status

No real bot token or controlled test chat was available. Live Telegram view-post interaction was **not executed**. All view-post flow tests use mocked Telegram handlers and the real PostgreSQL/Redis test services; they are reported separately from live results. The manual staging checklist is in `docs/TEST_PLAN.md` §16.2.

---

## 10. Phase 6 implementation record

### 10.1 Reaction updates

- `message_reaction` is delivered only when the bot is an administrator in the chat **and** the deployment explicitly requests the update type. Phase 6 adds `TELEGRAM_ALLOWED_UPDATES` with `message` and `callback_query` mandatory and `message_reaction` present by default.
- Removing `message_reaction` from the list does not break existing categories. It hides automatic reaction tasks and makes their Start fail closed with a localized explanation. Manual reaction tasks remain available.
- Only personal `MessageReactionUpdated` updates with a real `user` are accepted. `actor_chat` updates are anonymous and ignored. `MessageReactionCountUpdated` is registered only to log that it is ignored; it never settles anything.
- A reaction removal arrives as an empty `new_reaction`. It never settles, even when `old_reaction` contained an allowed value.
- Telegram can deliver duplicate or out-of-order updates. Settlement uses `task_attempt_settlement:{attempt_id}` and returns the existing completion, so no second reward is posted.
- The update's Telegram `date` must not precede the attempt's persisted `started_at` at Telegram's whole-second precision. A same-second event is accepted by explicit policy because sub-second ordering is unavailable; a missing, naive, or non-datetime value fails closed.
- A durable per-attempt watermark (`last_update_id`, `last_event_at`, `last_outcome`) is written for matched, removed, and mismatched events while the attempt is active. A later event with a lower or equal `Update.update_id` cannot settle, even after a newer removal.
- The target message is resolved from `target_message_id` or from a public `t.me/<username>/<message_id>` post URL at event time. The bot does not invent a `getChatHistory` call.

### 10.2 Bot actions

- The Bot API does not expose another bot's private chat history, button presses, or completed actions. Phase 6 therefore implements **manual screenshot review only**.
- No `BOT_TOKEN`, API key, or third-party integration field is accepted. No automatic bot-action verifier is registered.
- A screenshot is not cryptographic proof. The card and review copy say so, and the completion is labelled as manually reviewed.
- Live testing of a third-party bot action was not possible and is not claimed.

### 10.3 Web App `initData`

- HMAC-SHA256 validation follows Telegram's documented scheme: `secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token)`, then `HMAC_SHA256(key=secret_key, msg=data_check_string)`. Only `hash` is excluded; the comparison is constant time.
- `auth_date` is bounded against the PostgreSQL clock: maximum age 300 seconds, permitted future skew 60 seconds. The value is not trusted as a client clock.
- The service validates the Telegram user, attempt ownership, task type, task id, declared Web App mode, stored nonce, nonce issue time, 15-minute nonce TTL, attempt status, expiry, and replay state.
- The nonce is stored in `task_attempts.verifier_payload.web_app` and marked used before settlement. A replay is rejected; a settled attempt returns the existing completion only with a valid attestation.
- `initData` proves identity and payload integrity, not an arbitrary business action. Automatic settlement additionally requires an HMAC-SHA256 attestation signed with `WEB_APP_ATTESTATION_SECRET` and bound to the attempt, task, Telegram user, nonce, `completed` result, issue/expiry window, and unique event id. It is verified against the PostgreSQL clock before nonce consumption. Expiry is inclusive: a token is rejected when the current PostgreSQL second equals `expires_at`. The result records `business_action_attested=true` only after that check.
- No production Mini App or HTTP endpoint is deployed in Phase 6. `WEB_APP_ENABLED` defaults to `false`; automatic Web App tasks are hidden and rejected by preflight unless enabled, the bot token is configured, and the attestation secret is configured. Only explicitly declared manual tasks are listed.
- Live Mini App validation was not executed because no Mini App endpoint or bot token was available.

### 10.4 Premium Boost

- `getUserChatBoosts(chat_id, user_id)` requires administrator rights in the target chat. The handler confirms the bot's status before calling it; preflight alone cannot prove live permission.
- `is_premium` is an eligibility filter only. A Premium user with no boost fails.
- An empty `boosts` array is a successful "no active boost" result and keeps the attempt open for retry.
- `TelegramForbiddenError`, `TelegramBadRequest`, `TelegramRetryAfter`, network, server, and unknown failures are classified. None of them settle, and none silently switch the task to manual.
- Manual boost tasks never call the API.
- Live boost verification was not executed; no bot token or boosted test channel was available.

### 10.5 Manual evidence

- A screenshot or document is stored as a `task_submissions` row with `pending_review`, `file_id`, `file_unique_id`, task/attempt/user ids, timestamp, and an optional bounded caption.
- The submission transaction writes a `notification_outbox` row for the owner with localized submission/task/performer context and approve/reject buttons. The existing worker delivers the actual photo/document and retries failures. The file reference is never printed in captions, messages, or logs. The approve/reject keyboard is attached only to a successfully delivered photo/document. If the media send fails or the reference is missing/invalid, the submission id and error type are logged and the original notification fails, staying in the outbox retry/dead-letter path; it is not marked delivered and no text-only prompt with decision controls is sent.
- The reservation stays held until the owner or an admin/moderator approves or rejects. The performer cannot review their own evidence.
- Rejection requires a reason code. Approval settles once and links `task_completions.submission_id`; rejection releases once.
- Screenshots are not cryptographic proof and are never described as such.

### 10.6 Live verification status

No bot token, controlled public test chat/channel, boosted test channel, or Mini App endpoint was available. Reaction delivery, `getUserChatBoosts`, and live `initData` validation were **not executed** against Telegram. The automated suite uses mocked Telegram adapters with real PostgreSQL and Redis; the manual staging checklist is in `docs/TEST_PLAN.md` §17.2.

---

## 11. Phase 11 implementation record — mandatory subscription

### 11.1 What the Bot API can and cannot prove

- `getChat` resolves a public `@username` or a numeric chat id, but **not** an invite token. A private invite link cannot be used as an add target; the owner must add the bot first and supply the real chat id, or wait for `my_chat_member` discovery.
- `getChatMember` returns the participant's status. `creator`, `administrator`, and `member` are positive. `restricted` is positive only when `is_member=true`; `restricted` with `is_member=false`, `left`, and `kicked` are negative. A `pending_request` is only reported when the API supplies evidence; it is never inferred from an error.
- `getBotChatMember` proves whether the bot is an administrator. Losing that right makes membership checks unreliable; the resource is marked unusable until an explicit check succeeds again.
- A 429 carries `retry_after`. Network and server errors are temporary and must not be converted to "not subscribed". `chat not found` / bot removed are access problems, not participant failures.
- `my_chat_member` is best-effort and can arrive late, duplicated, or out of order. It is treated as a metadata signal, not as proof that every member check will succeed.
- The bot cannot revoke a private invite link it has stored or replaced. Revocation is a manual owner action in Telegram.

### 11.2 Live verification status

Live Telegram calls for `getChat`, `getChatMember`, `getBotChatMember`, private invite joins, and `my_chat_member` delivery were **not executed** in Phase 11. Tests used a fake gateway against real PostgreSQL and Redis. No live success is claimed.
