# PR Point — Security (Phase 0)

**Status:** Approved security model — partially implemented  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (9 December 2026):** Implemented: secret-free settings summary, log redaction, fail-closed startup checks, financial constraints/triggers, transaction boundaries, callback ownership/staleness checks, Redis rate limiting, channel/group verification, timed view-post confirmation with HMAC and database-clock freshness, personal-only reaction verification, manual screenshot review with owner/moderator authorization, Web App `initData` HMAC/nonce validation, fail-closed Premium Boost checks, advertiser campaign preflight for target existence/access/admin rights, task-type URL validation, explicit verification-mode selection, cheque code HMAC lookup/AES-GCM storage with versioned HKDF-derived keys, atomic row-locked cheque claims/refunds, and Telegram Stars top-ups with XTR invoices, pre-checkout validation, charge-id settlement guards, a `refund_escrow` refund saga, evidence-based refund reconciliation, fee waivers, and `/paysupport`. Not implemented: least-privilege database roles, a full admin/moderator authorization surface, invite-link encryption at rest, online re-encryption of already-stored cheque ciphertext, incident tooling, automatic submission escalation, the multi-day retention hold, and an admin/support refund UI.

---

## 1. Security objectives

1. Prevent unauthorized or duplicate movement of Points.
2. Prevent privilege escalation through callbacks, client data, or admin impersonation.
3. Protect secrets, bearer cheque codes, payment data, and personal data.
4. Keep financial state recoverable and auditable.
5. Fail closed for financial operations when integrity is uncertain.
6. Limit blast radius if the bot token, a worker, or an admin account is compromised.
7. Preserve user trust through honest verification claims and clear support routes.

---

## 2. Threat model

| Threat | Impact | Primary controls |
|---|---|---|
| Forged/duplicate Telegram callback | Duplicate credit/action | Server-side authorization; domain idempotency; ledger keys; stale-callback handling |
| Duplicate update delivery | Duplicate settlement | Unique idempotency keys; unique constraints; status checks |
| Last-budget-slot race | Overspend | Row locks/conditional updates; escrow invariant |
| Concurrent cheque claims | Over-claim | `FOR UPDATE`; unique claim; activation count predicate |
| Self-completion | Fake earnings | Owner/performer check at eligibility and settlement |
| Self-referral / referral cycles | Reward abuse | Bind only once; self/cycle checks; one reward per completion |
| Screenshot reuse | Fraud | `file_unique_id` signals; review; rate limits; no conclusive-proof claim |
| Payment payload manipulation | Free Points | Immutable server order; payload/amount/currency/user/expiry validation |
| Pre-checkout credit | Free Points | Credit only on `successful_payment` |
| Duplicate successful payment | Double credit | Unique charge ID; order status; idempotency |
| Web App `initData` forgery/replay | Free completion | HMAC/Ed25519 validation; `auth_date`; nonce; replay table |
| Third-party integration key leak | Unauthorized completions | Scoped keys; hashing; rotation; revocation; signature/timestamp/nonce |
| Admin account compromise | Financial/data damage | Telegram ID allowlist; server-side role; audit; dual control for large adjustments |
| Bot token leak | Full bot takeover | Secret manager; rotation; minimal permissions; monitoring |
| Permission loss | Stuck/incorrect tasks | `my_chat_member`; pause; owner resume |
| DB/Redis outage | Data loss/downtime | Fail closed; backups; no in-memory money |
| SQL injection | Data breach | ORM/parameterized queries; no raw interpolation |
| Log leakage | Secret/PII exposure | Redaction; structured logging; access control |
| Cheque code leakage | Theft | Opaque code; hash; encryption; no logging; rate limits |
| Screenshot/PII leakage | Privacy harm | Access control; retention; purge; no public links |
| Backup theft | Data breach | Encryption at rest; offsite access control; tested restore |
| Chargeback/dispute | Accounting loss | `support_review`; compensating entries; no negative user balance |
| Unfunded referral payables | Unpaid obligations | Funded marketing budget; accrual; monitoring and alert |

---

## 3. Authorization

### 3.1 Server-side only

- Every role/ownership check is performed in the application service, inside the transaction where possible.
- Callback data, FSM data, and client payloads never grant authority.
- A user cannot complete or review their own task/submission.
- A campaign owner can review only submissions for their own campaign.
- A moderator can review escalated/assigned items; an admin can override with audit.
- Admin actions re-check the actor's current role from the database, not a cached claim alone.

### 3.2 Admin authentication

- Admin identity is a Telegram user ID on an allowlist plus a server-side role (`admin`/`moderator`).
- The allowlist and roles are configuration/DB data, not callback data.
- Destructive/financial admin actions require:
  - an explicit confirmation step;
  - a reason;
  - an audit row with actor, entity, before/after safe state, timestamp;
  - idempotency key for financial adjustments.
- Large adjustments (default threshold: 100,000 Points) require a second admin approval.
- Support role cannot edit balances.
- Session-like admin state uses short-lived FSM data; no long-lived elevated token in chat.
- If an admin is removed from the allowlist, the next request is denied; in-flight operations re-check role.

### 3.3 User restrictions

- `restricted` and `suspended` states are enforced server-side on every sensitive action, not just hidden in UI.
- Suspended users cannot create campaigns, claim cheques, top up, or submit tasks.
- Existing attempts/submissions may finish only if policy explicitly allows; otherwise close/release.

---

## 4. Secrets management

### 4.1 Secret inventory

| Secret | Storage | Rotation |
|---|---|---|
| Bot token | Environment/secret manager | Rotate via BotFather; redeploy; revoke old |
| Webhook secret token | Environment/secret manager | Rotate with webhook reset |
| Database password | Secret manager | Rotate with DB role update |
| Redis password/TLS key | Secret manager | Rotate with Redis config |
| Cheque lookup key | Secret manager, versioned | Add a new `CHEQUE_KEYS` version, switch active, retain old versions until no cheque depends on them |
| Cheque code encryption key | Secret manager, versioned | Same rotation; old ciphertext stays decryptable with its retained version, but historical rows are not re-encrypted online |
| Integration API keys | Hashed in DB; plaintext shown once | Rotate/revoke per integration |
| Admin/support session secret | Secret manager | Rotate on compromise |
| Backup encryption key | Secret manager/offline | Rotate with re-encryption plan |

### 4.2 Rules

- Never commit secrets to Git.
- Never log secrets, tokens, full cheque codes, raw `initData`, invite links, or integration keys.
- `.env.example` contains placeholders only.
- Secrets are injected at runtime; containers do not bake them into images.
- Production and staging use different bot tokens, DBs, Redis, and keys.
- Access to secrets is least-privilege and audited where the platform supports it.
- A secret leak triggers rotation and an incident review, not just deletion from logs.

### 4.3 Cheque code handling

