# PR Point — State Flows and Sequence Diagrams (Phase 0)

**Status:** Approved design — ledger implemented through Phase 2; Earn task flows implemented through Phase 6; advertiser campaigns implemented through Phase 7
**Date:** 19 November 2026 (Phase 6 record added 30 November 2026; Phase 7 correction added 3 December 2026)  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (9 December 2026):** Ledger, wallet, attempt/cheque/referral account rules and triggers are implemented. The Earn attempt flow is implemented for channel, group, view-post, reaction, bot-action, Web App, and Premium Boost tasks, including exactly-once settlement/release and manual submission review. Advertiser campaign draft/funding, pause/resume, drain-and-refund cancellation, statistics, and Telegram target preflight are implemented. The cheque state machine is implemented: an explicit `/start` confirmation screen, row-locked claim, self/capacity/expiry checks, and cancel/expiry refunds. The Stars order, settlement, refund-saga, and fee-waiver state machines are implemented. Enforced retention and full moderation escalation state machines are not implemented yet; their tables exist. Campaign retention is informational only. `campaign_status_events` is deferred (ADR-063).

> Every transition below must be implemented as an explicit, tested application-service operation. No handler may flip a status directly in SQL. Guards and side effects are part of the contract.

---

## 1. Conventions

- `→` means an allowed transition.
- **Guard** means a condition checked inside the transaction.
- **Side effect** means domain rows, ledger transactions, outbox rows, or notifications written atomically.
- Terminal states are marked **(terminal)**.
- A transition not listed is forbidden. Unknown/stale transitions return a safe "expired" or "invalid state" result and never perform a financial action.

---

## 2. User status

```mermaid
stateDiagram-v2
    [*] --> active
    active --> restricted: admin restrict
    active --> suspended: admin suspend
    active --> anonymized: privacy request (guards)
    restricted --> active: admin restore
    restricted --> suspended: admin suspend
    restricted --> anonymized: privacy request (guards)
    suspended --> active: admin restore
    suspended --> anonymized: privacy request (guards)
    anonymized --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| `active` | `restricted` | Admin role; reason required | Audit row; hide campaign creation/cheque/top-up; notify user |
| `active` | `suspended` | Admin role; reason required | Audit row; pause owned campaigns; block flows; notify |
| `active` | `anonymized` | No balance, no open financial records, no open disputes | Profile anonymized; audit; financial rows retained |
| `restricted` | `active` | Admin role; reason | Audit; restore capabilities |
| `restricted` | `suspended` | Admin role; reason | As above |
| `restricted` | `anonymized` | Same as active anonymization | Same |
| `suspended` | `active` | Admin role; reason | Audit; restore; campaigns remain paused until separately resumed |
| `suspended` | `anonymized` | Same as active anonymization | Same |
| `anonymized` | — | Terminal | No transitions |

Restricted vs suspended:

- `restricted`: can finish existing attempts, cannot create campaigns/cheques or top up.
- `suspended`: cannot use normal flows; support route remains.

---

## 3. Campaign status

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> validating: submit
    draft --> cancelled: discard
    validating --> active: validation passes + funded
    validating --> rejected: validation fails
    validating --> draft: edit/retry
    validating --> cancelled: abandon
    active --> draining: capacity/budget exhausted, expired, or cancel requested
    active --> paused: owner/bot/report/admin
    active --> cancelled: owner/admin cancel
    paused --> active: resume after checks
    paused --> draining: resume finds no remaining capacity
    paused --> cancelled: cancel
    draining --> active: automatic recovery (capacity/budget back, no human pause)
    draining --> completed: target reached/exhausted + no reservations
    draining --> cancelled: cancel
    draining --> expired: expires_at
    completed --> active: budget increase (guard)
    completed --> cancelled: close/refund
    rejected --> draft: edit
    rejected --> cancelled: abandon
    cancelled --> [*]
    expired --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| `draft` | `validating` | Owner; required fields; at least one completion | Validation job/outbox |
| `draft` | `cancelled` | Owner; no funding | Close draft |
| `validating` | `active` | Target resolved; bot permissions OK; budget funded; policy valid | Escrow funded; task active; audit/outbox |
| `validating` | `rejected` | Validation failed | Reason stored; notify owner; no Points moved |
| `validating` | `draft` | Owner edits after rejection | Clear validation state |
| `validating` | `cancelled` | Owner abandons | No financial movement |
| `active` | `draining` | No new attempt can be accepted: for auto campaigns permanent exhaustion (`C >= M`) or `expires_at` passed/owner cancel requested (never temporary reservation pressure `C < M` and `C + A >= M`, and never an escrow invariant anomaly); for manual campaigns capacity/capacity-budget exhaustion, escrow below one gross cost without reservation pressure, expiry, or owner cancel requested | Stop new attempts; store `draining_started_at`; keep existing attempts. For auto exhaustion, deactivate `AutoCampaign` and increment `queue_epoch`. Auto escrow invariant anomalies pause for policy review instead |
| `active` | `paused` | Auto escrow invariant anomaly (`C < M` with `R < G` unreconciled by `R + E + F + C*G = B0`, regardless of reservation pressure; negative balance; or missing campaign-escrow account): fail closed to `PAUSED`/`policy_review`, `pause_detail = escrow_anomaly_policy_review`; deactivate `AutoCampaign` and increment `queue_epoch` once; preserve remaining/attempt escrow with no automatic refund or ledger movement; pause active/paused tasks and record audit/support ticket/owner outbox; active attempts resolve normally; owner Resume rejected; only privileged review may clear |
| `active` | `paused` | Owner/admin/bot access loss/report/budget | Hide tasks from Earn; store `pause_reason`; existing attempts follow grace policy |
| `active` | `cancelled` | Owner/admin; reason | Enter cancellation: stop new attempts; refund unreserved escrow; pending reserves resolved first |
| `active` | `expired` | `now() >= expires_at` | Stop new attempts; refund unreserved; pending reserves grace/expiry |
| `paused` | `active` | Owner action; fresh access/target/budget/policy check; not a `policy_review`/review hold | Show tasks; clear pause reason; audit |
| `paused` | `draining` | Resume succeeds but no capacity remains | No new attempts; notify owner |
| `paused` | `cancelled` | Owner/admin; reason | Refund unreserved; pending reserves resolved |
| `draining` | `active` | Transition was automatic; capacity/budget available again; no human pause/cancel; not expired | Show tasks; record the trigger in structured logs (no `campaign_status_events` yet, ADR-063) |
| `draining` | `completed` | Target reached or conclusively exhausted (auto: `C >= M` independently established and no escrow invariant anomaly); **no attempt in started/waiting/submitted/pending_retention**; all attempt escrows zero | Final reconciliation; refund remainder once; close task. Releasing the final attempt finalizes a capacity drain; repeated finalization is idempotent and never refunds twice. An auto escrow anomaly routes to `paused`/`policy_review` with no refund |
| `draining` | `cancelled` | Owner/admin finalizes cancellation | Refund remaining unreserved escrow after reserves resolve |
| `draining` | `expired` | `now() >= expires_at` and no reservations | Refund unreserved; close |
| `completed` | `active` | Budget increase; not expired; access valid | Fund additional escrow; recalculate capacity |
| `completed` | `cancelled` | Admin close | No new attempts; refund any remainder |
| `rejected` | `draft` | Owner edits | Clear reason |
| `rejected` | `cancelled` | Owner abandons | Close |

`pause_reason` values: `owner_paused`, `bot_lost_admin`, `target_unavailable`, `budget_exhausted`, `policy_review`, `report_review`, `admin_paused`, `cancellation_pending`.

Why `draining` exists: a campaign can reach its target while valid attempts are still running. Marking it `completed` at that moment would contradict the escrow and completion records. `draining` is the honest intermediate state: no new work, existing work resolves, then `completed`.

Cancellation with pending reservations:

- Cancellation first enters `draining` with `cancellation_requested_at` set; the owner-visible status may show "cancelling".
- No new attempts/reservations are accepted.
- Unreserved campaign escrow is refunded once.
- Pending attempt escrow remains until each attempt is settled or released; the release destination is the owner's available account.
- Pending manual submissions are reviewed or expired under the documented policy; they are never silently invalidated.
- The campaign reaches `cancelled` only when no reservation remains. If the owner insists on immediate closure, a moderator must resolve each attempt explicitly; the campaign does not jump to `cancelled` with dangling escrow.
- `cancellation_pending` is a pause substate, never a status; it is cleared at the terminal state.

---

## 4. Task status

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> active: campaign active + validation
    draft --> cancelled: discard
    draft --> rejected: validation fails
    active --> paused: campaign paused/access/report
    active --> completed: capacity reached
    active --> cancelled: cancel
    active --> unavailable: target invalid/deleted
    paused --> active: campaign active + access restored
    paused --> cancelled: cancel
    paused --> unavailable: target invalid
    unavailable --> active: target restored (admin)
    unavailable --> cancelled: close
    completed --> [*]
    cancelled --> [*]
    rejected --> draft: edit
    rejected --> cancelled: abandon
```

| From | To | Guard | Side effects |
|---|---|---|---|
| `draft` | `active` | Campaign `active`; target/permissions valid | Appear in Earn; audit |
| `draft` | `cancelled` | No attempts/completions | Close |
| `draft` | `rejected` | Validation failure | Reason stored |
| `active` | `paused` | Campaign paused, bot access loss, report, admin | Hide from Earn; keep attempts per grace policy |
| `active` | `completed` | `completed_count >= max_completions` or campaign completed | No new attempts |
| `active` | `cancelled` | Owner/admin | No new attempts |
| `active` | `unavailable` | Target deleted/invalid | Hide; preserve pending attempts with manual resolution |
| `paused` | `active` | Campaign active; fresh access check | Show; clear reason |
| `paused` | `cancelled` | Owner/admin | Close |
| `paused` | `unavailable` | Target invalid | Hide |
| `unavailable` | `active` | Admin verifies target restored | Show |
| `unavailable` | `cancelled` | Admin/owner | Close |
| `rejected` | `draft` | Owner edits | Clear reason |
| `rejected` | `cancelled` | Abandon | Close |

A task is never `active` while its campaign is not `active` (except read-only display of existing attempts). When the campaign is `draining`, existing tasks remain in their current status for history but the service rejects new attempts; they are not shown in the Earn list unless the user has an existing attempt.

---

## 5. Attempt status

```mermaid
stateDiagram-v2
    [*] --> started
    started --> waiting: target opened / timer started
    started --> submitted: screenshot submitted
    started --> settled: verified immediately (timer/API)
    started --> failed: verifier fail
    started --> expired: expires_at
    started --> cancelled: user/admin cancel
    waiting --> submitted: screenshot submitted
    waiting --> pending_retention: verified + retention
    waiting --> settled: verified, no retention
    waiting --> failed: verifier fail
    waiting --> expired: expires_at
    waiting --> cancelled: cancel
    submitted --> pending_retention: approved + retention
    submitted --> settled: approved, no retention
    submitted --> failed: rejected
    submitted --> expired: review deadline closed
    submitted --> cancelled: admin cancel
    pending_retention --> settled: retention passed
    pending_retention --> failed: retention failed
    pending_retention --> expired: retention check overdue
    pending_retention --> cancelled: admin cancel
    settled --> [*]
    failed --> [*]
    expired --> [*]
    cancelled --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `started` | Task active; user eligible; not owner; no active attempt; budget available | Create attempt + escrow account; reserve gross; ledger `attempt_reserve`; outbox |
| `started` | `waiting` | Target opened for timed/reaction flow | Store timestamps; no ledger change |
| `started` | `settled` | Verifier pass; no retention; `confirm_after` passed | Settle; completion; referral; counters; outbox |
| `started` | `submitted` | Screenshot evidence; manual mode | Create submission; attempt status `submitted` |
| `started` | `failed` | Verifier fail | Release reservation; failure code |
| `started` | `expired` | `clock_timestamp() >= expires_at` | Release reservation |
| `started` | `cancelled` | User/admin cancels | Release reservation |
| `waiting` | `settled` | Verifier pass; no retention | Settle |
| `waiting` | `pending_retention` | Verifier pass; retention > 0 | Set `retention_until`; keep reserve |
| `waiting` | `submitted` | Screenshot evidence | Create submission |
| `waiting` | `failed` | Verifier fail | Release |
| `waiting` | `expired` | Expiry | Release |
| `waiting` | `cancelled` | Cancel | Release |
| `submitted` | `settled` | Owner/moderator approves; no retention | Settle; submission approved |
| `submitted` | `pending_retention` | Approved; retention required | Set retention; keep reserve |
| `submitted` | `failed` | Rejected | Release; submission rejected; reason |
| `submitted` | `expired` | Review deadline policy closes attempt | Release; submission expired; audit |
| `submitted` | `cancelled` | Admin cancels | Release |
| `pending_retention` | `settled` | Retention check passes | Settle |
| `pending_retention` | `failed` | Retention check fails | Release |
| `pending_retention` | `expired` | Retention check overdue/unavailable per policy | Release or escalate; never silent auto-approve |
| `pending_retention` | `cancelled` | Admin cancels | Release |

Important:

- `submitted` is a review-pending state; the reservation remains held.
- No attempt may transition to `settled` without a verifier result and a balanced settlement transaction.
- Every `settled` attempt creates exactly one `task_completions` row. Failed, expired, cancelled, and rejected attempts create **none**; the relationship is `task_attempt → 0..1 completion`, never the reverse.
- The attempt, its escrow account, the `task_attempt_reserve` ledger transaction, the campaign capacity check, and the gross-cost/fee snapshot commit in one transaction. Opening a task card does not create an attempt.
- Release is exactly once under `task_attempt_release:{attempt_id}`; settlement is exactly once under `task_attempt_settlement:{attempt_id}`. A repeat returns the stored result.
- Released reservations go to campaign escrow while the campaign is `active`/`draining`, otherwise owner available.
- A manual screenshot submission and a retention obligation both keep the reservation until resolved; neither is auto-approved by a timer.
- For `view_post`, the attempt stays in `started`; there is no separate `waiting` transition. The server-side gate is the persisted `confirm_after`, computed from `started_at` with PostgreSQL `clock_timestamp()`. The attempt becomes settleable only when `clock_timestamp() >= confirm_after` and the HMAC-authenticated callback, bound to the attempt, authenticated user, stored nonce, and issue time, matches. A missing `confirm_after` fails closed with `view_gate_missing`; the reservation is not released by that failed settlement.
- A `view_post` confirmation before `confirm_after` changes nothing: the attempt and reservation remain, and the handler displays the remaining seconds. Confirmation after `expires_at` follows the same exactly-once release path as any other expired attempt.
- Hiding a task while the user has an active attempt is refused (`hide_blocked_active`); the task may be hidden after the attempt settles, fails, or expires. This prevents an active reservation from losing its only user-facing route.
- `view_post` retention is display-only in Phase 5. The attempt does not enter `pending_retention` for this task type, and settlement occurs after the timed confirmation.

---

## 6. Submission status

```mermaid
stateDiagram-v2
    [*] --> pending_review
    pending_review --> approved: approve
    pending_review --> rejected: reject (reason)
    pending_review --> needs_resubmission: request resubmission
    pending_review --> escalated: 24h timeout / dispute
    pending_review --> expired: policy expiry
    escalated --> approved: moderator approve
    escalated --> rejected: moderator reject
    escalated --> expired: policy close
    needs_resubmission --> [*]: new submission row allowed
    approved --> [*]
    rejected --> [*]
    expired --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `pending_review` | Valid attempt; reservation active; evidence stored | Notify owner; review queue |
| `pending_review` | `approved` | Reviewer is owner/moderator; not the performer; settlement valid | Attempt settles; completion; audit |
| `pending_review` | `rejected` | Reason code required | Attempt fails; reserve released; notify |
| `pending_review` | `needs_resubmission` | Policy allows; reason | Attempt returns to `waiting`; new submission row allowed; old row terminal |
| `pending_review` | `escalated` | 24h target elapsed or dispute | Notify owner/moderator; queue |
| `pending_review` | `expired` | Policy deadline and admin decision | Release; audit; no auto-approve |
| `escalated` | `approved` | Moderator/admin; valid | Settle |
| `escalated` | `rejected` | Moderator/admin; reason | Release |
| `escalated` | `expired` | Admin closes | Release |
| `needs_resubmission` | — | Terminal for this row | New row with next `sequence_no` |

Only one `pending_review`/`escalated` submission per attempt.

**Phase 6 delivered subset:** `pending_review → approved` and `pending_review → rejected` are implemented, including owner/moderator authorization and mandatory rejection reasons. `escalate()` exists at the service layer but has no bot entry point yet. `needs_resubmission`, automatic 24-hour escalation, and policy-driven expiry are not implemented. A duplicate decision returns the stored terminal status without moving money again.

---

## 7. Cheque status

```mermaid
stateDiagram-v2
    [*] --> active
    active --> partially_claimed: first claim
    active --> fully_claimed: last claim
    active --> expired: expires_at
    active --> cancelled: creator/admin cancel
    partially_claimed --> fully_claimed: last claim
    partially_claimed --> expired: expires_at
    partially_claimed --> cancelled: creator/admin cancel
    fully_claimed --> [*]
    expired --> [*]
    cancelled --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `active` | Creator; amount >= min; divisible; balance sufficient | Reserve full amount; create escrow; code |
| `active` | `partially_claimed` | Claim valid; new count < limit | Transfer one share; claim row; ledger; notify |
| `active` | `fully_claimed` | Claim valid; new count == limit | Transfer; claim row; status |
| `active` | `expired` | `now() >= expires_at` | Refund unclaimed escrow |
| `active` | `cancelled` | Creator/admin; reason | Refund unclaimed escrow |
| `partially_claimed` | `fully_claimed` | Last valid claim | Transfer; status |
| `partially_claimed` | `expired` | Expiry | Refund remainder |
| `partially_claimed` | `cancelled` | Creator/admin | Refund remainder |
| `fully_claimed` | — | Terminal | No refund |
| `expired` | — | Terminal | No further claim |
| `cancelled` | — | Terminal | No further claim |

Concurrency: `SELECT ... FOR UPDATE` on the cheque row, unique `(cheque_id, user_id)`, and `activation_count < activation_limit` in the update predicate.

---

## 8. Star order status

```mermaid
stateDiagram-v2
    [*] --> created
    created --> invoice_sent: sendInvoice success
    created --> failed: send failure/expiry
    created --> support_review: anomaly
    invoice_sent --> pre_checkout_passed: answerPreCheckoutQuery ok
    invoice_sent --> failed: pre-checkout rejected/expiry
    invoice_sent --> support_review: anomaly
    pre_checkout_passed --> paid: successful_payment
    pre_checkout_passed --> failed: expiry
    pre_checkout_passed --> support_review: anomaly
    paid --> refund_pending: reserve Points + commit
    refund_pending --> refunded: Telegram confirms + compensating ledger
    refund_pending --> paid: Telegram definitively rejects + release
    refund_pending --> reconciling: outcome unknown (timeout/network)
    refund_pending --> support_review: insufficient/partial spend/policy
    reconciling --> refunded: getStarTransactions confirms refund
    reconciling --> paid: reconciliation confirms no refund
    reconciling --> support_review: unresolved beyond SLA
    support_review --> paid: resolved as paid
    support_review --> refund_pending: admin approves refund after reserving
    support_review --> failed: resolved as failed
    failed --> support_review: reopen
    refunded --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `created` | Package active; user eligible | Immutable order; expiry |