- Generate 20 random bytes with `secrets.token_bytes` and encode them as lowercase, unpadded base32 (32 characters). `cheque_` plus the code is 39 characters, inside Telegram's 64-character `A-Za-z0-9_-` start-payload limit.
- Derive three 32-byte keys per version with HKDF-SHA256 and distinct `lookup`, `ciphertext`, and `claim-token` info labels. Never reuse one derived key for another purpose.
- **Version 0** is the original format. Its keys are derived only from `CHEQUE_SECRET` using the original labels, so rows and links issued before versioning remain valid. **Versions 1–65535** come from the JSON `CHEQUE_KEYS` map. Their HKDF `info` and AES-GCM associated data include the version, so the same secret accidentally supplied for two versions still derives different keys.
- `CHEQUE_ACTIVE_KEY_VERSION` selects the version for newly created cheques. It must exist in `CHEQUE_SECRET` (0) or `CHEQUE_KEYS`; startup fails otherwise. There is no default production key. A missing secret disables cheque operations rather than falling back.
- Store `HMAC-SHA256(lookup_key, code)` in `cheques.code_hash`, AES-256-GCM `nonce || ciphertext` in `cheques.code_ciphertext`, and the version in `cheques.code_key_version` (legacy rows default to 0). Decrypt only for the creator's own cheque screens and always with the row's stored version. Active and partially claimed cheques require that version so their shareable link can be shown; terminal cheques remain inspectable without the code after retirement.
- The claim button carries a 24-character HMAC token bound to `(cheque_id, user_id, issued)`; the bearer code never appears in callback data. Retained versions can validate a short-lived token issued just before rotation.
- New deep links for non-zero versions add a non-secret hint: `cheque_<version>_<code>`. Version-0 links keep the original `cheque_<code>` format. If a hinted link names a version this process does not have, the user gets a controlled key-unavailable error. An unhinted legacy link must test every retained digest; if the old key is gone it fails closed as “not found” because the row cannot be identified without that key.
- Use constant-time comparison for claim-token checks and row-digest verification. Never log the code, hash input, ciphertext, claim token, full deep link, key material, or derivation input.
- Rate-limit claims. Phase 8 enforces `RATE_LIMIT_CHEQUE_CLAIM_PER_MINUTE` (default 10) per Telegram user and fails closed if Redis is unavailable. The per-hour per-user and per-hour per-cheque buckets described in section 7 remain unimplemented; that is a residual abuse risk, not a money-integrity gap. Claim capacity, row locks, self-claim and duplicate checks still apply.

#### Rotation and retirement

1. Generate a new random secret and add it under a new unused version in `CHEQUE_KEYS`. Deploy with all old versions still present and the active version unchanged.
2. Change `CHEQUE_ACTIVE_KEY_VERSION` to the new version and deploy. New cheques use it; old rows keep their stored version.
3. Keep every retained version configured until no outstanding cheque can be claimed or its code re-displayed. Retiring a key is safe only when its version has no `active` or `partially_claimed` rows and no FSM claim preview or callback can still reference it (wait at least the 15-minute callback staleness window after the last such row closes).
4. Check before removal:

   ```sql
   SELECT code_key_version, count(*)
   FROM cheques
   WHERE status IN ('active', 'partially_claimed')
   GROUP BY code_key_version
   ORDER BY code_key_version;
   ```

   Every version returned must remain configured. Never remove a version based only on this query while a wizard preview or claim callback is in flight.
5. Removing a version with dependent rows is a controlled failure for hinted links and for active/partially claimed creator detail screens. Terminal `fully_claimed`, `cancelled`, and `expired` details remain readable without the code or a deep link; unhinted legacy links fail as “not found”. It never guesses another key or returns plaintext from a failed authentication tag.
6. Online re-encryption of historical rows is **not** implemented. If a key is believed compromised, rotate, retain the old key only as long as necessary for outstanding claims, then reissue affected cheques rather than assuming the old ciphertext is safe forever.

### 4.4 Private invite links

Private channel/group invite links are bearer secrets. Anyone holding the link can join until it is revoked.

- Store only `invite_link_ciphertext` (AES-GCM) plus a keyed `invite_link_fingerprint`; never a plaintext column.
- Decrypt only for the owner's own settings screen and for an `admin` role; log the reveal as an audited action.
- Admin/support UI always masks the link (`https://t.me/+••••••••`) and requires an explicit reveal.
- Never include a full invite link in application logs, error messages, analytics, outbox payloads, crash reports, or support exports.
- Restrict invite-link access by owner and role; a moderator cannot reveal another owner's link.
- Replacement workflow: generate/obtain a new link, store it, write an audit row, and attempt to revoke the old Telegram invite link. If revocation fails, instruct the owner to revoke it in Telegram and mark the old link as compromised.
- If a link is exposed, treat it as a security incident and rotate it; do not attempt to "hide" the leak by deleting logs.
- Links are sent to the owning user only on explicit request, never in a group chat or a forwarded broadcast.

---

## 5. Web App and integration security

### 5.1 Telegram Mini App `initData`

- Validate `hash` with HMAC-SHA256 as documented; compare in constant time.
- Validate `auth_date` freshness (default 5 minutes).
- Validate Telegram user ID, task ID, nonce, and action result server-side.
- Store nonce with a single-use TTL (default 15 minutes) and reject replays.
- Never trust client-supplied `user_id`, `is_completed`, `points`, or task result.
- For third-party validation, use Ed25519 with Telegram's published public key; do not share the bot token.
- Serve the Web App/API only over HTTPS.
- Restrict CORS to the configured Web App origin; no wildcard with credentials.
- Do not put secrets in frontend code or URLs.

### 5.2 Bot-action integrations

- Automatic verification requires a documented, authenticated server-to-server integration from the destination bot.
- Issue a scoped key per integration; store only a hash.
- Require a timestamp and nonce; reject stale/replayed requests.
- Prefer HMAC request signatures over static bearer keys where possible.
- Allow revoke/rotate without redeploying PR Point.
- Encrypt any integration secret at rest; mask in UI; never log.
- Rate-limit and audit every callback.
- A missing/invalid integration falls back to manual review only if the task was declared manual; do not silently change verification mode.

### 5.3 Webhook

- Use HTTPS with a valid certificate.
- Set Telegram `secret_token` and verify `X-Telegram-Bot-Api-Secret-Token` on every request.
- Reject requests with wrong/missing secret before parsing business payload.
- Deduplicate `update_id`; keep handlers idempotent.
- Do not expose admin/API endpoints without authentication.
- If multiple replicas, use a shared dedupe store/DB and idempotent processing.

---

## 6. Financial security