| `created` | `invoice_sent` | `sendInvoice` succeeded | Store message ID; notify |
| `created` | `failed` | Send failed/expired | Safe error; no Points |
| `invoice_sent` | `pre_checkout_passed` | Payload/user/amount/currency/order/expiry valid; answer within 10s | Store `pre_checkout_at`; no Points |
| `invoice_sent` | `failed` | Rejected/expired | No Points |
| `pre_checkout_passed` | `paid` | `successful_payment` matches; charge unique | Ledger top-up; waiver; outbox; one transaction |
| `pre_checkout_passed` | `failed` | Expiry | No Points |
| `paid` | `refund_pending` | Refund eligible; full amount reservable; row locked | `user_available → refund_escrow`; `refund_operation_id`; commit |
| `refund_pending` | `refunded` | Telegram confirmed success | `refund_escrow → payment_clearing`; revoke unused waiver; audit |
| `refund_pending` | `paid` | Telegram definitively rejected | `refund_escrow → user_available`; reason stored |
| `refund_pending` | `reconciling` | Timeout/network/ambiguous response | Keep reservation; set `reconciling_since`; worker reconciles |
| `refund_pending` | `support_review` | Insufficient/full amount not reservable, partial spend, policy | No external call; audit |
| `reconciling` | `refunded` | `getStarTransactions` confirms the refund | Finalize compensation once |
| `reconciling` | `paid` | Reconciliation proves no refund occurred | Release reservation once |
| `reconciling` | `support_review` | Unresolved beyond SLA | Manual decision with audit |
| `support_review` | `paid`/`failed` | Admin decision | Ledger/audit |
| `support_review` | `refund_pending` | Admin approves after exact reservation | Resume saga with same/new operation ID |

Never credit on `pre_checkout_query`. Never mark `paid` without `successful_payment`. Never call `refundStarPayment` while a database transaction is open. Never retry an unknown external refund blindly.

The Points reservation is the race guard: while `refund_pending`/`reconciling`, the refundable amount is not spendable, so a concurrent purchase or task cannot consume it and produce a negative balance after Telegram succeeds.

---

## 9. Fee waiver status

```mermaid
stateDiagram-v2
    [*] --> active
    active --> expired: ends_at reached
    active --> revoked: refund/abuse/admin
    expired --> [*]
    revoked --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `active` | Qualifying paid order | Record source order; window |
| `active` | `expired` | `now() >= ends_at` | No further fee waivers |
| `active` | `revoked` | Refund/abuse/admin with reason | Revoke only unused future time; audit |

Already-settled completions are never repriced.

---

## 10. Report and support status

### 10.1 Report

```mermaid
stateDiagram-v2
    [*] --> open
    open --> in_review: assign
    open --> rejected: invalid/spam
    in_review --> escalated: serious/complex
    in_review --> resolved: action taken
    in_review --> rejected: no violation
    escalated --> resolved: action taken
    escalated --> rejected: no violation
    resolved --> [*]
    rejected --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `open` | Reporter; valid target/reason | Audit; queue |
| `open` | `in_review` | Moderator/admin assigns | Assignee |
| `open` | `rejected` | Invalid/spam | Reason; audit |
| `in_review` | `escalated` | Serious/complex | Notify admin |
| `in_review` | `resolved` | Action taken | Decision; audit; possible campaign pause |
| `in_review` | `rejected` | No violation | Reason |
| `escalated` | `resolved`/`rejected` | Admin decision | Audit |

### 10.2 Support ticket

```mermaid
stateDiagram-v2
    [*] --> open
    open --> in_progress: assign
    open --> closed: spam/duplicate
    in_progress --> waiting_user: need user input
    in_progress --> resolved: resolved
    waiting_user --> in_progress: user replied
    waiting_user --> closed: no response (policy)
    resolved --> closed: confirm/auto-close
    resolved --> open: reopened within policy
    closed --> [*]
```

---

## 11. Auto post and processing status

### 11.1 `auto_campaign_posts`

```mermaid
stateDiagram-v2
    [*] --> discovered
    discovered --> task_created: valid post + budget
    discovered --> skipped: duplicate/policy/filter
    discovered --> failed: processing error
    task_created --> [*]
    skipped --> [*]
    failed --> support_review: manual retry
    support_review --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `discovered` | `channel_post` inserted with unique `(chat_id, message_id)` | Dedupe row |
| `discovered` | `task_created` | Campaign active/access/budget/policy | Create task; link; audit |
| `discovered` | `skipped` | Duplicate/filter/policy | Reason |
| `discovered` | `failed` | Processing error | Safe error; alert |
| `failed` | `support_review` | Manual retry policy | Admin action |

### 11.2 `notification_outbox`

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> sending: worker claim
    sending --> sent: Telegram success
    sending --> failed: transient/permanent
    failed --> pending: retry at next_attempt_at
    failed --> dead: max attempts/permanent
    dead --> pending: manual retry
    sent --> [*]
```

### 11.3 `processed_updates`

```mermaid
stateDiagram-v2
    [*] --> processing
    processing --> processed: handler success
    processing --> failed: handler failure/lease expiry
    failed --> processing: retry
    processed --> [*]
```

### 11.4 Managed chat access

```mermaid
stateDiagram-v2
    [*] --> unknown
    unknown --> ok: check passes
    unknown --> missing_rights: insufficient rights
    unknown --> chat_not_found: getChat fails
    unknown --> kicked: bot removed
    ok --> missing_rights: permission lost
    ok --> chat_not_found: chat unavailable
    ok --> kicked: bot removed
    ok --> paused: owner pauses
    missing_rights --> ok: rights restored
    missing_rights --> paused: owner pauses
    chat_not_found --> ok: chat restored
    chat_not_found --> paused: owner pauses
    kicked --> ok: bot re-added
    kicked --> paused: owner pauses
    paused --> ok: owner resumes after check
```

---

## 12. Campaign funding sequence

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    participant B as Bot
    participant W as Wizard/FSM
    participant S as CampaignService
    participant T as TelegramAdapter
    participant L as WalletService
    participant DB as PostgreSQL
    participant O as Outbox

    A->>B: Create campaign
    B->>W: start wizard
    W->>A: select type
    A->>W: type + target
    W->>A: instructions, cost, budget, filters, verification
    A->>W: values
    W->>A: preview (actual target, instructions, cost, net, fees, capacity, mode, retention, limitations)
    A->>W: confirm
    alt chat-based task type
        W->>T: preflight (getChat, getChatMember, rights, prerequisites)
        T-->>W: approval or safe failure
        alt preflight fail
            W-->>A: blocked; draft unfunded, no Points moved
        end
    end
    W->>S: create_and_fund(draft, approval)
    S->>DB: BEGIN
    S->>DB: lock campaign + tasks
    S->>DB: revalidate approval (target, mode, TTL)
    S->>DB: lock owner wallet
    S->>DB: check available balance
    S->>DB: insert/activate campaign + task (active)
    S->>L: post campaign_fund (owner -> campaign escrow)
    L->>DB: ledger transaction + entries (sum 0)
    S->>DB: insert audit + outbox
    S->>DB: COMMIT
    S-->>W: campaign active
    W-->>A: published
    O->>B: worker sends notification after commit
```

Failure at any step rolls back the transaction; no campaign or Points movement remains. Telegram calls happen strictly before the funding transaction; the approval is revalidated inside it. If preflight is required and the adapter or approval is missing, the campaign stays an unfunded draft.

Campaign retention is informational only: the requested period is stored and shown to performers, but it does not create an attempt `pending_retention` state, hold escrow, or trigger enforcement in this phase.

---

## 13. Task type sequences

Every task type uses the same attempt contract, shown once here and assumed in each diagram:

```text
Open card (no money) → explicit Start → create attempt + reserve (one DB transaction)
→ perform action → verify → settle once OR release once
```

The reservation amount and fee policy are snapshotted on the attempt at creation. Verification logic differs per type; the reserve/settle/release path is identical and is owned by the wallet service.

### 13.1 `subscribe_channel`

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    actor P as Performer
    participant B as Bot
    participant T as TelegramAdapter
    participant V as ChannelVerifier
    participant S as SettlementService
    participant DB as PostgreSQL

    A->>B: create channel task
    B->>T: getChat / getChatAdministrators
    T-->>B: chat + bot rights
    alt bot not admin
        B-->>A: reject publication, no Points taken
    else bot admin
        B->>DB: fund campaign + create task
    end

    P->>B: open task card
    B->>DB: check eligibility/capacity
    B-->>P: card + Open Channel
    P->>B: Start Task
    B->>DB: BEGIN; create attempt; reserve gross; snapshot fee; COMMIT
    P->>T: open channel and subscribe
    P->>B: Check Subscription
    B->>V: verify(chat_id, user_id, attempt)
    V->>T: getChatMember(chat_id, user_id)
    T-->>V: ChatMember
    alt member/admin/creator, or restricted with is_member=true
        V-->>B: pass
        B->>S: settle(attempt)
        S->>DB: attempt escrow -> performer + platform_fee_revenue (+ referral)
        S-->>P: reward credited
    else left/kicked/not member
        V-->>B: fail
        B-->>P: explain how to subscribe and retry (reservation stays until expiry)
    end
```

Bot access loss is handled by `my_chat_member` (Section 17).

### 13.2 `subscribe_group`

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    actor P as Performer
    participant B as Bot
    participant T as TelegramAdapter
    participant V as GroupVerifier
    participant S as SettlementService

    A->>B: create group task
    B->>T: resolve group + check bot membership/rights
    alt insufficient rights
        B-->>A: reject publication
    else ok
        B->>B: fund + create task (group-specific UI)
    end

    P->>B: open group task
    B-->>P: Join Group
    P->>B: Start Task
    B->>DB: BEGIN; create attempt; reserve; snapshot fee; COMMIT
    P->>T: join / request to join
    P->>B: Check Membership
    B->>V: verify(chat_id, user_id, attempt)
    V->>T: getChatMember(chat_id, user_id)
    T-->>V: ChatMember
    alt admitted member/admin/creator
        V-->>B: pass
        B->>S: settle
        S-->>P: reward
    else pending join request / left / kicked
        V-->>B: fail or pending
        B-->>P: "request not approved yet" or join instructions
        Note over B,P: A join request is never treated as admitted membership
    end