- All money movements go through the wallet/ledger service.
- No direct SQL balance edits, including by admins.
- Every financial operation has a stable domain idempotency key and a balanced transaction.
- Lock rows in deterministic order; re-check state inside the transaction.
- Enforce signed-balance rules with DB checks and service checks: user, campaign, attempt, cheque, refund escrow, fee revenue, marketing budget, and referral payable are never negative.
- Enforce campaign/cheque invariants with reconciliation jobs.
- Store fee policy snapshots; never recalculate history with new settings.
- Audit every refund, adjustment, reversal, and manual settlement.
- Alert on reconciliation drift; do not auto-fix balances.
- Refunds never create negative user balances; if insufficient, use `support_review`.
- Referral obligations are explicit: paid from funded `marketing_budget`, otherwise accrued in non-spendable `referral_payable` against `referral_expense`. No negative treasury and no user-balance financing.
- **External refunds are sagas.** Lock the order, reserve the refundable Points in `refund_escrow`, commit, then call `refundStarPayment` outside the transaction. Confirm → compensate; definitive rejection → release; unknown outcome → `reconciling` and reconcile with `getStarTransactions`. Never retry an unknown external refund blindly. Never hold a DB transaction across a Telegram call.
- A refund whose Points are already spent, or only partially reservable, goes to `support_review` with an audited admin decision. It never proceeds automatically.

---

## 7. Rate limits and abuse controls

Default limits (configurable; Redis token buckets):

| Action | Limit |
|---|---|
| `/start` / deep links | 10/minute per user |
| Callback queries | 60/minute per user |
| Task verification checks | 20/minute per user |
| Screenshot submissions | 10/hour per user (configurable; Phase 6 implementation) |
| Cheque claim attempts | 10/minute per user (implemented; configurable). The planned 20/hour per-user and 30/hour per-cheque buckets are not implemented. |
| Campaign creation | 5/hour per user |
| Support tickets | 5/hour per user |
| Admin broadcasts | Throttled per Telegram limits; explicit confirmation |
| Integration callbacks | Per-key quota; reject bursts |

Rules:

- Rate limits are ephemeral (Redis) but enforced server-side.
- If Redis is unavailable, fail closed for sensitive/financial actions with a safe retry message; do not allow unlimited attempts.
- On Telegram `429`, respect `retry_after`.
- Detect repeated invalid callbacks/cheque codes and log a safe event; escalate after threshold.
- Velocity checks: too many completions per user/task/time window, many cheques claimed, many campaign creations.

---

## 8. Screenshot and evidence security

- Store Telegram `file_id`, `file_unique_id`, task/attempt/user, timestamp, caption.
- Access restricted to the campaign owner, assigned moderator/admin, and support with a ticket.
- Never expose a public URL or a bot-token-bearing file URL.
- Use `file_unique_id` to surface duplicate evidence; do not treat it as conclusive.
- Retention: default 90 days after final decision; purge file IDs/captions; keep financial metadata.
- If an open dispute/support ticket references evidence, retain until resolution plus policy period.
- Do not log screenshot contents or file URLs.
- Do not accept arbitrary external image URLs as evidence; only Telegram file IDs from the bot's upload flow.

---

## 9. Data protection and privacy

### 9.1 Data minimization

Store only:

- Telegram ID, username, first/last name (for display);
- locale and locale source;
- user-declared country and selection time;
- Premium flag (eligibility);
- Points/ledger/campaign/cheque/order data;
- moderation/support records;
- technical logs with safe identifiers.

Do not collect:

- IP addresses, device fingerprints, precise geolocation;
- phone numbers (unless explicitly needed and consented; not in v1);
- private chat contents;
- third-party bot tokens (until a defined integration exists).

### 9.2 Retention

| Data | Default retention |
|---|---|
| Financial/ledger records | Indefinite (legal/accounting; pseudonymized if user anonymized) |
| Screenshots/evidence | 90 days after final decision |
| Support tickets | 1 year after closure |
| Reports/moderation | 1 year after resolution |
| Admin audit logs | 1 year (longer for financial actions) |
| Notification outbox | 90 days sent, 180 days dead |
| Application logs | 90 days |
| Processed updates | 30 days |

Publish the privacy policy and deletion/anonymization rules. Anonymization must not delete financial records needed for accounting; it removes/obfuscates profile fields.

### 9.3 Anonymization

Block until:

- available balance is zero;
- no active campaign/cheque/order/attempt;
- no pending review/dispute;
- referral carry resolved or zeroed by policy.

Then:

- replace username/name with null/tombstone;
- keep `telegram_id`? If privacy requires deletion, replace with a pseudonymous ID and keep a mapping only if legally required; document the choice. Default: retain `telegram_id` for fraud/legal retention but mark anonymized, or hash it if policy requires.
- keep ledger/audit rows with the internal user ID.

The exact legal basis/retention must be reviewed before launch.

### 9.4 Backups

- Encrypt backups at rest.
- Restrict access; separate credentials from the app.
- Daily backups; retain 14 daily, 8 weekly, 12 monthly (configurable).
- Test restore before launch and periodically thereafter.
- Never restore production data into a development environment with real user data; anonymize.

---

## 10. Logging and monitoring

### 10.1 Structured logs

- JSON logs with timestamp, level, event code, correlation ID, safe entity IDs.
- Stable English event codes; no localized UI text in logs.
- Redact:
  - bot token, payment secrets, integration keys;
  - full cheque code/deep link;
  - raw `initData`;
  - invite links;
  - full Telegram update payloads containing personal data;
  - screenshot URLs.
- Access to logs is restricted and audited.

### 10.2 Security events to alert on

- reconciliation drift > 0;
- duplicate charge/settlement attempts above threshold;
- repeated invalid callbacks/cheque codes;
- admin role changes and large adjustments;
- bot token invalid/unauthorized;
- webhook secret failures;
- unusual outbox/worker failures;
- DB/Redis auth failures;
- backup failures;
- marketing budget exhaustion or accrued referral payables above threshold;

### 10.3 Correlation

Use a correlation ID per update/job/payment event to trace logs, ledger transactions, outbox rows, and audit entries without exposing secrets.

---

## 11. Database and infrastructure security

- PostgreSQL/Redis on a private network; no public ports.
- Separate DB roles: migration role (DDL), app role (DML, least privilege), read-only analytics role.
- No app superuser.
- TLS for DB/Redis if supported and if traffic crosses hosts; at minimum private network isolation.
- Parameterized queries only; no string interpolation into SQL.
- Migrations reviewed and applied as a release step; backups before destructive changes.
- Containers run as non-root, read-only root filesystem where practical, no privileged mode.
- Pin image digests; scan images for vulnerabilities.
- Keep dependencies updated through a controlled lockfile process; review security advisories.
- Reverse proxy/TLS for webhook/API; secure headers; request size limits.
- Health endpoints do not expose secrets/internal topology.

---

## 12. Incident response