```

### 13.3 `view_post`

```mermaid
sequenceDiagram
    autonumber
    actor P as Performer
    participant B as Bot
    participant DB as PostgreSQL
    participant S as SettlementService
    participant W as Worker

    P->>B: open view task
    B->>DB: validate eligibility/capacity
    B->>DB: BEGIN; create attempt (started_at, confirm_after=+10s, expires_at); reserve; COMMIT
    B-->>P: Open Post + timer state
    P->>B: I Viewed It
    B->>DB: load attempt FOR UPDATE
    alt now < confirm_after
        B-->>P: "wait N seconds"
    else attempt expired/cancelled/settled
        B-->>P: expired/invalid, refresh
    else valid
        B->>S: settle(attempt, verifier=timed_confirmation)
        S->>DB: attempt escrow -> performer + platform_fee_revenue (+ referral)
        S-->>P: reward credited
    end
    W->>DB: expire stale attempts; release reserves
```

No `asyncio.sleep(10)` blocks a handler. The timer is persisted in PostgreSQL.

### 13.4 `reaction`

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    actor P as Performer
    participant B as Bot
    participant T as TelegramAdapter
    participant V as ReactionVerifier
    participant S as SettlementService
    participant DB as PostgreSQL

    A->>B: create reaction task
    B->>T: check bot admin + allowed_updates capability
    alt personal reaction updates available
        B->>DB: create task (automatic)
    else unavailable
        B-->>A: declare screenshot/manual mode before funding
        A->>B: confirm manual mode
        B->>DB: create task (manual)
    end

    P->>B: open task card
    P->>B: Start Task
    B->>DB: BEGIN; create attempt; reserve; snapshot fee; COMMIT
    P->>T: react in target chat
    alt automatic
        T->>B: message_reaction update
        B->>V: validate chat/message/user/reaction/not removed
        alt valid
            V-->>B: pass
            B->>S: settle once
            S-->>P: reward
        else invalid
            V-->>B: fail
            B-->>P: explain allowed reactions / retry
        end
    else manual
        P->>B: send screenshot
        B->>DB: submission pending_review + reserve held
        Note over B: Owner/moderator review; approve settles, reject releases
    end
```

`message_reaction_count` is never used to identify a performer.

**Phase 6 delivered:** automatic mode is available only when `message_reaction` is in `TELEGRAM_ALLOWED_UPDATES`; otherwise automatic tasks are hidden and rejected by preflight. The handler accepts only personal updates with a real `user`, rejects anonymous and aggregate updates, requires a non-empty `new_reaction` matching the configured set, and settles through the shared idempotent service. Manual mode uses the screenshot review flow.

### 13.5 `bot_action`

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    actor P as Performer
    participant B as Bot
    participant API as Integration API
    participant V as BotActionVerifier
    participant S as SettlementService
    participant DB as PostgreSQL

    A->>B: create bot_action task + instructions
    alt authenticated destination integration exists
        B->>DB: store encrypted/keyed integration metadata
        B->>DB: task mode = integration
    else no integration
        B->>DB: task mode = manual
        B-->>A: manual review declared
    end

    P->>B: open destination bot
    B->>DB: BEGIN on explicit Start; create attempt; reserve; COMMIT
    P->>B: send screenshot / complete action
    alt integration callback
        API->>API: authenticate signature/key + scope
        API->>V: validate user/task/nonce/action result
        V->>S: settle if valid
        S-->>P: reward
    else manual
        B->>DB: submission pending_review + reserve held
        Note over B: Owner/moderator review; no arbitrary private chat reading
    end
```

**Phase 6 delivered:** only the manual branch exists. No destination integration, encrypted key, or callback endpoint is implemented. Start reserves, the performer uploads a screenshot or document, the submission stays `pending_review`, and owner/moderator approval settles once or rejection releases once.

### 13.6 `web_app`

```mermaid
sequenceDiagram
    autonumber
    actor P as Performer
    participant B as Bot
    participant WA as Telegram Mini App
    participant API as PR Point API
    participant V as WebAppVerifier
    participant S as SettlementService
    participant DB as PostgreSQL

    P->>B: open Web App task
    B->>DB: create attempt/nonce; reserve
    B-->>P: WebApp button
    P->>WA: open Mini App
    WA->>API: initData + task/nonce + completion
    API->>V: validate
    V->>V: HMAC-SHA256(data_check_string, secret=HMAC(bot_token,"WebAppData"))
    V->>V: check auth_date <= 5 min, user, task, nonce, replay table
    alt valid and not replayed
        V->>S: settle once
        S-->>P: reward
    else invalid/stale/replayed
        V-->>API: reject
        API-->>P: safe error; no credit
    end
```

If the external Mini App cannot send a trusted completion, the task must be declared manual before funding.

**Phase 6 delivered:** `WebAppService` implements HMAC-SHA256 validation, `auth_date` bounds against the PostgreSQL clock, user/attempt/task/nonce/TTL/replay checks, and single-use nonce consumption. It does not implement the Mini App itself or an HTTP endpoint that calls it. `WEB_APP_ENABLED` therefore defaults to `false`; automatic Web App tasks are hidden, and only explicitly declared manual tasks are listed.

### 13.7 `premium_boost`

```mermaid
sequenceDiagram
    autonumber
    actor A as Advertiser
    actor P as Performer
    participant B as Bot
    participant T as TelegramAdapter
    participant V as BoostVerifier
    participant S as SettlementService

    A->>B: create boost task
    B->>T: check bot admin rights in target channel
    alt getUserChatBoosts available
        B->>B: task mode = automatic
    else unavailable
        B-->>A: declare screenshot/manual mode
        B->>B: task mode = manual
    end

    P->>B: open task
    B->>B: check Premium eligibility filter only (not boost proof)
    P->>B: Start Task
    B->>DB: BEGIN; create attempt; reserve; snapshot fee; COMMIT
    P->>T: boost channel
    P->>B: Check Boost
    alt automatic
        B->>V: verify(chat_id, user_id)
        V->>T: getUserChatBoosts(chat_id, user_id)
        T-->>V: boosts
        alt boost present
            V-->>B: pass
            B->>S: settle
            S-->>P: reward
        else no boost
            V-->>B: fail
            B-->>P: explain
        end
    else manual
        P->>B: send screenshot
        B->>B: submission pending_review
    end
```

Premium status alone never settles a boost task.

**Phase 6 delivered:** automatic mode calls `getUserChatBoosts` only after the handler confirms the bot is an administrator. `is_premium` is an eligibility filter only. A positive boost settles; an empty result keeps the attempt open; permission, missing-chat, rate-limit, network, server, and unknown errors never settle and never switch the task to manual. Manual mode never calls the API.

### 13.8 Phase 6 settlement and review notes

- All four task types use the same `SettlementService.settle_attempt` and `release_attempt` paths, the same attempt escrow, fee snapshot, referral rules, and idempotency keys.
- `settle_attempt` now accepts an optional `submission_id`; manual approvals write it to `task_completions.submission_id`. No other financial rule changed.
- A manual submission moves the attempt to `submitted` and keeps the reservation. Approval settles; rejection sets the attempt to `failed` and releases. A second review of the same submission returns the stored terminal status instead of posting again.
- Web App nonce consumption is written to `task_attempts.verifier_payload.web_app` before settlement. A replayed nonce is rejected; a settled attempt returns the existing completion rather than crediting again.
- Reaction events do not require a client callback. They are handled from the personal update, with duplicate/out-of-order safety supplied by settlement idempotency.

---

## 14. Task settlement sequence

```mermaid
sequenceDiagram
    autonumber
    participant V as Verifier
    participant S as SettlementService
    participant DB as PostgreSQL
    participant L as WalletService
    participant R as ReferralService
    participant O as Outbox

    V-->>S: verified result (typed)
    S->>DB: BEGIN
    S->>DB: lock attempt FOR UPDATE
    S->>DB: check status, nonce, task, user, reservation, campaign
    alt already settled
        S->>DB: return existing completion (idempotent)
    else invalid/expired
        S->>DB: release reservation if policy requires; COMMIT
    else valid
        S->>DB: resolve fee waiver at settled_at (active window?)
        S->>L: post task_attempt_settlement (attempt escrow -G, performer +R, platform_fee_revenue +F; F=0 if waived)
        L->>DB: ledger transaction + entries
        S->>DB: insert completion; increment counters
        opt referral eligible
            S->>R: calculate reward + carry
            alt marketing budget sufficient
                R->>L: post referral_reward (marketing_budget -> referrer)
                L->>DB: ledger transaction + entries
            else budget short
                R->>L: post referral_accrual (referral_expense -> referral_payable)
                L->>DB: ledger transaction + entries; status=accrued
            end
            R->>DB: referral_rewards + referral_carries
        end
        S->>DB: insert outbox notifications
        S->>DB: COMMIT
        S-->>V: settled
        O->>O: worker sends after commit
    end
```

A failed notification never rolls back settlement. A duplicate verifier callback returns the existing completion. A referral is **never** paid from a user balance or an attempt escrow; it is paid from `marketing_budget` or accrued in `referral_payable`.

Fee-waiver timing (ADR-064): the attempt stores the base policy at creation; the settlement transaction resolves waiver eligibility from `settled_at` and active waiver rows, then writes `fee_rate_bps`, `fee_waiver_id`, `platform_fee`, and `performer_reward` on the completion. Attempts that start inside a waiver window but settle after it pay the normal fee; attempts that start before a waiver and settle inside it are waived. Nothing is recalculated later.

---

## 15. Cheque claim sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as Claimant
    participant B as Bot
    participant C as ChequeService
    participant DB as PostgreSQL
    participant L as WalletService
    participant O as Outbox

    U->>B: deep link start=cheque_<code>
    B->>C: claim(code, user)
    C->>DB: BEGIN
    C->>DB: lookup cheque by keyed hash
    C->>DB: SELECT ... FOR UPDATE
    alt not found / cancelled / expired / limit reached
        C->>DB: COMMIT
        C-->>B: safe error
    else creator self-claim
        C->>DB: COMMIT
        C-->>B: cannot claim own cheque
    else already claimed by user
        C->>DB: COMMIT
        C-->>B: already claimed (idempotent)
    else valid
        C->>DB: insert claim (unique cheque_id,user_id)
        C->>L: post cheque_claim (cheque escrow -> claimant)
        L->>DB: ledger transaction + entries
        C->>DB: increment activation_count; update status
        C->>DB: insert outbox
        C->>DB: COMMIT
        C-->>B: success + amount
        O->>O: worker notifies after commit
    end
```

Concurrent claims serialize on the cheque row and cannot exceed the activation limit.

---

## 16. Telegram Stars purchase and refund sequences

### 16.1 Purchase

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant B as Bot
    participant P as PaymentService
    participant TG as Telegram
    participant DB as PostgreSQL
    participant L as WalletService

    U->>B: choose package (rendered buy carries a per-render request token)
    B->>P: create_order(package, user, request)
    P->>DB: BEGIN; lock user row; deterministic payload; insert or return existing; COMMIT
    Note over P,DB: repeated/concurrent delivery of the same render returns the same order
    P->>DB: BEGIN; claim created -> invoice_sent (message id still null); COMMIT
    alt claim won
        P->>TG: sendInvoice(currency=XTR, one price item, payload, start_parameter) [no open TX]
        alt definitive rejection
            P->>DB: status=failed; anomaly invoice_send_failed
        else delivered or ambiguous
            Note over P,DB: timeout/unknown keeps invoice_sent and null message id; anomaly invoice_delivery_unknown
            P->>DB: fill message id when returned; never change an advanced status or overwrite an id
        end
    else duplicate delivery or already sent
        P-->>U: invoice already pending; no second invoice
    end
    U->>TG: pay
    TG->>B: pre_checkout_query
    B->>P: validate order/user/amount/currency/expiry/status
    alt valid
        P->>TG: answerPreCheckoutQuery(ok=true) within 10s
        P->>DB: status=pre_checkout_passed
    else invalid
        P->>TG: answerPreCheckoutQuery(ok=false, message)
        P->>DB: status=failed/support_review
    end
    TG->>B: successful_payment
    B->>P: validate payload, amount, currency, charge id
    P->>DB: BEGIN; lock order; check charge unique/status
    P->>L: post stars_topup (payment clearing -> user)
    L->>DB: ledger transaction + entries
    P->>DB: status=paid; waiver row if stars >= threshold; outbox
    P->>DB: COMMIT
    P-->>U: Points credited
```

### 16.2 Refund saga

```mermaid
sequenceDiagram
    autonumber
    actor A as Admin/Support
    participant P as PaymentService
    participant DB as PostgreSQL
    participant TG as Telegram
    participant W as RefundWorker

    A->>P: open refund case (order, reason)
    P->>DB: BEGIN; SELECT order FOR UPDATE
    P->>DB: verify paid, charge_id, no terminal refund
    P->>DB: compute refundable = order.points_amount
    alt full amount reservable
        P->>DB: post refund_reserve (user_available -> refund_escrow)
        P->>DB: status=refund_pending; store reservation + operation_id
        P->>DB: COMMIT
        P->>TG: refundStarPayment(user_id, charge_id) [no open TX]
        alt confirmed success
            TG-->>P: ok
            P->>DB: BEGIN; lock order
            P->>DB: post refund_release (refund_escrow -> payment_clearing)
            P->>DB: status=refunded; revoke unused waiver; audit; COMMIT
        else definitive rejection
            TG-->>P: error (permanent)
            P->>DB: BEGIN; lock order
            P->>DB: post refund_cancel (refund_escrow -> user_available)
            P->>DB: status=paid; failure code; audit; COMMIT
        else timeout / unknown
            TG--xP: no definitive answer
            P->>DB: BEGIN; lock order
            P->>DB: status=reconciling; reconciling_since=now(); COMMIT
        end
    else insufficient or partial spend
        P->>DB: status=support_review; audit; COMMIT
        P-->>A: manual decision required; no Telegram call
    end
    W->>DB: find reconciling orders older than threshold
    W->>TG: getStarTransactions(offset/limit)
    alt refund present for charge
        W->>DB: finalize refund (refunded) once
    else no refund and provider state is clear
        W->>DB: release reservation (paid) once
    else still ambiguous
        W->>DB: keep reconciling; alert; never blind retry
    end
    W->>DB: recover refund_pending ops still reserved older than 60s
    alt reservation intact
        W->>DB: BEGIN; lock order; verify points/charge/own escrow; state=sent; COMMIT
        W->>TG: refundStarPayment [no open TX]
        W->>DB: apply same success/reject/unknown handling as above
    else reservation broken
        W->>DB: support_review with reason; no Telegram call
    end
```

Rules:

- The Telegram call happens strictly after the reservation commit and strictly outside any database transaction.
- `refund_pending` and `reconciling` both hold the Points in `refund_escrow`; the user cannot spend them concurrently.
- A repeated admin request returns the existing operation while it is non-terminal; a new operation is rejected.
- A partial refund requires an explicit admin decision, a separately reserved amount, and a separate operation ID.
- If the user already spent the Points and the full amount cannot be reserved, no external refund is attempted; the case goes to `support_review`.
- Reconciliation uses `getStarTransactions` where available and the stored `telegram_payment_charge_id`; it never guesses.
- `reserved` proves no external call was initiated; `sent` means one may have happened. Only aged `reserved` operations are recovered and claimed `reserved → sent` under the order row lock before the call. `sent`/`unknown` are reconciled from evidence, never re-called blindly.
- Recovery verifies the reservation against the immutable order (full amount, charge snapshot, order-owned funded escrow, existing owner). Any mismatch escalates to `support_review` in a durable transaction without using another account's escrow.
- One rendered buy action maps to one durable order through the unique payload; the invoice dispatch is claimed before the network call, so duplicate delivery sends at most one invoice. A new render still creates a new order.
- A definitive `sendInvoice` rejection fails the order. A timeout, transport/server error, or unexpected adapter error keeps the claimed `invoice_sent` state with a null message id, records `invoice_delivery_unknown`, and remains payable; there is no automatic resend. Abandoned orders still expire through the normal lifecycle.
- The message id is monotonic metadata: it may fill a null slot in `invoice_sent`, `pre_checkout_passed`, or `paid`, never changes an advanced status, never overwrites a different stored id, and records a durable anomaly for conflicts or closed-order responses.
- Settlement uses the stored `order.points_amount`. The Telegram Stars amount, currency, charge id, owner, and state are validated; the live conversion policy is not used to recompute credited Points.

---

## 17. Locale selection sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant B as Bot
    participant MW as I18nMiddleware
    participant US as UserService
    participant DB as PostgreSQL
    participant R as Redis
    participant CAT as Locale catalogs

    U->>B: /start (maybe language_code)
    B->>US: get_or_create(telegram_user)
    US->>DB: load user
    alt new user
        US->>US: choose locale = Telegram ru/en, else fallback ru
        US->>DB: insert user(locale, locale_source=telegram|fallback)
    else existing
        US->>US: saved users.locale wins
    end
    US->>R: cache locale
    B->>MW: next update
    MW->>R: get locale
    alt cache miss
        MW->>DB: load users.locale
        MW->>R: cache
    end
    MW->>CAT: bind gettext domain for locale
    B-->>U: localized greeting + ReplyKeyboard

    U->>B: change language
    B->>US: set_locale(manual)
    US->>DB: users.locale, locale_source=manual
    US->>R: update cache
    B->>B: re-render current screen; keep FSM data
    B-->>U: localized screen
```

Manual choice always overrides Telegram detection. Switching locale mid-FSM never clears form data.

---

## 18. Manual review and 24-hour escalation

```mermaid
sequenceDiagram
    autonumber
    actor P as Performer
    actor O as Owner
    actor M as Moderator
    participant B as Bot
    participant DB as PostgreSQL
    participant W as Worker

    P->>B: send screenshot
    B->>DB: validate attempt/reserve; insert submission pending_review
    B->>DB: outbox notify owner
    W->>O: review request
    alt owner approves
        O->>B: Approve
        B->>DB: settlement + completion (once)
        B->>P: reward credited
    else owner rejects
        O->>B: Reject + reason
        B->>DB: release reserve; submission rejected
        B->>P: rejection reason
    else owner requests resubmission
        O->>B: Request resubmission
        B->>DB: submission needs_resubmission; attempt waiting
        B->>P: send new evidence
    else 24h elapsed
        W->>DB: mark escalated; notify moderator
        W->>M: escalation
        M->>B: Approve/Reject
        B->>DB: settle/release once
    end
```

No automatic approval on timeout. An administrator/moderator must decide.

---

## 19. Bot permission loss and resume

```mermaid
sequenceDiagram
    autonumber
    participant TG as Telegram
    participant B as Bot
    participant DB as PostgreSQL
    participant W as Worker
    actor O as Owner

    TG->>B: my_chat_member update (bot demoted/removed)
    B->>DB: BEGIN
    B->>DB: update managed chat/access state
    B->>DB: pause affected campaigns/tasks (bot_lost_admin)
    B->>DB: outbox notify owners
    B->>DB: COMMIT
    W->>DB: remove paused tasks from Earn (or query filters them)
    O->>B: Check Access
    B->>TG: getChat/getChatAdministrators
    alt rights restored
        B->>DB: access ok; owner may Resume
        O->>B: Resume
        B->>DB: campaign/task active after budget/policy checks
    else still missing
        B-->>O: instructions to restore admin rights
    end
```