### 12.1 Scenarios and first actions

| Scenario | Immediate actions |
|---|---|
| Bot token leak | Revoke/rotate token; stop bot if needed; audit recent actions; notify owner; postmortem |
| Admin compromise | Remove role/allowlist; rotate secrets; audit actions; reverse unauthorized financial changes via compensating entries |
| Ledger drift | Freeze affected settlements/escrow operations; investigate; do not auto-edit; post a documented correcting transaction |
| Payment anomaly | Move orders to `support_review`; verify charges; contact Telegram support if needed; no duplicate credit |
| Cheque code leak | Rotate pepper/key version; monitor claims; cancel unused cheque if warranted |
| Data breach | Contain; rotate credentials; assess scope; notify per policy/law; preserve logs |
| DB/Redis outage | Fail closed financially; restore service; verify reconciliation; replay outbox |
| Backup failure | Alert; fix; run restore test; do not deploy without a recent verified backup |

### 12.2 Postmortem

- Timeline, root cause, affected records, financial impact, containment, corrective actions, owner, due date.
- Update tests/runbooks to prevent recurrence.
- Do not hide incidents in logs or rewrite history.

---

## 13. Secure defaults

- Deny by default for admin/integration endpoints.
- Financial operations fail closed on DB/Redis ambiguity.
- Supported locales/countries are allowlists, not arbitrary input.
- No debug mode or stack traces in production.
- No wildcard CORS.
- No public DB/Redis.
- No secrets in `.env.example`, Git, logs, callbacks, screenshots, or user-facing errors.
- No direct balance edits.
- No silent fallback from automatic verification to manual; the mode is declared before funding.
- No auto-approval of pending screenshots on timeout.

---

## 14. Security acceptance checklist

- [x] Threat model covers financial, Telegram, Web App, admin, and infrastructure risks.
- [x] Server-side authorization rules defined.
- [x] Admin dual control and audit defined.
- [x] Secret inventory and rotation defined.
- [x] Cheque code protection defined.
- [x] Web App/integration validation defined.
- [x] Rate limits defined.
- [x] Screenshot/privacy retention defined.
- [x] Logging redaction defined.
- [x] Backup/restore and incident response defined.
- [x] Secure defaults defined.
- [ ] Implementation, penetration test, and restore drill (later phases).

---

## 15. Phase 6 implementation record

### 15.1 Reaction authorization

- Automatic reaction tasks are listed only when the deployment requests `message_reaction` in `TELEGRAM_ALLOWED_UPDATES`; otherwise they are hidden and Start fails closed.
- The bot also confirms it is an administrator in the target chat before Start creates an automatic reaction attempt.
- Only personal updates with a real `user` are accepted. Anonymous `actor_chat` and aggregate `message_reaction_count` updates never settle.
- The event must carry a non-empty `new_reaction` that matches the configured set. Removal, mismatch, unknown, duplicate, and out-of-order events never produce a second reward.
- The event's Telegram `date` must be at or after the persisted `TaskAttempt.started_at` second. Telegram reports whole seconds, so the same-second window is accepted explicitly; a naive, missing, or non-datetime timestamp fails closed. `Update.update_id` must be a positive integer.
- The active attempt row is locked with `SELECT ... FOR UPDATE`. A bounded watermark (`last_update_id`, `last_event_at`, `last_outcome`) is stored in `verifier_payload` for matched, removed, and mismatched events before returning. A lower or equal `update_id` cannot settle, even after a newer removal.
- Target chat/message, attempt ownership, active status, and expiry are validated before settlement. Settlement still runs only through `SettlementService`.

### 15.2 Manual submission authorization

- Evidence can be submitted only for an active attempt on a task declared `verifier_mode=manual` and one of the four Phase 6 task types. Automatic tasks are never downgraded.
- The performer is resolved from the authenticated Telegram update, not from callback payload data.
- Review requires the campaign owner, admin, or moderator. The performer is not authorized to approve their own evidence.
- Approval and rejection are serialized by `SELECT ... FOR UPDATE` on the submission; a second reviewer sees the terminal status and cannot post again.
- Review callbacks are valid for up to 24 hours (the maximum attempt TTL), not the 15-minute navigation window, so an owner can act after seeing the notification. Authorization and attempt-expiry checks remain authoritative; a stale button cannot bypass them.
- Rejection requires one of the fixed reason codes. Notes and captions are length-bounded.
- Approval passes the `submission_id` into settlement so the completion is traceable to the reviewed evidence.
- The submission transaction inserts a durable `notification_outbox` row with localized submission/task/performer context, the approve/reject keyboard, and the photo/document reference. The existing outbox worker delivers it with retry/dead-letter handling. The file reference is never written to captions, messages, or logs. The approve/reject keyboard is attached only to a successfully delivered photo/document. On media failure, the submission id and error type are logged and the original notification fails, staying in the outbox retry/dead-letter path; it is never marked delivered and never downgraded to a text-only prompt with decision controls. A missing or invalid file reference fails closed the same way.

### 15.3 Web App `initData` and nonce

- The HMAC is computed exactly as Telegram documents; `hash` is the only excluded field. Duplicate or empty query keys are rejected as ambiguous.
- The comparison uses `hmac.compare_digest()`.
- `auth_date` is checked against the PostgreSQL clock: 300 seconds maximum age and 60 seconds future skew by default.
- The Telegram user must match the attempt owner. The attempt must belong to a `WEB_APP` task in `WEB_APP` mode.
- The nonce is random, bound to one attempt, compared in constant time, single-use, and expires after 15 minutes. Consumption is persisted before settlement.
- A settled attempt returns the existing completion instead of crediting again, but only after a valid attestation for that attempt.
- `initData` is treated as identity/integrity only. Every successful response additionally requires an HMAC-SHA256 attestation signed with `WEB_APP_ATTESTATION_SECRET` and bound to the attempt, task, Telegram user, nonce, `completed` result, issue/expiry window, and unique event id. It is verified against the PostgreSQL clock before nonce consumption, status branches, or settlement. Expiry is inclusive: a token is rejected when the current PostgreSQL second equals `expires_at`. The verifier result records `business_action_attested=true` only after that check.
- `WEB_APP_ENABLED` defaults to `false` because no production integrator endpoint exists. Automatic Web App tasks are hidden and rejected by preflight unless enabled, the bot token is configured, and the attestation secret is configured.
- Raw `initData`, the bot token, nonces, and the attestation secret are never logged. `safe_summary()` reports only whether the secret is set.

### 15.4 Premium Boost

- `is_premium` is never used as boost proof.
- `getUserChatBoosts` is called only for automatic tasks after the bot's administrator status is confirmed.
- Permission, missing-chat, rate-limit, network, server, and unknown errors are classified and never settle. They do not downgrade the task to manual.
- An empty result is a successful "no boost" answer and keeps the attempt open.
- Premium Boost also supports an explicit manual mode. The advertiser chooses automatic or manual in the wizard; manual tasks use the existing screenshot submission and owner/moderator review path, need no bot administrator rights, and are never silently upgraded to automatic. An explicit manual choice is persisted and shown in the preview.

### 15.5 Screenshot rate limit and evidence

- The screenshot upload path is guarded by a configurable Redis fixed window (default 10/hour per user) and fails closed.
- Only Telegram `file_id`/`file_unique_id` values from the bot's own upload flow are stored; no external image URL is accepted.
- Captions are trimmed and length-bounded (default 500 characters).
- Evidence is not exposed as a public URL. Review is authorized server-side.
- Screenshots are not described as cryptographic proof.

### 15.6 Verified results

- `uv lock --check`, `uv sync --frozen --all-extras`, Ruff check/format, Babel compile, `alembic upgrade head`, and `alembic check` passed on 29 November 2026.
- Full test suite: **256 passed** on Python 3.14.10 with real PostgreSQL 18.7 and Redis 8.10.3 (74.23 s final run).
- Concurrency subset: 23 passed, repeated four times.
- Live Telegram and Mini App security tests were **not executed**; no bot token, controlled chats, or Mini App endpoint were available. No CI pass is claimed.

### 15.7 Phase 6 correction pass (1 December 2026)

- `uv lock --check`, `uv sync --frozen --all-extras`, `ruff check .`, `ruff format --check .`, Babel compile (ru/en), `alembic upgrade head`, and `alembic check` passed.
- Full suite: **269 passed** on Python 3.14.10 with real PostgreSQL 18.7 and Redis 8.10.3 (84.49 s).
- The two Phase 6 concurrency tests passed on real PostgreSQL three consecutive times.
- New security regressions cover stale/same-second reaction timestamps, missing or invalid order data, durable removal/mismatch watermarks across sessions, durable outbox review-media delivery with fail-closed retry and no text-only approval, and attestation binding/tampering/expiry/missing-secret failures before nonce consumption.
- Live Telegram media forwarding, reaction delivery, and server attestation remain **not executed**; no bot token, controlled chat, or integrator endpoint was available. No CI pass is claimed.

### 15.8 Phase 6 final hardening (1 December 2026)

- A review notification no longer falls back to text with Approve/Reject controls. The keyboard is attached only to a successfully delivered photo/document. A media failure or missing/invalid reference raises a delivery error, leaves the original outbox row `failed`, and keeps it eligible for retry/dead-letter; the row is not marked `sent` and the submission stays `pending_review` with its reservation held.
- `WEB_APP_ATTESTATION` expiry is inclusive: a token is rejected when `expires_at` equals the current PostgreSQL second. The new regression exercises that exact boundary.
- Verification: `uv lock --check`, `uv sync --frozen --all-extras`, `ruff check .`, `ruff format --check .`, Babel compile (ru/en), `alembic upgrade head`, and `alembic check` passed. Full suite: **272 passed** on Python 3.14.10 with real PostgreSQL 18.7 and Redis 8.10.3 (87.82 s). The two Phase 6 concurrency tests passed three consecutive times.
- Live Telegram media forwarding, reaction delivery, and server attestation remain **not executed**; no bot token, controlled chat, or integrator endpoint was available. No CI pass is claimed.

---

## 16. Phase 7 security record — advertiser campaign management

### 16.1 Authorization and IDOR

- Every advertiser screen is reached from the authenticated Telegram update; the middleware resolves the internal user and locale.
- `get_campaign`, `pause`, `resume`, `cancel`, and `finalize_cancellation` filter by `owner_id` or compare it after locking. A campaign owned by another user is reported as `campaign_not_found`; no title, budget, target, or statistics leak.
- The list query always filters `Campaign.owner_id == owner_id` and paginates; it cannot enumerate other advertisers' campaigns.
- Callback data carries the owner's Telegram id. `is_valid_advertise` and `is_valid_wizard` reject a callback whose owner differs from the authenticated sender before any service call.

### 16.2 Callback forgery, replay, and staleness

- Advertiser and wizard callbacks include an `issued` Unix timestamp and use the shared 15-minute freshness window.
- Handlers reject stale callbacks and refresh the main menu instead of mutating state.
- Callback data is language-neutral and contains no secret, token, HMAC, or financial amount.
- Pause, resume, and cancel are idempotent in the service. Final confirmation is idempotent through the persisted unique `creation_key`, so a replayed Confirm cannot fund twice.
- Unknown callback actions or task-type values are rejected by the callback builders and validators.

### 16.3 Financial safety

- The advertiser never supplies a raw ledger entry, account id, or balance.
- Funding, refunds, reservations, releases, and settlements all go through `WalletLedgerService` with balanced integer entries and idempotency keys.
- Funding checks the locked owner balance before posting; an insufficient balance rolls back the draft, task, operation, ledger, and outbox rows.
- Cancellation refunds only unreserved campaign escrow. Active reservations remain in attempt escrow until settlement or release, so cancellation cannot double-pay or strand funds.
- The refund operation table and ledger idempotency key prevent duplicate refunds; concurrent cancellation and settlement serialize on the attempt/task/campaign locks.
- PostgreSQL is authoritative. Redis rate limits never decide a balance or a refund.

### 16.4 Input handling

- Targets are normalized for syntax first and checked live by preflight for chat-based task types.
- Channel/group URLs must be public `t.me`/`telegram.me` links without credentials, fragments, invite paths, short `/c/` paths, or extra path segments. `view_post` keeps strict public-post validation; `bot_action` accepts only public bot usernames; Web App targets require HTTPS.
- Chat-based task types require the numeric Telegram chat id used for membership/boost checks; the wizard does not invent a chat id from a username.
- Web App automatic mode is offered only when `WEB_APP_ENABLED`, a bot token, and an attestation secret are configured. In other cases manual review is an explicit choice, never a silent downgrade.
- Instructions, title, country list, gross cost, budget, and retention are bounded and validated before any database write.
- User text is rendered as plain text, never as Telegram HTML parsed from advertiser input.

### 16.5 Notifications

- Campaign activation, pause, resume, and cancellation notifications are inserted into the existing outbox in the same transaction as the state change.
- Each notification has a deterministic idempotency key; the outbox unique constraint prevents duplicate sends.
- Delivery failure leaves the outbox row retryable and never rolls back committed financial or lifecycle work.

### 16.6 Telegram preflight boundary