Resume is never automatic solely because a later check passes; the owner must act.

---

## 20. Wallet account status

```mermaid
stateDiagram-v2
    [*] --> active
    active --> frozen: admin/compliance hold
    frozen --> active: hold released
    active --> closed: balance 0 and no pending entries
    frozen --> closed: balance 0 and hold resolved
    closed --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `active` | Account created by the wallet service | Opening entry optional; account is usable |
| `active` | `frozen` | Admin/compliance reason; audit | No new debits/credits except documented resolution entries |
| `frozen` | `active` | Hold released; audit | Account usable again |
| `active`/`frozen` | `closed` | `balance = 0`; no pending entries; aggregate terminal | Account becomes read-only; never deleted |
| `closed` | — | Terminal | No postings; reopening requires a new account, not an update |

`user_available` accounts are normally never closed while the user exists. Escrow accounts close only after their campaign/attempt/cheque is terminal and the balance is zero.

---

## 21. Completion status (settled / reversed)

```mermaid
stateDiagram-v2
    [*] --> settled
    settled --> reversed: admin reversal / fraud correction
    reversed --> [*]
```

| From | To | Guard | Side effects |
|---|---|---|---|
| — | `settled` | Verifier pass; balanced settlement transaction committed | Completion row; counters; referral; outbox |
| `settled` | `reversed` | Admin role; reason; reversal policy; idempotency key | Compensating ledger transaction with `reverses_transaction_id`; `status='reversed'`; `reversal_transaction_id`; referral reversal policy applied; audit; outbox |

Rules:

- The original settlement transaction, the completion row, and `settlement_transaction_id` are never deleted or edited.
- A reversal never creates a negative user/escrow balance. If the performer already spent the Points, the reversal follows the documented debt/support policy; it does not silently overdraw.
- Reversing a completion does not rewrite already-accrued referral carry by default; a compensating referral entry with a reason is posted instead (see `docs/ECONOMY.md` §9.4).
- If the referral was `paid` and the referrer already spent it, the referral reversal goes to `support_review`; an accrued referral is cleared against `referral_payable` without touching the referrer's balance.
- `tasks.completed_count` is decremented only inside the same reversal transaction, never below zero.
- Only a `settled` completion is reversible. Attempts without a completion cannot be "reversed"; they are released/expired through the attempt flow.

---

## 22. Transition invariants

1. No campaign/task/attempt/cheque/order financial state changes outside an application service.
2. Every transition re-checks ownership/role/status inside the transaction.
3. Every transition that releases or settles money has a stable domain idempotency key and a balanced ledger transaction.
4. A status update and its ledger/outbox writes commit together.
5. Terminal states cannot be reopened by a callback; only explicit admin/owner operations may create a new record or documented transition.
6. Stale callbacks/updates never execute an old financial operation.
7. Every transition writes a safe audit event where the action affects money, access, moderation, or configuration.
8. `completed` is impossible while any attempt reservation is outstanding; `draining` is the only path from active work to completion.
9. No attempt is created without a reservation, and no reservation is created by viewing a card.
10. `update_id` never appears in a financial idempotency key or ledger reference.

---

## 23. State-flow acceptance checklist

- [x] Every enum value has a documented entry/exit or terminal state.
- [x] Campaign/task/attempt/submission/cheque/order/waiver/report/support/outbox/processed-update/auto-post/managed-chat transitions covered.
- [x] Sequence diagrams for all seven task types.
- [x] Campaign funding and settlement.
- [x] Cheque claim.
- [x] Stars purchase and refund.
- [x] Locale selection.
- [x] Manual review escalation.
- [x] Bot permission loss/resume.
- [ ] Implementation and transition tests (later phases).

---

## 24. Phase 4 implementation notes (subscription tasks)

Phase 4 implements the existing approved states without adding tables or enums.

### 24.1 Start, reservation, settlement

```text
[card view]                         no rows, no reservation
    |
    v
[Start] preflight (task/campaign active, capacity, escrow, owner, completion,
         Premium, country, target chat/type)          -> reject, no reservation
    |
    v
[Telegram] getChat -> type match; getChatMember(bot) -> admin/creator
           getChatMember(user) -> membership
    | temporary (429/network/5xx) -> retry message, no attempt, no pause
    | access loss -> pause campaign/task + owner outbox, no attempt
    | already member -> "already subscribed", no attempt
    v
[one transaction] insert attempt(active, expires_at) + lock campaign escrow
                  + post attempts_reserve key task_attempt_reserve:{id}
    |
    v
[Check] lock attempt/task/campaign/accounts
    | expired -> release to campaign escrow (attempt=expired)
    | task/campaign unavailable -> release (attempt=failed)
    | capacity reached -> release (attempt=failed)
    | membership passes -> settle (attempt=settled, completion, counters,
      waiver at settled_at, referral, outbox)
    | permanent verifier failure -> release (attempt=failed)
    | temporary verifier failure -> record last_check, keep attempt active
    v
[worker each cycle] expire_due_attempts -> release exactly once (attempt=expired)
                    process_due_notifications -> send/retry/dead-letter
```

Rules implemented:

- The attempt row and the `attempts_reserve` transaction commit together under task/campaign locks.
- The attempt escrow account is owned by the attempt ID; a sequence value is reserved before insert so no other attempt can share the account.
- `task_attempt_settlement:{attempt_id}` and `task_attempt_release:{attempt_id}` make settlement/release idempotent. A second terminal call observes `settled`/`failed`/`expired` and returns without posting.
- Fee waiver selection is evaluated inside settlement using `settled_at`. The attempt's base `fee_rate_bps` remains unchanged as historical evidence.
- For manual campaigns, `active` campaigns become `draining` when capacity, escrow, or expiry removes the last usable slot, and `completed` is set only when `completed_count` reaches capacity. No new attempt is created from `draining`, but outstanding attempts may settle or release. Auto campaigns follow the reservation-aware rules in section 27: capacity `draining` only at `C >= M`, temporary reservation pressure stays `active`, and escrow invariant anomalies pause for `policy_review`.
- Referral rewards are created only after a completion exists and are funded from `marketing_budget` when possible; otherwise they are stored as accrued `referral_payable` liability.

### 24.2 Permission loss and restoration

```text
my_chat_member(new status)
    |
    +-- administrator/creator -> update managed chat access metadata only
    |                            (campaign stays paused; no auto-resume)
    |
    +-- member/restricted/left/kicked
            -> pause ACTIVE/DRAINING campaigns whose target_chat_id matches
               pause_reason=bot_lost_admin; pause active tasks
               keep attempt rows and reservations untouched
               enqueue owner notification through the outbox
```

A temporary Telegram API failure is not a `my_chat_member` access-loss event and never invokes this transition.

### 24.3 Hide, report, country

- Hide inserts `user_hidden_tasks` with `ON CONFLICT DO NOTHING`; it changes no task, campaign, attempt, or wallet row.
- Report inserts one `reports` row with `target_type=task`, the reporter, a validated reason, and an optional bounded comment. Open/in-review/escalated reports within the configured window reject rapid duplicates.
- Country selection writes only `users.country_code` and `country_selected_at` from an explicit selector; there is no geolocation path.

### 24.4 Localization and callbacks

- All new screens, buttons, errors, empty states, expiry/rate-limit messages, country names, and notifications exist in RU and EN with identical message IDs and placeholders.
- Changing language updates `users.locale`; attempt state, amounts, and expiry live in PostgreSQL and are never rebuilt from localized text.
- Callback payloads remain language-neutral and include owner and issue time. Foreign or older-than-15-minute callbacks are rejected; a report FSM is cleared by main-menu and section navigation.

---

## 25. Phase 7 advertiser campaign lifecycle

### 25.1 Transitions

| From | Event | To | Notes |
|---|---|---|---|
| — | Wizard final confirmation + funding | `active` | Draft and task are created in the same transaction; task becomes active. |
| `active` | Owner pause | `paused` | Task becomes `paused`; listing stops immediately. |
| `paused` | Owner resume | `active` | Allowed only for `pause_reason = owner_paused`, target structurally valid, not expired, and escrow ≥ one gross cost. |
| `active` (manual) | Budget exhausted | `draining` | Existing manual-campaign settlement behavior; no new attempts. Auto campaigns never treat an escrow discrepancy as generic budget exhaustion or enter `draining` with `C < M` |
| `active` / `paused` / `draining` | Owner cancellation | `cancelled` or `draining` | Immediate `cancelled` when no active reservation; otherwise `draining` + `cancellation_requested_at`. |
| `draining` (cancellation pending) | Last reservation resolves | `cancelled` | Shared finalizer refunds the newly unreserved escrow once. |
| `active` / `paused` / `draining` | Cancellation while reservations exist | `draining` | Existing attempts settle or release normally. |
| `completed` / `cancelled` / `rejected` / `expired` | Any owner action | unchanged | Terminal; resume/pause rejected. |

### 25.2 Final confirmation sequence

1. Handler validates callback ownership/freshness and FSM data.
2. One unit of work calls `CampaignService.create_and_fund`.
3. `create_draft` takes an advisory lock on `campaign_create:{creation_key}`, returns the existing campaign on a duplicate, or inserts the draft campaign, task, and countries.
4. `confirm_draft` locks the task then the campaign, revalidates owner, status, and `funding_seq`, locks the owner available account and campaign escrow, and rejects an insufficient balance.
5. It inserts the funding operation, posts `CAMPAIGN_FUND`, marks the operation confirmed, sets `funding_seq = 1`, activates the campaign/task, and enqueues the activation notification.
6. Commit. Any failure rolls back the draft, task, operation, ledger rows, and outbox row together.

### 25.3 Pause/resume sequence

1. Lock tasks (`ORDER BY id`) then the campaign with `FOR UPDATE`.
2. Verify owner and status.
3. Pause: campaign `paused` + `owner_paused`, active tasks `paused`; enqueue notification.
4. Resume: require `owner_paused`, check expiry and escrow ≥ one gross cost, verify target shape, then set campaign/tasks active and clear pause fields; enqueue notification.
5. Commit.

### 25.4 Cancellation sequence

1. Lock in the documented global order: source/`AutoCampaign` when present, then the campaign, then tasks ordered by id, then active attempts ordered by id (`FOR UPDATE OF task_attempts`), the same campaign → task → attempt order used by settlement/release.
2. Verify owner. A `cancelled` campaign is a no-op; terminal `completed`/`rejected`/`expired` campaigns are rejected.
3. Set `cancellation_requested_at`; cancel all non-terminal tasks so no new attempt can start.
4. Refund the current unreserved campaign-escrow balance once.
5. Count active attempts. If any remain, set `draining` + `draining_started_at` + `pause_detail='cancellation_pending'` and return `pending`. Otherwise set `cancelled`, clear draining fields, enqueue the cancellation notification, and commit.
6. When an attempt settles or releases, `SettlementService` returns its reservation to campaign escrow and calls the shared finalizer. The finalizer re-checks the active count and, at zero, refunds the escrow once and closes the campaign.
7. The worker also sweeps `draining` campaigns with `cancellation_requested_at` and no remaining holds, so a missed inline finalization is still corrected.

### 25.5 Race behavior

- **Duplicate confirmation:** advisory lock + unique `creation_key` + `funding_seq` produce one campaign and one funding operation.
- **Last-capacity start:** `create_attempt` locks the task/campaign and rechecks capacity; only one attempt wins.
- **Pause vs start:** both lock the task then campaign; the loser sees the other's committed status and fails safely.
- **Cancellation vs start:** cancellation locks attempts/tasks/campaign; a start that committed first is preserved and refunded after release; a start that loses sees a cancelled task/campaign.
- **Duplicate cancellation:** the second caller locks after the first commit, sees `cancelled`, and returns `changed = false` with no second refund.
- **Settlement vs completion:** settlement locks the attempt; the second caller sees `settled` and returns the duplicate outcome; one completion row and one ledger transaction.
- **Duplicate/stale/forged callbacks:** owner id and issue time are checked before any service call; service operations are idempotent.

---

## 26. Phase 11 mandatory subscription flows

### 26.1 Owner management

1. The menu action `menu.mandatory_subscriptions` opens the owner home. The handler re-resolves the trusted global config independently; the callback payload never decides whether a policy is global.
2. Home lists managed chats. Owner-only operations lock the target config/chat item and re-check `owner_id`.
3. Add flow: `add_channel`/`add_group` sets a short-lived FSM state and asks for a public username/link or numeric ID. The handler parses the target locally, calls `getChat` and `getBotChatMember` with no transaction open, then persists the managed chat and inserts it into the default config as required in one new transaction.
4. Private invite links are a separate FSM step for an existing chat. The link is normalized, encrypted, and fingerprinted; only a masked marker is rendered back.
5. Reordering lock all items, parks their orders above the current maximum, flushes, swaps, then assigns contiguous orders. Repeated clicks are no-ops at the edges.
6. Removing a chat soft-removes it, pauses its access state, and deletes its items from the owner's configs. It is not resurrected by later membership events.

### 26.2 Participant verification

```mermaid
sequenceDiagram
    autonumber
    actor P as Participant
    participant H as Handler
    participant DB as PostgreSQL
    participant T as Telegram
    P->>H: Verify callback
    H->>H: validate owner, freshness, action, resource scope
    H->>DB: read check plan (config, items, access state)
    DB-->>H: snapshot
    H->>T: getChatMember per resource (no transaction open)
    T-->>H: member/administrator/creator/restricted/left/kicked or error
    H->>H: map outcomes and derive candidate aggregate
    H->>DB: lock owner/config/chats/items and revalidate the snapshot
    alt snapshot still current
        H->>DB: insert check run + update observed access problems
        H-->>P: per-resource statuses, aggregate, retry hint
    else policy changed in flight
        H->>DB: insert error run (snapshot_valid = false, candidate result)
        H-->>P: fail-closed error; no pass, no gate access
    end
```

Aggregate rules:

- required pass only → `pass`;
- any required definite miss (`not_member`, `pending_request`) → `fail`;
- required pass + unresolved → `partial`;
- only unresolved/error required items → `error`;
- no items → `error`; optional-only config → `pass` for display but is never a global gate.

Temporary failures remain `rate_limited` or `temporary_failure`. They never become `not_member`, never grant access, and never cause a busy loop; the UI shows a localized retry hint and preserves `retry_after`.

### 26.3 Global gate (`/start`)

1. If `MANDATORY_GLOBAL_CONFIG_ID` is unset, `/start` is unchanged.
2. The handler resolves the trusted policy (active + trusted `admin` owner + at least one required item). Missing/invalid policy → no gate.
3. A non-admin user with a trusted active policy gets a fresh check before the main menu. The final decision revalidates the policy under locks (26.6). A passing report continues to the menu; a failing/partial report shows the resource list and URL buttons and does not show the menu; an `error` report shows a localized unavailable message and does not grant access. If the policy is no longer trusted, active, or resolvable at the final boundary, the gate denies.
4. Admin users and owners can still open management screens to repair resources. Unrelated callbacks are never gated.

### 26.4 Access loss and restoration

1. `my_chat_member` locks every matching `managed_chat` row that the owner has not removed. Owner-removed rows are left untouched and are never resurrected.
2. Observed `bot_member_status` and `last_checked_at` update. One outbox notification is enqueued per real status transition; the idempotency key includes the managed-chat row, update id, and new status, so redelivery does not duplicate.
3. Loss pauses campaigns (Phase 4 behaviour), sets `can_check_members = false`, and moves the mandatory resource to `missing_rights`, `chat_not_found`, or `kicked`. A manual pause stays `paused`.
4. Restoration updates the observed permission to administrator, but the lifecycle stays blocked and `can_check_members` stays false. Restoration never resumes a campaign or the mandatory config.
5. Recovery is explicit: a successful owner Check Access records the fresh observation and sets `can_check_members = true`, but the lifecycle remains blocked (`paused` or the prior access-loss state). Only an explicit owner Resume changes it to `ok`.
6. Resume requires: not removed, `can_check_members = true`, `bot_member_status` currently an administrator/creator, and a resumable lifecycle. Otherwise it returns `resume_needs_check`.
7. A config resume additionally requires every listed chat to be `ok` with `can_check_members = true`; otherwise the owner must check and resume each affected resource.
8. Transient Telegram failures (`rate_limited`, `network`, `server`, `unknown`, `invalid_request`) update no persisted access field. They surface a localized retryable error with `retry_after` and do not clear a healthy or blocked state.

### 26.5 Access-state separation

| Field | Meaning |
|---|---|
| `bot_member_status` | Last definitive Telegram bot-member observation, or a definitive access-failure marker. Never a transport error string. |
| `access_state` | Resource lifecycle: `ok`, `paused`, `missing_rights`, `chat_not_found`, `kicked`, or `unknown`. |
| `can_check_members` | A fresh successful access check has confirmed the bot can check members. A pause invalidates it; restoration does not set it. |
| `removed_at` | The owner removed the resource. Distinct from a bot kick or missing rights. |

| Event | `access_state` | `can_check_members` | Notes |
|---|---|---|---|
| Successful add/resolve | `ok` | `true` | Explicit owner action with a fresh Telegram resolution |
| Manual Pause | `paused` | `false` | Observed permission metadata unchanged |
| Check Access success while paused | `paused` | `true` | No implicit resume |
| Check Access success while access-loss-blocked | blocked | `true` | Fresh check recorded; explicit Resume still required |
| `my_chat_member` loss | `missing_rights` / `chat_not_found` / `kicked` | `false` | Manual pause stays `paused` |
| `my_chat_member` restoration | unchanged (blocked) | `false` | Observed permission becomes administrator only |
| Resume | `ok` | `true` | Only explicit transition to active |
| Remove | `paused` plus `removed_at` | `false` | Never resurrected by a later check or update |
| Transient Telegram error | unchanged | unchanged | Not proof of loss or restoration |

### 26.6 Final-decision snapshot revalidation

The read that builds a check plan and the write that records its result are separate transactions; Telegram is awaited between them. The write transaction is the decision boundary and never trusts the in-memory plan or aggregate by itself.

1. Lock `users` (when global trust must be rechecked), then the config, then all current and planned managed chats in id order, then all config items; re-read each row with `populate_existing=True`.
2. Require the same config owner, name, active state (when required), trusted-admin owner (for the global gate), and at least one required item.
3. Require the current item mapping to equal the planned mapping of `managed_chat_id` → (`telegram_chat_id`, `is_required`). Ordering changes alone keep the association because results are keyed by the managed-chat id.
4. Require every current policy resource to be owned by the same owner, not removed, `access_state = ok`, `can_check_members = true`, and unchanged `updated_at` since the snapshot.
5. On a concurrent mismatch, persist `error` with reason `policy_changed`; a resource that was already blocked in the snapshot and is still blocked persists `error`/`resource_unavailable`. Keep the per-item outcomes, store `snapshot_valid = false` and `candidate_result`, and return no `PASS`. Do not retry, do not auto-resume, and do not write a new access observation over a concurrent pause.
6. If the policy becomes unresolved after the global gate's entry check, deny with the localized unavailable message instead of showing the menu.

Handled concurrent mutations include resource Pause, config pause, newly added required items, required/optional changes, config item removal/replacement, resource removal, chat identity/association change, reordering (safe), and trusted-admin revocation. A no-change control still passes.

### 26.7 Optional-resource precedence in final validation

This refines step 4 of 26.6 to match ADR-115 and ADR-119:

- **All items (required and optional):** the exact item mapping `managed_chat_id` → (`telegram_chat_id`, `is_required`), config identity, chat ownership, Telegram chat id, and `removed_at IS NULL` are still validated. Adding, removing, or replacing any item — including an optional one — or changing its required flag or identity invalidates the snapshot.
- **Required items only:** `access_state = ok`, `can_check_members = true`, and unchanged `updated_at` gate the aggregate outcome. A concurrent required-resource pause, access loss, removal, or mutation still fails closed.
- **Optional items:** paused state, `can_check_members = false`, blocked lifecycle, lost bot access, an erroring access check, and `updated_at` changes from access-state transitions do not block a pass. The optional item's individual outcome is still recorded in the report and check run. Optional resources are never gates.

The required-resource check remains unchanged: a healthy required resource passes even when an optional resource is paused before verification, lacks fresh access confirmation, received a definitive Telegram access error, is already blocked, or is paused while `getChatMember` is in flight.

---

## 27. Phase 12 auto channel flows (corrective hardening)

### 27.1 Verified username identity and staleness

The canonical identities are `auto_source_connections.telegram_chat_id` and `(source_chat_id, source_message_id)`; a username is never a key. `verified_username` is the only username used to build new task URLs.

```text
source active, clean
  |-- observed post/edit has no valid public username, or username != verified_username
  |     -> username_stale = true, ingestion_enabled = false
  |     -> affected AutoCampaign rows: is_active = false, queue_epoch += 1
  |     -> pending/processing work: cancelled (failure_code = username_stale)
  |     -> ACTIVE campaign -> paused (target_unavailable / username_stale), ACTIVE tasks -> paused
  |     -> owner notified via outbox (notify.auto_source.username_changed; idempotency keyed by source connection + Telegram update id)
  |     -> post retained as skipped tombstone (source_url = null); already-started attempts untouched
  v