- `TargetPreflightService` performs `getChat` and `getChatMember` calls **outside** any database transaction, so slow Telegram responses cannot hold locks.
- It verifies target existence and access, numeric chat id, expected chat type, public URL/username consistency, administrator status where task type requires it, reaction-update availability for automatic reactions, and Premium Boost prerequisites.
- The returned approval carries task type, chat id, URL, verification mode, chat type, bot status, and check time. `confirm_draft` revalidates all of those against the persisted campaign and enforces a 10-minute TTL with a 2-minute skew before any funding entry.
- The approval is an ordinary in-process dataclass, **not** a cryptographically signed token. Its trust boundary is the revalidation inside the funding transaction; any caller that can fabricate an approval is already trusted application code.
- For automatic reaction and automatic Premium Boost, `confirm_draft` additionally requires `bot_status` to be `administrator` or `creator`. For manual Premium Boost (and manual reaction) that check is skipped because screenshots need an accessible target, not administrator rights.
- A missing adapter, missing approval, mismatch, stale approval, or Telegram failure leaves the campaign `draft`, posts no ledger transaction, and creates no task publication.
- If automatic Premium Boost preflight reports the bot is not an administrator, the campaign is not funded or published and the advertiser is returned to the verification step to choose manual explicitly; no silent downgrade occurs.
- Reacting or boosting manually still requires an accessible target but not administrator rights. Automatic reaction requires `message_reaction` updates; automatic Premium Boost requires admin access to `getUserChatBoosts`.

### 16.7 Verification and limitations

- `ruff check .`, `ruff format --check .`, Babel compile (ru/en), `alembic upgrade head`, and `alembic check` passed.
- Full suite: **327 passed** with real PostgreSQL 18.7 and Redis 8.10.3.
- Preflight unit tests use a fake `TelegramGateway`; the real `getMe` call succeeded once but the full live target flow (real channel/group admin checks, reaction updates, boost prerequisites) was **not executed**. No CI pass is claimed.
- Retention is informational only: no multi-day hold or enforcement exists in this phase.

---

## 17. Phase 8 security record — cheques

### 17.1 Threat model and controls

| Threat | Control |
|---|---|
| Guessing a cheque code | 160-bit random code; Telegram-safe opaque payload; keyed HMAC lookup; no sequential ids |
| Code leaking from the database or logs | No plaintext column; HMAC digest for lookup; AES-256-GCM for creator re-display; code/token never logged |
| Reusing a creator's callback in another account | Every cheque callback binds the Telegram id and issue time; handlers reject foreign owners and stale callbacks |
| Forging a claim button | Claim callback carries an HMAC token bound to `(cheque_id, user_id, issued)`, verified before the service call |
| Double-claiming or over-claiming | `SELECT ... FOR UPDATE` on the cheque; unique `(cheque_id, user_id)`; activation-count predicate; ledger idempotency key |
| Claim vs cancel/expiry races | Both paths lock the same cheque row and use the database clock; the loser observes the terminal state and does not move money twice |
| Creator claiming their own cheque | Rejected in the service before any ledger posting |
| Duplicate confirm charging twice | The pre-generated code doubles as an idempotency key under a transaction advisory lock on its digest; a duplicate returns the funded cheque |
| Bearer code leaking through Telegram callback data | Claim buttons contain only the short HMAC token; the deep link is sent only on the creator's own screen |
| Refunding claimed value | Only `cheque_escrow.balance` is refunded; the service additionally asserts the escrow equals the unclaimed expected amount |

### 17.2 Operational notes

- Production requires `CHEQUE_SECRET` or an active `CHEQUE_KEYS` entry. Key versions and lengths are validated at startup; there is no fallback or default production key. Without usable key material, cheque creation and claim-by-code are unavailable.
- The code is encrypted so the creator can re-open their own cheque; the service never decrypts a code for a claimant or for list pages. Every decrypt passes the row's stored `code_key_version`; a missing version or failed authentication tag is a controlled error, never a search across other keys.
- The creation wizard keeps the generated code between steps so a duplicate confirm reuses the same idempotency key. FSM data lives in Redis, so the code is sealed with AES-256-GCM (base64 for JSON) rather than stored in plaintext.
- Notifications are written to the outbox in the same transaction as the claim, cancel, or expiry; they contain the cheque id and amount, never the code.
- Cheque creation, claim, and refund use the existing ledger service and the same ascending-account-id lock order as campaigns. No direct balance edit exists in the cheque module.
- Expiry uses `DatabaseClock` inside the transaction and is also swept by the worker. A claim and the expiry worker can race; the row lock and terminal-status checks make the outcome exactly-once.

### 17.3 Verification and limitations

- Cheque tests cover token secrecy, validation, funding, idempotent duplicate confirmation, self-claim rejection, duplicate-claim idempotency, refunds, list/detail, the expiry worker, versioned key derivation, legacy compatibility, rotation, missing-key, wrong-key, and tampered-ciphertext behavior.
- Real-PostgreSQL concurrency tests cover last-activation, over-capacity, duplicate requests, claim vs cancel, and claim vs expiry, repeated three times.
- Live Telegram deep-link/claim verification was **not executed**; no bot token was used for a live run and no live CI pass is claimed.
- Per-hour per-user and per-hour per-cheque claim throttling remains future work. The current per-minute bucket is the only velocity control on claims.

---

## 18. Phase 10 security record — Telegram Stars

### 18.1 Threat model and controls

| Threat | Control |
|---|---|
| Credit without payment | Only a validated `successful_payment` posts a top-up; pre-checkout never credits |
| Duplicate update or charge | Order row lock, partial unique index on successful-payment `charge_id`, ledger idempotency key derived from the charge id |
| Reusing a valid charge on another order | Unique `telegram_payment_charge_id` and an explicit cross-order collision check that routes to `support_review` |
| Wrong owner or wrong invoice data | Payload lookup is bound to the persisted user; owner, `XTR`, exact Stars amount, stored Points amount, and state are revalidated before credit |
| Stale invoice | 30-minute order expiry; late payment is either explicitly credited with an anomaly in a settlement-eligible state or routed to review |
| Forged callback (buy button) | `PayCallback` binds action, package id, Telegram owner id, and issue time; foreign or stale callbacks are rejected before any service call |
| Unsafe invoice content | Title 1–32 characters, description 1–255 characters, payload 1–128 bytes, exactly one `LabeledPrice`, currency `XTR`, no `provider_token`; the adapter validates again |
| Refund double-spend or double-call | Reservation in `refund_escrow`, UUID operation, unique open-operation constraint, committed `sent` marker before the external call |
| Ambiguous refund outcome | Not retried blindly; `reconciling` retains the reservation and uses `getStarTransactions` negative entries matching the charge id as evidence |
| Refund creating a negative balance | The service requires the full available amount; otherwise `support_review` with no external call and no unrelated escrow sweep |
| Secret leakage in support/history | `/paysupport` and history render a `PS-<order_id>` reference and localized status only; no payload, charge id, token, or metadata |
| Waiver fraud | Granted only inside the validated settlement transaction; unique `source_order_id`; refund revokes only the future unused window |
| Refund stranded after reservation commit | Worker recovers only `reserved` operations older than the grace window under the order row lock, verifies reservation integrity, and commits `reserved → sent` before the call; broken reservations escalate with no call |
| Duplicate purchase callback or invoice spam | Per-render request token, buyer row lock, and unique payload produce one durable order; a committed `created → invoice_sent` claim precedes the network call, so duplicate delivery sends at most one invoice |
| Forwarded or reused invoice | Every invoice carries a non-empty URL-safe opaque `start_parameter`; payload, owner, amount, currency, and state are revalidated at pre-checkout and settlement; the parameter holds no secret |
| Snapshot drift after a policy change | Settlement credits the persisted `order.points_amount`; the live conversion policy is not used for crediting, and a package value must equal the seeded baseline or the current policy |
| Cross-order charge race | The losing event insert is re-read; same order is a zero-credit duplicate, a different order writes `successful_payment_charge_collision` and routes to `support_review` without touching the winner |
| Ambiguous invoice send | Only `DEFINITIVE` rejection fails the order; timeout/transport/server/unexpected errors preserve `invoice_sent`, record `invoice_delivery_unknown`, keep the order payable, and never resend |
| Invoice response arriving after payment | Message-id persistence fills only a null slot and never downgrades `pre_checkout_passed`/`paid`; same id is idempotent, a different id raises a durable `invoice_message_id_conflict` without overwriting |