source stale (new ingestion, task creation, catalogue rendering and Starts blocked;
              old task URLs never rewritten or reused, even after rename + re-verify)
  |-- owner explicitly selects the same canonical chat id via fresh ChatShared
  |     -> verified_username/username replaced, username_stale = false,
  |        username_verified_at set, ingestion_enabled = true
  |     -> owner notified (auto_source.reverified + auto_source.connected)
  |     -> campaigns/tasks are NOT auto-resumed; owner acts explicitly
  v
source clean again (new posts produce new tasks with the newly verified URL)
```

`edited_channel_post` with a missing/changed username marks the source stale before the edit/cancel flow; an edit of an already-known post retains the canonical tombstone/identity. Manual `view_post` tasks have no source identity and are unaffected.

### 27.2 Ingestion, worker queue, reservation pressure and exhaustion

```text
channel_post
  |-- source stale -> skipped tombstone, no work
  |-- source active but observed username missing/changed -> mark stale + skipped tombstone
  |-- duplicate (source_chat_id, source_message_id) -> no new work
  |-- active campaign -> bounded work queue (queue_full -> terminal deferred_queue_full + notice)
  v
worker leases work and revalidates source/campaign/epoch/post/work/campaign/task
  |-- campaign already policy_review -> CANCELLED failure_code=escrow_anomaly_policy_review
  |-- stale epoch / inactive campaign -> CANCELLED campaign_inactive
  |-- escrow invariant anomaly (missing/negative account, or C < M with R < G
  |     unreconciled by R + E + F + C*G = B0, regardless of reservation pressure)
  |     -> route campaign PAUSED/policy_review (AutoCampaign inactive, queue_epoch += 1,
  |        audit + policy_review ticket + owner outbox pause notice; no refund or ledger movement)
  |     -> FAILED failure_code=escrow_anomaly_policy_review, no task
  |-- username_stale/mismatch -> CANCELLED failure_code=username_stale
  |-- deferral expired -> EXPIRED failure_code=deferral_expired
  |-- C >= M -> AutoCampaign deactivated + queue_epoch += 1 -> SKIPPED capacity_reached
  |-- C < M and C + A >= M -> PENDING failure_code=reservation_pressure, attempt_count += 1,
  |                             lease cleared, next_attempt_at += backoff (bounded by deferral age)
  |-- post edited -> CANCELLED failure_code=post_edited
  |-- otherwise -> create task with URL from verified_username -> work task_created
```

- **Temporary reservation pressure** (`C < M` and `C + A >= M`): campaign stays `ACTIVE`, `AutoCampaign.is_active = true`, epoch unchanged; new Starts are rejected with reservation pressure; posting work defers and retries; a released attempt reopens capacity, so deferred/new work proceeds with no refund or completion. This classification applies only after the financial invariant `R + E + F + C*G = B0` reconciles; an unreconciled total under apparent pressure is an anomaly, not valid pressure.
- **Permanent exhaustion** (`C >= M`): no new ingestion/task creation; `AutoCampaign` deactivated and `queue_epoch` incremented; existing live attempts resolve normally; the campaign transitions to `completed` only at `C >= M` with zero active reservations and no invariant anomaly, and `B0 mod G` is refunded once.
- **Escrow invariant anomaly** (`C < M` with `R < G` that does not reconcile via `R + E + F + C*G = B0`, regardless of reservation pressure; negative escrow balance; or missing campaign-escrow account): fail closed to `PAUSED` with `pause_reason = policy_review` and `pause_detail = escrow_anomaly_policy_review`; deactivate `AutoCampaign` and increment `queue_epoch` once; reject new Starts/task creation; preserve remaining and active-attempt escrow with no automatic refund or compensating ledger movement; active attempts resolve under normal settlement/release rules; pause active/paused tasks; persist an `AdminAuditLog`, an open `policy_review` `SupportTicket`, and one idempotent owner outbox notice; residual pending work is swept as `CANCELLED` with the anomaly failure code. Owner Resume/cancel/expire cannot clear or bypass the pause. Phase 12 persists the audit, ticket, and owner notification but does not implement a privileged ticket-resolution or campaign-review UI or any automated resolution workflow; policy-review cases remain blocked and require authorized operator intervention until that subsystem exists. Locked Start routes a persisted anomaly to the same review state before rejecting, without leaving partial attempt/escrow rows, and a missing escrow account is never recreated. No residual capacity-related auto `DRAINING` state with `C < M` is allowed.
- **Expiry drain**: `pause_detail = expiry_pending`, `cancellation_requested_at` set, unreserved escrow refunded immediately, live reservations resolve under normal rules, final state `expired` at zero active attempts.
- **Cancellation drain**: `cancellation_requested_at` set, unreserved escrow refunded immediately, live reservations resolve under normal rules, final state `cancelled` at zero active attempts.
- Manual campaigns retain the generic escrow-exhaustion behavior (`draining` + `budget_exhausted`); the auto anomaly and reservation-pressure rules above do not change manual-campaign semantics.

### 27.3 Auto campaign wizard

`title -> budget -> gross cost per completion -> expiry (1–365 days or skip) -> Premium-only (yes/no) -> countries (supported codes or skip) -> preview -> confirm`.

- Validation errors and every new screen/keyboard string exist in RU and EN.
- Preview shows title, channel, budget, gross cost, derived `max_completions = floor(B0/G)`, expiry, countries, and Premium-only.
- Confirmation builds `AutoCampaignDraft` with `premium_only`, `countries`, `expires_at`, and `creation_key`; stale/unsafe sources reject campaign creation with `source_username_stale`.
- No scheduling, custom text, or retention controls are exposed; the manual advertiser wizard is unchanged.

### 27.4 Settlement and release locking/finalization

- Discovery is non-locking. Locks then follow `User -> AutoSourceConnection -> AutoCampaign -> Campaign -> Task -> TaskAttempt` (child evidence after attempt); attempt ownership and task linkage are revalidated after locking.
- Reaction, manual-submission, and Web App paths use the same `lock_attempt_context`; `view_post` discovery is non-locking before settlement.
- A capacity-related drain finalizes on the release that leaves zero active reservations and `C >= M` (auto); finalization is idempotent and completion remainder refund is issued at most once. Auto anomaly classification runs before release and finalization/refund transitions: missing/negative/unreconciled escrow routes the campaign to `PAUSED`/`policy_review` with no refund, compensating ledger movement, or recreated escrow account; active attempts still resolve normally, and duplicate settlement/completion early returns apply the same anomaly route.
- Auto-campaign completion requires `C >= M` independently established with no escrow invariant anomaly; a capacity-related auto drain with `C < M` never stays or finalizes as `DRAINING`/`COMPLETED`. Residual queued work for an inactive policy-review campaign sweeps with `failure_code = escrow_anomaly_policy_review`.
- Expiry/cancellation drains keep their explicit reason and are finalized by `maybe_finalize_cancellation` only when no active reservation remains; auto finalization checks for an escrow anomaly before refunding or closing, while manual campaigns keep their existing behavior.

### 27.5 Polling singleton liveness and offset safety

```text
runner holds advisory lock on dedicated connection
  |-- liveness monitor probes periodically (serialized with runner probes)
  |     |-- lock/connection lost -> lost_event set
  |-- getUpdates blocked
  |     |-- lost_event set -> cancel getUpdates -> PollingLockLostError
  |-- getUpdates returns
  |     |-- revalidate lock before processing batch -> loss raises before any update
  |     |-- before each critical update revalidate lock -> loss raises before processing/ack
  |     |-- critical update transaction: inbox claim + domain effect + processed mark commit
  |     |-- only then offset = update_id + 1
  v
lock loss terminates runner; batch is not processed, offset not advanced past uncommitted work,
and the runner never silently reconnects; lock connection is always released/closed in finally.
```