### 18.2 Operational notes

- All Telegram payment calls run after the relevant database transaction commits. Invoice sending happens after the order is durable; refund calls happen after the reservation and `sent` marker are durable.
- Refund recovery runs before reconciliation in the worker. An order left `invoice_sent` with a null message id after a crash is handled as at-most-once by expiry/support, never by a blind resend; a `reserved` refund older than the grace window is claimed and executed once, while `sent`/`unknown` are resolved only from Telegram evidence.
- An invoice send whose response is lost remains `invoice_sent` and payable. The user is told delivery is unconfirmed; repeating the same rendered callback returns the invoice-pending notice rather than sending again. Only expiry or an explicit new render changes the path.
- `/paysupport` is a localized RU/EN entry point. It lists at most three recent orders, explains what to include in a report, and explicitly does not claim a refund before confirmation.
- Expiry (`expire_due_star_orders`) and refund reconciliation (`reconcile_due_refunds`) run as worker jobs. Expiry only fails abandoned `created`/`invoice_sent` orders (and `pre_checkout_passed` after the grace window); it never touches paid or refunding orders.
- No admin/support refund UI exists in Phase 10. The refund saga is an application service used by tests and future support tooling.
- The fake gateway and real PostgreSQL concurrency tests cover duplicate delivery, charge collision, late payment, closed orders, waiver grant/revoke, insufficient balance, ambiguous refunds, and evidence-based reconciliation.

### 18.3 Verification and limitations

- Phase 10 tests use a real PostgreSQL schema and a fake Telegram gateway. No production bot token was read, logged, or committed; no live `sendInvoice`, `refundStarPayment`, or `getStarTransactions` call was executed.
- Live Telegram payment, pre-checkout, refund, and `/paysupport` UX were **not executed**. The implementation and tests do not claim a live pass.
- Partial refunds and manual support tooling are out of scope for Phase 10; such cases must remain in `support_review` until an audited admin flow exists.

### 18.4 Hardening verification (11 December 2026)

- Real-PostgreSQL concurrency tests exercise two workers recovering one abandoned `reserved` refund (exactly one claim/call), the 60-second grace window, a definitive rejection and an ambiguous outcome from recovery, an invalid reservation escalating without a call, settlement under a changed conversion policy, and a simultaneous cross-order charge collision where only the winner is credited.
- Real-PostgreSQL/UI tests deliver one rendered buy callback repeatedly and concurrently, assert one order and at most one invoice, then assert a new render and a different package each create a new order. Adapter tests assert a non-empty URL-safe `start_parameter` and reject invalid values.
- No live Telegram token, `sendInvoice`, `refundStarPayment`, or `getStarTransactions` call was involved. The start parameter is opaque and never rendered as a support/history reference.

### 18.5 Invoice-dispatch reliability verification (11 December 2026)

- Fake-gateway UI tests simulate Telegram accepting the invoice while the client receives an ambiguous network error, a definitive rejection, and an unexpected adapter exception. The ambiguous and unexpected cases keep `invoice_sent` with a null message id, write `invoice_delivery_unknown`, show the unconfirmed-delivery notice, and do not resend on repeated delivery.
- A legitimate pre-checkout and a legitimate `successful_payment` processed after ambiguity both succeed; the order reaches `paid`, the charge id is preserved, the available balance is credited once, and a duplicate payment update adds no second successful-payment event or credit.
- Real-PostgreSQL and handler-level race tests process pre-checkout and successful payment before the invoice message id is persisted. The final status remains `pre_checkout_passed` or `paid`, the message id is stored, the charge id is preserved, and no exception escapes. A conflicting second id is not overwritten and produces `invoice_message_id_conflict`.
- Live Telegram behavior was not executed. The tests use a fake gateway against real PostgreSQL; no live `sendInvoice` result or user delivery was observed.

---

## 19. Phase 11 security record — mandatory subscription checks

### 19.1 Threat model and controls

| Threat | Control |
|---|---|
| Callback forgery / IDOR | Callback data carries only an action, an opaque resource id, the Telegram owner id, and an issue time. The handler validates structure, freshness, and the current Telegram user, then the service re-checks `owner_id` in SQL. A callback payload is never authorization. |
| Cross-owner configuration access | Every config/chat/item query is bound to the resolved user id. A foreign id returns `config_not_found` / `chat_not_found`; no existence leak. |
| Arbitrary owner config becomes a platform policy | The global gate requires an operator-set config id, an active config, a trusted `admin` owner, and at least one required item. An owner UI action cannot change global selection. |
| Private invite-link disclosure | AES-256-GCM envelope + keyed HMAC fingerprint; plaintext is never stored, logged, or rendered. Owner screens show `https://t.me/+••••••••`. Decryption is server-side only for a participant URL button. Missing key material fails closed. |
| Private invite link used as a target | Rejected locally with a localized "private link unsupported" message; the bot does not pretend `getChat` can resolve an invite token. |
| Membership over-grant | `member`, `administrator`, `creator`, and `restricted` with `is_member=true` pass. `restricted` with `is_member=false`, `left`, and `kicked` fail. Unknown/API failures are errors, not passes and not "not subscribed". |
| Join-request inference | A pending join request is reported only when Telegram supplies evidence; the check never infers it from an API failure. |
| Rate-limit and transient abuse | Dedicated Redis scopes for verify, add, access check, config mutation, and callback traffic. Redis failure fails closed; `retry_after` is shown and respected; no retry loop is started. |
| Transient failure treated as permission loss | Only `CHAT_NOT_FOUND`, `BOT_NOT_ADMIN`, and `BOT_REMOVED` may write access metadata. `RATE_LIMITED`, `NETWORK`, `SERVER`, `UNKNOWN`, and `INVALID_REQUEST` leave `access_state`, `can_check_members`, and `bot_member_status` untouched, preserve `retry_after`, and return a localized retryable error. A transient failure cannot clear a healthy state or an existing block. |
| Notification spam | `my_chat_member` enqueues at most one outbox row per real status transition with a deterministic idempotency key. Removed chats are skipped. |
| Silent re-activation | Manual pause is sticky. Check Access and `my_chat_member` restoration update observed permission metadata only; they never set `access_state = ok`. The only transition to active is an explicit Resume after a fresh successful check. Removed chats stay removed. |
| Participant pass while blocked | Every non-`ok` lifecycle (`paused`, `missing_rights`, `chat_not_found`, `kicked`, `unknown`) blocks participant verification, even after a fresh check and before Resume. A locally blocked target is not recorded as a new Telegram access observation. |
| Earn/financial coupling | ОП reads and writes only mandatory tables. It never touches Points, ledger, `task_completions`, settlements, referrals, or payment rows. |

### 19.2 Operational notes

- `MANDATORY_GLOBAL_CONFIG_ID` is a deployment decision. Leaving it unset keeps the gate disabled. The referenced config must stay active and owned by a trusted `admin`; otherwise it silently stops being a gate (fails closed, never opens).
- Private invite-link keys are derived from `CHEQUE_SECRET` / `CHEQUE_KEYS` through HKDF with distinct labels for lookup and ciphertext. Rotating the cheque keyring also affects new invite links; keep old versions until no retained envelope needs them.
- The bot cannot revoke a replaced Telegram invite link. Owners must revoke it in Telegram; a leaked link is an incident.
- Check-run details contain only per-resource outcomes and safe reason codes. They must not be extended with raw Telegram payloads or invite links.
- Logs record counts, action names, failure classes, and config/chat identifiers, never link plaintext, callback secrets, or member data.

### 19.3 Verification and limitations

Local verification used a fake Telegram gateway against real PostgreSQL and Redis; no live bot/chat environment was available. The suite covers private-link secrecy (ciphertext, fingerprint, masked rendering, wrong-key failure), cross-owner boundaries, duplicate/concurrent callbacks, multi-resource outcomes including 429/server/chat-not-found/access loss, global-gate fail-closed behavior, and `my_chat_member` idempotency. Live Telegram membership checks and invite links were **not executed**.

### 19.4 Corrective-pass note — access-state failure classification (13 December 2026)

The initial Phase 11 implementation let `refresh_managed_chat_access()` persist every `TelegramCallError` as missing rights and let Check Access overwrite a manual pause. The corrected rules are:

- Definitive access failures may update `access_state` and `can_check_members`: `CHAT_NOT_FOUND` → `chat_not_found`; `BOT_NOT_ADMIN` → `missing_rights`; `BOT_REMOVED` → `kicked`.
- Non-definitive failures are not evidence about permission: `RATE_LIMITED`, `NETWORK`, `SERVER`, `UNKNOWN`, and `INVALID_REQUEST` update no persisted access field, including `bot_member_status` and `can_check_members`.
- `retry_after` remains attached to the classified error; the handler shows the localized retryable message; no retry loop starts.
- Manual pause is sticky across Check Access and `my_chat_member` restoration. Only an explicit owner Resume, after a fresh successful check and with the bot currently administrator, may set the resource to `ok`.
- Access-loss recovery likewise requires a fresh successful check followed by Resume. Restoration alone never enables a resource.
- Participant verification blocks every non-`ok` lifecycle. Locally blocked targets are not treated as new Telegram access observations.
- `SubscriptionVerifier` participant-membership behavior is unchanged.

No migration was needed: the existing `managed_chats` columns separate observed permission (`bot_member_status`), lifecycle (`access_state`), fresh-check state (`can_check_members`), and owner removal (`removed_at`).

### 19.5 Corrective-pass note — stale policy snapshot after membership checks (13 December 2026)

A successful Telegram membership response could previously be recorded as `PASS` after a concurrent policy mutation, because `record_check()` trusted the aggregate computed from the pre-Telegram snapshot. The final-decision boundary now revalidates PostgreSQL state inside one write transaction, after every Telegram await:

- config existence, owner, name, active state, and — for the global gate — a still-trusted `admin` owner with at least one required item;
- the exact current item set and required flags, keyed by `managed_chat_id`; added, removed, replaced, or changed items invalidate the result;
- every current policy resource: owner identity, Telegram chat id, `removed_at IS NULL`, `access_state = ok`, `can_check_members = true`, and unchanged `updated_at`;
- ordering alone does not invalidate because results remain attached to managed-chat ids.

A concurrent mismatch is persisted as `error`/`policy_changed`; a resource that was already blocked and remains blocked is persisted as `error`/`resource_unavailable`. Either way, `snapshot_valid = false` and the would-be `candidate_result` are stored, and nothing is returned or persisted as `PASS`. The global gate denies access when its policy becomes unresolved after the entry check. Locks are acquired only after Telegram calls finish, in the order `users` → config → managed chats → items. No retry loop is started, ADR-117 pause/Resume semantics are preserved, and a successful response still cannot auto-resume a paused resource. No migration was added.

### 19.6 Corrective-pass note — optional resources remain non-gating (15 December 2026)

The snapshot validator introduced in 19.5 applied resource-availability checks to every item and therefore let a paused, blocked, or access-check-failed optional resource convert a valid required-resource `PASS` into `ERROR`. That conflicted with ADR-115 and has been corrected:

- **Policy identity (all items):** the exact `managed_chat_id` → (`telegram_chat_id`, `is_required`) mapping, config identity, chat ownership, Telegram chat id, and `removed_at IS NULL` are still required. New, removed, replaced, or flag-changed items — optional included — and identity or ownership changes invalidate the snapshot. Owner removal of an optional resource is still rejected.
- **Availability and freshness (required items only):** `access_state = ok`, `can_check_members = true`, and unchanged `updated_at` continue to gate the aggregate for required resources, preserving fail-closed behavior for concurrent required-resource pauses and access loss.
- **Optional items:** their pause, missing fresh access check, blocked lifecycle, lost bot access, definitive Telegram access error, or access-state `updated_at` change no longer turns a required-resource pass into `ERROR`. Their per-item outcome remains recorded and visible in the report and check-run details. Optional resources cannot become unintended gates.

No retry loop was added, lock ordering and transaction boundaries are unchanged, and no migration was required.
