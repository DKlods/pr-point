# PR Point — Economy and Ledger (Phase 0)

**Status:** Approved design — ledger implemented through Phase 2; Earn settlement implemented through Phase 6  
**Date:** 19 November 2026 (Phase 6 record added 30 November 2026)  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (9 December 2026):** Integer fee/reward/referral formulas, wallet accounts, double-entry posting, idempotency, referral accrual/settlement, reconciliation, campaign reservation/settlement/release for all seven Earn task types, cheque funding/claim/cancel/expiry, the account read model, posted-transaction history, configurable referral rates, data-driven level assignment, and Telegram Stars top-ups/refunds with fee waivers are implemented and tested against PostgreSQL 18.7. The multi-day retention hold is not implemented yet; its schema exists.

---

## 1. Principles

1. Points are an internal unit; they are not withdrawable and have no v1 conversion to fiat or crypto.
2. Points are integers. No `float`, `Decimal` money arithmetic, or fractional balances for user/escrow accounts.
3. PostgreSQL is the source of truth. Redis never holds wallet truth.
4. Every financial movement is a balanced double-entry ledger transaction.
5. Every financial operation has a unique idempotency key.
6. Every ledger entry is immutable; corrections are compensating transactions.
7. No task handler, admin handler, or worker directly edits a balance. Only the wallet/ledger service posts transactions.
8. Policy values are configurable and snapshotted on the records they affect.
9. Referral fractions are preserved with an integer carry, not dropped.
10. A settlement is final when committed; a failed notification never reverses it.

---

## 2. Account model

The generic `platform_treasury` account is replaced by explicit accounts. No negative "treasury" balance is used to finance anything.

| Account type | Owner | Normal balance | Purpose | Signed balance rule |
|---|---|---|---|---|
| `user_available` | user | credit | Spendable Points | `balance >= 0` |
| `campaign_escrow` | campaign | credit | Funded budget not yet reserved or refunded | `balance >= 0` |
| `attempt_escrow` | attempt | credit | One attempt's reserved gross cost | `balance >= 0` |
| `cheque_escrow` | cheque | credit | Unclaimed cheque value | `balance >= 0` |
| `refund_escrow` | star order | credit | Points reserved for a Stars refund in flight | `balance >= 0` |
| `platform_fee_revenue` | system | credit | Collected platform fees available for allocation | `balance >= 0` |
| `marketing_budget` | system | credit | Funded, spendable referral marketing pool | `balance >= 0` |
| `referral_payable` | system | credit | Accrued, unpaid, non-spendable referral obligations | `balance >= 0` |
| `referral_expense` | system | debit | Explicit unfunded referral expense | `balance <= 0` |
| `platform_adjustment` | system | equity clearing | Audited admin credits/debits | may be negative; every entry tied to an audit row |
| `payment_clearing` | system | external contra | Stars value received/refunded | may be negative |

Sign convention: a positive entry credits an account; a negative entry debits it. `referral_expense` is the only account whose normal balance is debit, so its signed balance is zero or negative. It is an explicit profit-and-loss expense, not a funding source, not spendable by users, and not a "treasury".

Hard invariants:

1. `user_available`, `campaign_escrow`, `attempt_escrow`, `cheque_escrow`, `refund_escrow`, `platform_fee_revenue`, `marketing_budget`, and `referral_payable` are never negative.
2. `referral_expense` is never positive.
3. `payment_clearing` may be negative; its magnitude is reconciled against paid/refunded Stars orders.
4. Referral rewards are paid only from `marketing_budget`; if the budget is insufficient, the obligation is accrued in `referral_payable` against `referral_expense` and is not spendable by the referrer.
5. Platform fees are never silently invented. `platform_fee_revenue` is increased only by a balanced settlement transaction.
6. `platform_adjustment` may be negative only as the cumulative net of individually audited admin operations. Every entry references an `admin_operations` row with actor, reason, and idempotency key. It is never used to fund referrals or to mask a reconciliation failure.

Every account has a materialized `balance` and an immutable entry history. Reconciliation proves `balance = SUM(entries.amount)`.

---

## 3. Units and configuration

| Parameter | Setting key | Initial value | Range |
|---|---|---:|---|
| Points per Star | `economy.points_per_star` | 10 | `>= 1` |
| Platform fee | `economy.platform_fee_bps` | 1,000 (10%) | `0..10,000` |
| Minimum gross cost | `economy.min_gross_cost` | 1 | `>= 1` |
| Maximum gross cost | `economy.max_gross_cost` | 1,000 | `>= min` |
| Maximum campaign budget | `economy.max_campaign_budget` | 1,000,000 | `>= max_gross` |
| Referral standard rate | `economy.referral_standard_bps` | 1,000 (10%) | `0..10,000` |
| Referral Premium rate | `economy.referral_premium_bps` | 1,000 (10%) | `0..10,000` |
| Minimum cheque | `economy.min_cheque` | 10 | `>= 1` |
| Fee waiver minimum Stars | `economy.waiver_min_stars` | 50 | `>= 1` |
| Fee waiver duration | `economy.waiver_hours` | 24 | `>= 1` |
| Withdrawals | `economy.withdrawals_enabled` | false | must remain false in v1 |

Basis points (`bps`) are integers where 10,000 bps = 100%.

All settings are stored in `settings`, validated by Pydantic, and snapshotted on campaigns/completions where they affect money.

---

## 4. Core integer formulas

Let:

- `G` = gross advertiser cost per completion, in whole Points;
- `fee_bps` = effective platform fee in basis points;
- `R` = performer reward;
- `F` = platform fee.

### 4.1 Fee and performer reward

```text
F = (G * fee_bps) // 10000          # integer floor
R = G - F
```

Therefore:

```text
F + R = G
R >= 0
```

Flooring the fee (not rounding up) guarantees a positive performer payout for every positive gross amount. This is the explicit v1 rounding rule.

### 4.2 Fee waiver

The attempt snapshots the campaign's base fee policy at creation. Waiver eligibility is decided **only at settlement**, from the user's active `fee_waivers` rows and `settled_at` (ADR-064). Starting or viewing a task neither reserves nor consumes waiver time.

If a valid waiver applies at settlement time:

```text
fee_bps = 0
F = 0
R = G
```

The completion stores `fee_rate_bps = 0`, one effective `fee_waiver_id`, and the resulting `platform_fee`/`performer_reward`. A completion is written once by the settlement transaction; history is never recalculated, and a repeated settlement returns the stored completion. The default waiver is a time window that may cover several settlements inside it, not a single-use token; a capped entitlement would need an explicit counter added by migration.

### 4.3 Referral reward

Let:

- `R` = settled performer reward (after fee and after any waiver);
- `ref_bps` = referral rate for this referrer/referee (standard or Premium);
- `carry` = previous numerator in ten-thousandths of a Point, `0..9999`.

`ref_bps` is read at settlement from `economy.referral_standard_bps` or
`economy.referral_premium_bps`, selected by the referred user's `is_premium`
snapshot. Missing or invalid settings fall back to 1000 bps per key. The chosen
rate is stored on the reward row, so later setting changes never recalculate
historical rewards.

```text
raw       = R * ref_bps + carry
reward    = raw // 10000
carry_new = raw % 10000
```

`reward` whole Points are credited to the referrer from the platform's marketing budget; `carry_new` is stored in `referral_carries` for `(referrer_id, ref_bps)`. If the marketing budget cannot cover the reward, the whole Points are accrued as a non-spendable `referral_payable` obligation instead. Section 9 defines both postings exactly.

This preserves the exact fraction over time. No float is used.

### 4.4 Campaign capacity

```text
max_completions = budget_total // gross_cost_per_completion
remainder       = budget_total % gross_cost_per_completion
```

The remainder stays in campaign escrow and is refunded on cancellation/completion. The escrow balance, not `max_completions`, is the hard spending limit.

### 4.5 Cheque split

```text
valid if amount_total % activation_limit == 0
amount_per_activation = amount_total // activation_limit
```

Non-divisible combinations are rejected before any reservation.

### 4.6 Stars conversion

```text
points_amount = stars_amount * points_per_star
```

Both are integers. The order stores both amounts immutably.

---

## 5. Worked fee examples

| Gross `G` | Fee bps | Fee `F` | Performer `R` | Notes |
|---:|---:|---:|---:|---|
| 1 | 1000 | 0 | 1 | One-Point edge: fee floors to zero |
| 2 | 1000 | 0 | 2 | Fee still zero |
| 9 | 1000 | 0 | 9 | Fee still zero |
| 10 | 1000 | 1 | 9 | First Point of fee |
| 11 | 1000 | 1 | 10 | |
| 99 | 1000 | 9 | 90 | |
| 100 | 1000 | 10 | 90 | Canonical example |
| 100 | 0 | 0 | 100 | Waiver active |
| 100 | 2500 | 25 | 75 | Example of configurable rate |

Do not describe the gross amount as the performer's reward. The preview must show both.

---

## 6. Ledger posting examples

Sign convention: positive = credit to account, negative = debit from account. Every transaction sums to zero.

### 6.1 Campaign funding — 1,000 Points

| Account | Amount |
|---|---:|
| `user_available(owner)` | −1,000 |
| `campaign_escrow(campaign)` | +1,000 |
| **Sum** | **0** |

Idempotency key: `campaign_fund:{campaign_id}:{funding_operation_id}`.

### 6.2 Reserve one attempt — 100 Points

| Account | Amount |
|---|---:|
| `campaign_escrow(campaign)` | −100 |
| `attempt_escrow(attempt)` | +100 |
| **Sum** | **0** |

Idempotency key: `task_attempt_reserve:{attempt_id}`.

### 6.3 Settle — 100 gross, 10% fee

| Account | Amount |
|---|---:|
| `attempt_escrow(attempt)` | −100 |
| `user_available(performer)` | +90 |
| `platform_fee_revenue` | +10 |
| **Sum** | **0** |

Idempotency key: `task_attempt_settlement:{attempt_id}`.

### 6.4 Settle with a funded referral — 100 gross, 10% fee, 10% referral

Referral = 10% of 90 = 9 Points. The marketing budget is assumed to hold at least 9 Points.

Settlement transaction:

| Account | Amount |
|---|---:|
| `attempt_escrow(attempt)` | −100 |
| `user_available(performer)` | +90 |
| `platform_fee_revenue` | +10 |
| **Sum** | **0** |

Referral transaction (same DB transaction, separate ledger transaction):

| Account | Amount |
|---|---:|
| `marketing_budget` | −9 |
| `user_available(referrer)` | +9 |
| **Sum** | **0** |

Idempotency key: `referral_reward:{settlement_id}`. Net platform fee retained: 1 Point; marketing budget reduced by 9. Both ledger transactions commit atomically with the completion and referral reward row.

### 6.5 Settle under fee waiver — 100 gross, referral 10%

Settlement:

| Account | Amount |
|---|---:|
| `attempt_escrow(attempt)` | −100 |
| `user_available(performer)` | +100 |
| **Sum** | **0** |

Referral, when the marketing budget covers it:

| Account | Amount |
|---|---:|
| `marketing_budget` | −10 |
| `user_available(referrer)` | +10 |
| **Sum** | **0** |

No account goes negative. If the marketing budget is below 10, the referral is accrued instead; see 6.15.

### 6.5a Unfunded referral accrual and later settlement

Marketing budget balance is 0, reward is 10 Points.

Accrual transaction (reward is **not** spendable):

| Account | Amount |
|---|---:|
| `referral_expense` | −10 |
| `referral_payable` | +10 |
| **Sum** | **0** |

The referral row is `status='accrued'`; the referrer's `user_available` is unchanged and the Points cannot be spent.

Later, when marketing funds are allocated, settlement is one balanced transaction:

| Account | Amount |
|---|---:|
| `marketing_budget` | −10 |
| `referral_expense` | +10 |
| `referral_payable` | −10 |
| `user_available(referrer)` | +10 |
| **Sum** | **0** |

Net effect equals the funded path in 6.4: marketing budget −10, referrer available +10, no residual expense. The transaction may be split into an allocation transaction and a payment transaction; both halves must still balance on their own.

Idempotency keys: `referral_accrual:{settlement_id}` and `referral_settlement:{referral_reward_id}:{payout_operation_id}`.

### 6.5b Stars refund reservation

A refund is a saga, not a single update. Step 4 of the saga reserves the refundable Points in a dedicated escrow before any external call:

| Account | Amount |
|---|---:|
| `user_available(buyer)` | −500 |
| `refund_escrow(order)` | +500 |
| **Sum** | **0** |

If Telegram confirms the refund, the reservation becomes the external compensation:

| Account | Amount |
|---|---:|
| `refund_escrow(order)` | −500 |
| `payment_clearing` | +500 |
| **Sum** | **0** |

If Telegram definitively rejects it, or the order fails reconciliation in a way that keeps the Points, the reservation is released:

| Account | Amount |
|---|---:|
| `refund_escrow(order)` | −500 |
| `user_available(buyer)` | +500 |
| **Sum** | **0** |

Both terminal postings are idempotent under `stars_refund:{star_order_id}:{refund_operation_id}`. Section 11.2 defines the full saga and its `refund_pending`/`reconciling` states.

### 6.6 Release a reservation — 100 Points

| Account | Amount |
|---|---:|
| `attempt_escrow(attempt)` | −100 |
| `campaign_escrow(campaign)` | +100 |
| **Sum** | **0** |

If the campaign is already cancelled/closed, the release destination is the owner's `user_available` account instead. The release policy is snapshotted on the attempt.

### 6.7 Campaign cancellation — 900 unreserved Points

| Account | Amount |
|---|---:|
| `campaign_escrow(campaign)` | −900 |
| `user_available(owner)` | +900 |
| **Sum** | **0** |

Idempotency key: `campaign_refund:{campaign_id}:{refund_operation_id}`. Pending attempt escrows remain untouched until resolved.

### 6.8 Cheque creation — 500 Points

| Account | Amount |
|---|---:|
| `user_available(creator)` | −500 |
| `cheque_escrow(cheque)` | +500 |
| **Sum** | **0** |

### 6.9 Cheque claim — 100 Points

| Account | Amount |
|---|---:|
| `cheque_escrow(cheque)` | −100 |
| `user_available(claimant)` | +100 |
| **Sum** | **0** |

### 6.10 Cheque cancellation — 400 unclaimed Points

| Account | Amount |
|---|---:|
| `cheque_escrow(cheque)` | −400 |
| `user_available(creator)` | +400 |
| **Sum** | **0** |

### 6.11 Stars top-up — 50 Stars, 10 Points/Star

| Account | Amount |
|---|---:|
| `payment_clearing` | −500 |
| `user_available(buyer)` | +500 |
| **Sum** | **0** |

`payment_clearing` becomes more negative by 500; that magnitude represents Points backed by received Stars value.

### 6.12 Stars refund — 500 Points

Only if the buyer has at least 500 available Points:

| Account | Amount |
|---|---:|
| `user_available(buyer)` | −500 |
| `payment_clearing` | +500 |
| **Sum** | **0** |

If the buyer has spent the Points, the order goes to `support_review`; no ledger entry is posted until a policy-compliant resolution exists. No negative user balance is allowed.

### 6.13 Admin adjustment — +100 Points

Requires actor, reason, audit row, and idempotency key.

| Account | Amount |
|---|---:|
| `platform_adjustment` | −100 |
| `user_available(user)` | +100 |
| **Sum** | **0** |

A negative adjustment is the reverse. Direct SQL balance edits are forbidden. Every adjustment creates an `admin_operations` row; `platform_adjustment` is reconciled to the sum of those audited rows and is never used for routine rewards.

### 6.14 Referral carry — three 9-Point rewards at 10%

| Reward `R` | Carry before | `raw = R*1000 + carry` | Credited | Carry after |
|---:|---:|---:|---:|---:|
| 9 | 0 | 9,000 | 0 | 9,000 |
| 9 | 9,000 | 18,000 | 1 | 8,000 |
| 9 | 8,000 | 17,000 | 1 | 7,000 |
| 9 | 7,000 | 16,000 | 1 | 6,000 |

After 10 such rewards, total credited is exactly 9 Points; no fraction is lost.

---

## 7. Campaign accounting

### 7.1 Funding

- The full budget is moved from owner available to campaign escrow at final confirmation.
- No Points are reserved before confirmation.
- If any validation or insert fails, the transaction rolls back; no partial campaign remains.

### 7.2 Reservation (every task type)

The canonical attempt lifecycle is identical for all seven task types:

```text
Start Task → Create Attempt → Reserve Budget → Perform Action → Verify → Settle OR Release
```

- Viewing a task card, opening the task list, or pressing "details" never reserves Points.
- An explicit **Start** or **Continue** action creates the attempt and reserves budget in **one PostgreSQL transaction**.
- The reservation locks the campaign row (`SELECT ... FOR UPDATE` on `campaigns`) and/or uses a conditional update on escrow, so concurrent attempts cannot consume the same remaining capacity.
- The attempt snapshots `reserved_amount` and the applicable fee policy (`fee_rate_bps`, `performer_share_bps`, `fee_policy_snapshot`) at creation. Later campaign edits never change an existing attempt's economics.
- A manual screenshot submission keeps its reservation until approval, rejection, or expiry.
- A retention-based task keeps its reservation until the retention condition is resolved.
- Every task verifier implements the same reserve/settle/release contract through the wallet service; only the verification logic differs. Verifiers never post ledger entries themselves.

### 7.3 Settlement

- Only a verifier-approved result can call settlement.
- Settlement posts `attempt_escrow −G`, performer `+R`, `platform_fee_revenue +F`.
- It creates one `task_completions` row (unique `attempt_id`), increments `tasks.completed_count`, updates `users.completed_tasks_count`, and writes outbox rows in the same DB transaction.
- A referral reward is posted in the same DB transaction as a separate balanced ledger transaction, or accrued as `referral_payable` when the marketing budget is short.
- Duplicate settlement returns the existing completion; it never credits twice.

### 7.4 Release

- Failed, expired, cancelled, or rejected attempts release the full reserve exactly once.
- Destination is campaign escrow while the campaign is `active`/`draining`; otherwise the owner's available balance.
- Release is idempotent per attempt under `task_attempt_release:{attempt_id}`.

### 7.5 Draining, cancellation and completion

`draining` is the explicit state in which no **new** attempts are accepted but outstanding attempts may still resolve:

- A campaign enters `draining` when settled + outstanding reservations reach target capacity, when the remaining escrow cannot fund another reservation, when `expires_at` passes, or when the owner cancels.
- Existing valid attempts continue under their own `expires_at`/grace/retention policy.
- A successful attempt settles once; a failed/expired attempt releases once.
- If an outstanding attempt expires while capacity and budget remain, and the campaign was **not** paused/cancelled by a human, the campaign may return to `active`. Human pause/cancel never auto-reactivates.
- `completed` is assigned only when the target is reached or the campaign is conclusively exhausted **and** no attempt reservation remains.
- `cancelled` refunds only unreserved campaign escrow. Pending submissions and retention obligations are not silently invalidated: they are resolved (settled or released) and then the remainder is refunded.
- Cancellation does not release a pending manual submission; it is reviewed or expired under the documented policy, then its reserve is released to the owner.

### 7.6 Invariant

```text
funded_total = campaign_escrow_balance
             + sum(pending attempt escrow balances)
             + sum(settled gross costs)
             + sum(refunds to owner)
```

A nightly reconciliation job checks this per campaign. A campaign may be `completed` only when `pending attempt escrow balances = 0`.

---

## 8. Cheque accounting

### 8.1 Creation

- Validate `amount_total >= min_cheque`.
- Validate exact divisibility.
- Reserve full amount in cheque escrow.
- Generate code with `secrets`; store keyed hash + encrypted copy.

### 8.2 Claim

- Lock the cheque row.
- Validate status, expiry, creator, unique claimant, activation count.
- Transfer `amount_per_activation` from cheque escrow to claimant.
- Insert claim with unique `(cheque_id, user_id)`.
- Increment count; transition status.
- Commit once.

### 8.3 Cancellation/expiry

- Refund only `cheque_escrow.balance`.
- Never refund claimed amounts.
- Idempotent; repeated cancel/expiry does nothing.

### 8.4 Invariant

```text
amount_total = cheque_escrow_balance
             + sum(claims)
             + sum(refunds)
```

### 8.5 Phase 8 implementation notes

- Validation: minimum 10 Points, maximum 1,000,000 total, 1–1,000 activations, exact divisibility, and 1–90 days (default 30). A non-divisible amount is rejected before any wallet lock.
- Creation: the full amount moves from `user/{creator}/available` to `cheque/{cheque_id}/escrow` in one `cheque_create:{cheque_id}` transaction. The cheque identity value is allocated first so the escrow owner id can reference it.
- Claim: one `cheque_claim:{cheque_id}:{user_id}` transaction moves exactly `amount_per_activation` to the claimant and inserts one `cheque_claims` row under a unique `(cheque_id, user_id)`.
- Status transitions: `active → partially_claimed → fully_claimed`; cancel/expiry move `active` or `partially_claimed` to a terminal status. Fully claimed cheques have no refundable remainder.
- Cancel/expiry: refund only the current cheque-escrow balance, and assert it equals `(activation_limit − activation_count) × amount_per_activation` before posting. A zero remainder creates no refund row.
- Duplicate confirmation, duplicate claim, repeated cancel, and repeated expiry are idempotent. Expiry uses the database clock and is also swept by the worker in short per-cheque transactions.

---

## 9. Referral accounting

### 9.1 Eligibility

A referral reward is created only when:

- the referred user was validly bound at first registration;
- the completion is settled (not pending retention);
- the completion is not reversed;
- the referrer is not the referred user;
- no reward already exists for this completion.

No reward for:

- Stars top-ups;
- cheque claims;
- refunds;
- admin adjustments;
- failed/expired/rejected attempts.

### 9.2 Rate selection

- Use the referred user's `is_premium` snapshot at settlement time to choose standard vs Premium rate.
- Both default to 10%.
- Store `rate_bps` on the reward row.
- Carry is tracked per `(referrer, rate_bps)`.

### 9.3 Funding policy and postings

A referral row is created for every eligible completion, even when the rounded reward is zero. Its `status` is one of `calculated`, `accrued`, `paid`, or `reversed`.

1. **Funded path.** If `marketing_budget.balance >= reward`:
   - post `marketing_budget −reward`, `user_available(referrer) +reward`;
   - set `status='paid'`, `paid_at`, `ledger_transaction_id`.
2. **Unfunded path.** If the budget is short:
   - post `referral_expense −reward`, `referral_payable +reward`;
   - set `status='accrued'`;
   - the referrer's available balance is unchanged and the obligation is **non-spendable**.
3. **Later settlement of an accrued reward.** When the platform allocates marketing funds, settle with one balanced transaction:
   - `marketing_budget −reward`, `referral_expense +reward`, `referral_payable −reward`, `user_available(referrer) +reward`;
   - set `status='paid'`; `ledger_transaction_id` points at the settlement transaction.
4. **Zero reward.** Store the calculation row and carry update, create **no** ledger transaction, and set `status='calculated'` with `ledger_transaction_id = NULL`.

Funding the marketing budget itself is a separate audited transaction, for example `platform_fee_revenue −X` / `marketing_budget +X`, or capital injection through `platform_adjustment` when the owner explicitly funds marketing. A referral is never paid from a user balance, an escrow, or `platform_fee_revenue` directly.

### 9.4 Reversal

If a completion is reversed, reverse the referral obligation without deleting history:

- If the reward is `paid`: post `user_available(referrer) −reward` and `marketing_budget +reward` (compensating transaction), and set `status='reversed'`. If the referrer has already spent the reward, do not force a negative balance; move the case to `support_review`.
- If the reward is `accrued`: post `referral_payable −reward` and `referral_expense +reward`, clearing the obligation.
- If the reward is `calculated` (zero): only the row status changes.
- Carry is **not** rewritten retroactively. A reversal may make future carry slightly conservative; that is preferred over impossible carry states. The policy is recorded per reversal.

---

## 10. Fee waiver accounting

### 10.1 Entitlement

- A paid top-up with `stars_amount >= waiver_min_stars` grants a waiver row.
- Default window: 24 hours from `paid_at`.
- Multiple qualifying orders create multiple rows; the effective window is the union.
- The waiver applies to settlements whose `settled_at` falls inside an active window. Eligibility is resolved at settlement, never at attempt creation (ADR-064).
- When several rows overlap, the stored `fee_waiver_id` is the row with the earliest `ends_at`, then the lowest `id`; the fee result is zero either way.

### 10.2 Settlement snapshot

Store on `task_completions`:

- `fee_rate_bps` actually used;
- `fee_waiver_id` if applied;
- `platform_fee`;
- `performer_reward`.

### 10.3 Refund interaction

- Refunding a qualifying order revokes only its unused future waiver time.
- Already-settled transactions are not rewritten.
- If the waiver was fully consumed, no retroactive fee is charged.
- Revocation is audited.

### 10.4 Funding referrals during waivers

A waiver can make `platform_fee = 0` while a referral reward is still owed. The reward is then paid from `marketing_budget` or accrued in `referral_payable`. The system must:

- expose `marketing_budget`, `referral_payable`, and `referral_expense` in admin metrics;
- alert when accrued payables exceed a configured threshold or age;
- provide an audited admin operation that allocates funds into `marketing_budget` (from `platform_fee_revenue` or an explicit capital adjustment) and then settles `accrued` rewards through 9.3 step 3.

Do not solve a shortfall by silently skipping referral rewards, by making a user balance negative, or by hiding an unexplained negative balance in a generic treasury account.

---

## 11. Stars accounting

### 11.1 Order lifecycle

1. Create immutable order (Stars, Points, user, payload, expiry).
2. Send `XTR` invoice with exactly one price item.
3. Validate `pre_checkout_query`; answer within 10 seconds.
4. Credit only on `successful_payment`.
5. Store `telegram_payment_charge_id`; unique.
6. Post top-up ledger transaction + waiver row + outbox in one DB transaction.
7. Duplicate update returns the existing result.

### 11.2 Refund saga (A2)

Telegram's `refundStarPayment` is an external side effect that cannot be rolled back. The refund is therefore an idempotent saga with an explicit reserved-Points step. No database transaction may remain open across the Telegram call.

1. **Lock and validate.** Lock the `star_orders` row (`SELECT ... FOR UPDATE`), verify `status='paid'`, a stored `telegram_payment_charge_id`, no prior terminal refund, and that the order is still eligible.
2. **Compute the refundable amount.** `refundable_points = min(order.points_amount, currently unspent attributable Points)`. Points already spent cannot be refunded automatically.
3. **Reserve.** If `user_available.balance >= refundable_points` and the amount equals the full order amount, post `user_available −X` / `refund_escrow(order) +X` in a short transaction and set `status='refund_pending'`, `refund_operation_id`, `refund_reserved_points`. Commit.
4. **Call Telegram outside the transaction.** Invoke `refundStarPayment(user_id, telegram_payment_charge_id)` with a bounded timeout.
5. **Confirmed success.** In a new transaction: lock the order, post `refund_escrow −X` / `payment_clearing +X`, set `status='refunded'`, `refunded_at`, `refund_transaction_id`, revoke unused waiver time, write audit/outbox.
6. **Definitive rejection.** In a new transaction: post `refund_escrow −X` / `user_available +X` (release), set `status='paid'` (or `support_review` for a policy rejection), store `refund_reason_code`, audit.
7. **Unknown outcome** (timeout, connection reset, 5xx, ambiguous response): do **not** retry blindly. Keep `status='reconciling'`, retain the reservation, and let the worker reconcile using `getStarTransactions` and the stored charge ID before deciding success or release.
8. **Insufficient available Points, partial spending, or a partial refund request:** do not create a negative balance and do not call Telegram automatically. Set `status='support_review'` and require an explicit administrator decision recorded as an audited financial adjustment.

Additional rules:

- **Partial spending.** If the user spent part of the purchased Points and the full amount cannot be reserved, the case goes to `support_review`; an admin may approve a partial refund only after reserving exactly the approved amount.
- **Partial refunds.** v1 refunds the full order amount only. Partial refunds require an admin decision and are posted as a separate audited adjustment; `refund_operation_id` distinguishes them from the original refund.
- **Repeated requests.** The `(order_id, refund_operation_id)` idempotency key is unique. A retry of the same operation returns its stored state; a different operation is rejected while the order is `refund_pending` or `reconciling`.
- **Concurrent attempts.** The row lock plus the unique idempotency key allow exactly one external refund call per operation. A second request waits, then observes the terminal or pending state.
- **Never** refund more Points than the order created, and never mark an order `refunded` without a confirmed Telegram result or an explicit admin decision.

### 11.3 Reconciliation

- Sum of paid orders' `points_amount` should equal the negative magnitude of `payment_clearing` attributable to top-ups, adjusted for refunds and platform capital entries.
- If platform capital is also posted through `payment_clearing`, maintain a metadata tag or separate clearing sub-account to keep reconciliation explainable. Phase 2 must choose and document the exact clearing sub-account structure.
- Every order in `refund_pending` or `reconciling` older than the configured threshold raises an operational alert; it is never auto-refunded or silently dropped.

### 11.4 Phase 10 implementation notes

- Conversion is `points_amount = stars_amount * economy.points_per_star`; the default is 10 and the value is bounded to a positive integer. The order snapshots the result, so a later setting change never rewrites an existing order.
- `stars_50`, `stars_100`, `stars_250`, `stars_500`, and `stars_1000` are seeded as the initial package set, with Points equal to `stars_amount * 10`. Operators may add or deactivate packages; referenced packages are not deleted.
- Order expiry is 30 minutes (`STAR_ORDER_TTL_MINUTES`). Settlement still accepts a late `successful_payment` for an order in `created`, `invoice_sent`, or `pre_checkout_passed`, but records a durable `late_or_out_of_order_payment_credited` anomaly. Orders already `failed`, `support_review`, refunding, or refunded are never auto-credited.
- The settlement transaction writes the `successful_payment` event, the balanced top-up ledger transaction, the `paid` transition, the optional waiver row, and the `stars.paid` outbox row atomically. A retry after a crash therefore re-runs the whole unit or none of it.
- Duplicate `successful_payment` updates and duplicate charge ids return success without a second posting. A charge collision, second charge on a paid order, owner mismatch, `XTR`/amount mismatch, missing charge id, or closed-order payment records an `anomaly` event and moves the order to `support_review`. No anomaly path credits Points.
- The top-up posting is `payment_clearing −Points` / `user_available +Points`, exactly once per `telegram_payment_charge_id`. The ledger idempotency key is derived from the charge id.
- Refund reservation is `user_available −X` / `refund_escrow(order) +X`. Confirmed refund is `refund_escrow(order) −X` / `payment_clearing +X`. A rejected refund releases the escrow back to `user_available`, restoring `paid`. Reconciliation only accepts a Telegram `getStarTransactions` entry with a negative amount whose id equals the original charge id; the worker never guesses.
- A refund requires the user to still hold the full purchased amount as available Points. If any part was spent or is otherwise unavailable, the order goes to `support_review` with no external call and no negative balance. Unrelated escrow is never swept.
- Only one non-terminal full-refund operation is allowed per order. The operation id is a UUID and participates in the reserve/release idempotency keys. The external call is attempted only after the reservation and `sent` marker are committed.
- A waived purchase grants one `fee_waivers` row from `paid_at` to `paid_at + economy.waiver_hours`, with the unique `source_order_id`. The existing settlement waiver resolution applies it. A confirmed refund revokes only the future unused portion; prior settlements are not rewritten.
- Reconciliation views top-ups as the negative magnitude of `payment_clearing` attributable to `stars_topup` and refunds as the offsetting `stars_refund` postings. The sum of paid orders' Points minus confirmed refunds should explain the balance for the Stars sub-ledger.

### 11.5 Phase 10 hardening pass

- **Snapshot is the contract.** Settlement validates `XTR`, the exact Telegram Stars amount, the charge id, the owner, and the order state, then credits the stored `star_orders.points_amount`. It never recomputes Points from the current setting. The conversion policy is read only for the live waiver threshold/hours, so a setting change cannot rewrite an issued or paid invoice. New orders use `stars_amount * economy.points_per_star`; a package whose stored Points is neither the seeded baseline nor the current policy result is rejected as misconfigured.
- **Two refund states, two proofs.** `reserved` is committed before any external call and proves nothing was sent. `sent` is committed before `refundStarPayment` and means a call may have happened. A worker recovers only `reserved` operations older than 60 seconds: it locks the order, re-reads the open operation, verifies reservation Points, full-order amount, charge snapshot, own-account escrow balance/type/owner, and owner existence, then atomically claims `reserved → sent` and commits before calling Telegram. Concurrent workers cannot both claim. A broken reservation goes to `support_review` with no call and no unrelated escrow; `sent`/`unknown` are only resolved from evidence, never re-called blindly.
- **Collision vs duplicate.** A `successful_payment` event insert that loses the unique charge conflict is re-read. Same order means a harmless duplicate (zero credit). A different order records `successful_payment_charge_collision` with the conflicting order id and moves the losing order to `support_review`; the winner keeps its single credit. The pre-insert collision check uses the same code.
- **Request idempotency is durable.** Each rendered buy callback has a per-render request token. Order creation locks the buyer row briefly and derives a deterministic opaque payload from `(user, package, request)`, so the unique payload constraint makes repeated/concurrent delivery of one rendered action return one order. The invoice dispatch is claimed as `created → invoice_sent` in a committed transaction before the network call, so a duplicate cannot send a second invoice. A new render, a new package, or a purchase after completion/expiry still creates a new order. No Redis or in-memory-only lock is relied on.
- **Forwarded invoices.** Every invoice carries a non-empty URL-safe opaque `start_parameter` (defaulting to the order payload). Telegram no longer leaves a reusable active Pay button on forwarded copies. Ownership and payload validation at pre-checkout/settlement are unchanged; the start parameter carries no secret.

### 11.6 Invoice dispatch reliability

- **Definitive rejection.** A `DEFINITIVE` `sendInvoice` failure marks the order `failed`, records `invoice_send_failed`, and shows the localized creation failure. No invoice exists.
- **Temporary or unknown result.** A timeout, network/server error, or unexpected adapter error does not prove rejection. The already-claimed `invoice_sent` state and null message id are preserved, `invoice_delivery_unknown` is recorded, and the user is told delivery could not be confirmed and the invoice may still have arrived. No automatic retry or second invoice is attempted. Pre-checkout and `successful_payment` remain valid for that order, and expiry remains the only automatic closure path.
- **Monotonic message id.** The send response may arrive after the order has advanced. Persisting it may fill a null id in `invoice_sent`, `pre_checkout_passed`, or `paid`, but never changes that status. A same-id retry is an idempotent no-op; a different stored id records `invoice_message_id_conflict` without overwriting; a closed-order response records `invoice_message_after_order_closed` without reopening the order.
- **Financial effect.** Nothing in this correction posts Points, releases escrow, or changes charge-id uniqueness. A later legitimate payment still settles exactly once, and a duplicate update remains a zero-credit duplicate.

---

## 12. Refunds, compensating entries, and ledger validation

### 12.1 Refunds

Rules:

- Never edit or delete an old ledger entry.
- Create a new transaction with `reverses_transaction_id` where a full reversal is intended.
- Partial adjustments use the original operation's reference and a clear `description_code`.
- Refund/return is idempotent; retries return the existing result.
- Refunds never create negative available/escrow balances.
- Every refund has an actor/reason and audit row.

### 12.2 Transaction validity (A6)

A ledger transaction is valid only when, at commit:

1. it has at least **two** entries;
2. at least two entries are non-zero;
3. the sum of all entries is exactly `0`;
4. every entry uses the transaction's single currency (`PTS` in v1);
5. no entry amount is zero;
6. no account appears twice in the same transaction (enforced by `UNIQUE (transaction_id, account_id)`);
7. all accounts are `active` or, for a compensating close, explicitly allowed.

Rejected shapes: zero entries; one entry; one non-zero entry plus zeros; all-zero entries; unbalanced sums; mixed currencies.

Lifecycle: `draft` → `posted`.

- A `ledger_transactions` row is created as `draft`.
- Entries may only be inserted while the transaction is `draft`.
- The posting service sets `status='posted'` and `posted_at` at the end of the same database transaction.
- A **deferred constraint trigger** on `ledger_transactions` validates the transaction at commit. This is required in addition to an entry-level trigger: a transaction created with no entries would never fire an entry trigger.
- A second deferred trigger validates each touched transaction after entry inserts/updates.
- `posted` transactions and their entries reject `UPDATE` and `DELETE`.
- A draft that never posts is cleaned up by a retention job after a documented interval; it never affects balances.

Corrections are new compensating transactions, never edits.

### 12.3 Required negative tests

The Phase 2 test suite must prove rejection of:

| Case | Expected |
|---|---|
| Transaction with no entries | Commit fails |
| Transaction with one entry | Commit fails |
| Transaction with two entries, all zero | Commit fails |
| Transaction with two entries, one non-zero | Commit fails |
| Two entries summing to non-zero | Commit fails |
| Entries in different currencies | Commit fails |
| `UPDATE` or `DELETE` on a posted entry/transaction | Statement fails |
| Valid balanced transaction with ≥ 2 non-zero entries | Commits |

These tests belong to the database layer, not only the service layer, because the service can be bypassed by a future bug or migration.

---

## 13. Idempotency and concurrency

### 13.1 Idempotency keys

Key format: `<domain_operation>:<stable_id>[:<operation_id>]`. IDs are server-generated UUIDv4/ULID values or immutable primary keys. Timestamps, callback labels, message IDs, and Telegram `update_id` are never part of a financial key.

| Operation | Key | Operation-id source |
|---|---|---|
| Campaign funding / budget increase | `campaign_fund:{campaign_id}:{funding_operation_id}` | `campaign_funding_operations.id`, one row per confirmed funding |
| Attempt reserve | `task_attempt_reserve:{attempt_id}` | attempt PK |
| Attempt settle | `task_attempt_settlement:{attempt_id}` | attempt PK |
| Attempt release | `task_attempt_release:{attempt_id}` | attempt PK |
| Campaign refund | `campaign_refund:{campaign_id}:{refund_operation_id}` | `campaign_refund_operations.id`, one row per refund |
| Cheque create | `cheque_create:{cheque_id}` | cheque PK |
| Cheque claim | `cheque_claim:{cheque_id}:{user_id}` | deterministic |
| Cheque refund | `cheque_refund:{cheque_id}:{refund_operation_id}` | one terminal refund row |
| Stars top-up | `stars_payment:{telegram_payment_charge_id}` | Telegram charge ID |
| Stars refund | `stars_refund:{star_order_id}:{refund_operation_id}` | `star_refund_operations.id` |
| Referral accrual | `referral_accrual:{settlement_id}` | completion/settlement PK |
| Referral payout | `referral_reward:{settlement_id}` | completion/settlement PK |
| Referral settlement of accrued | `referral_settlement:{referral_reward_id}:{payout_operation_id}` | payout operation row |
| Admin adjustment | `admin_adjustment:{admin_operation_id}` | `admin_operations.id` |

Rules:

- Funding the same campaign twice creates two operation rows and two distinct keys.
- Retrying one operation reuses its original key and returns the stored result.
- A new operation must never reuse a previous key; the database `UNIQUE (idempotency_key)` is the final guard.
- Every financial service writes the idempotency key in the same transaction as the ledger transaction.
- `funding_operation_id` is generated before the confirmation screen is shown, persisted in `campaign_funding_operations` with `status=pending`, and confirmed with the same ID. A "back" or double tap creates no new row.
- `refund_operation_id` is generated when a refund case is opened and reused for every retry of that case.
- Telegram `update_id` is used only for delivery-level deduplication in `processed_updates`, never as a financial idempotency key. See 13.4.

### 13.2 Locking

- Lock wallet accounts in ascending ID order.
- Lock campaign/cheque/order/attempt aggregate row before dependent rows.
- Use `SELECT ... FOR UPDATE` for budget/claim/settlement decisions.
- Re-check status/ownership/amount inside the transaction.
- Never trust an amount from callback data or a client.

### 13.3 Duplicate handling

- Duplicate Telegram update: domain idempotency returns the existing result.
- Duplicate callback: same.
- Worker retry: same.
- Duplicate cheque deep link: unique claim returns "already claimed".
- Duplicate successful payment: charge ID unique + order status check.

### 13.4 Delivery dedupe vs. financial idempotency (A8)

| Concern | Mechanism | Retention | Survives `update_id` reset |
|---|---|---|---|
| Telegram delivered the same update twice | `processed_updates(source, update_id)` primary key | 30 days, then purged | Not required; only recent duplicates matter |
| The same financial operation is attempted twice | Domain idempotency key + unique ledger transaction | Permanent | Yes |
| The same Stars payment is delivered twice | `telegram_payment_charge_id` unique | Permanent | Yes |
| The same cheque claim is retried | `cheque_claim:{cheque_id}:{user_id}` + unique `(cheque_id, user_id)` | Permanent | Yes |

Telegram documents that `update_id` may reset after a long period without updates. Therefore:

- `processed_updates` is operational only and is purged after 30 days.
- Losing or resetting the update sequence can cause, at worst, a duplicate **delivery**, which the domain key absorbs.
- No ledger row, order, claim, or settlement depends on `update_id`.
- `payment_events.update_id` is stored for diagnostics but is not the payment's identity; `charge_id` and `payload` are.

---

## 14. Reconciliation

### 14.1 Ledger balance

```sql
SELECT a.id, a.balance, COALESCE(SUM(e.amount), 0) AS ledger_sum
FROM wallet_accounts a
LEFT JOIN ledger_entries e ON e.account_id = a.id
GROUP BY a.id, a.balance
HAVING a.balance <> COALESCE(SUM(e.amount), 0);
```

Must return zero rows.

### 14.2 Transaction balance and shape

```sql
SELECT t.id, COUNT(e.id) AS entry_count,
       COUNT(*) FILTER (WHERE e.amount <> 0) AS nonzero_count,
       COALESCE(SUM(e.amount), 0) AS total
FROM ledger_transactions t
LEFT JOIN ledger_entries e ON e.transaction_id = t.id
WHERE t.status = 'posted'
GROUP BY t.id
HAVING COALESCE(SUM(e.amount), 0) <> 0
    OR COUNT(e.id) < 2
    OR COUNT(*) FILTER (WHERE e.amount <> 0) < 2;
```

Must return zero rows. A `posted` transaction with no entries is detectable here even though no entry trigger fired.

### 14.3 Campaign invariant

For every campaign:

```text
funded = campaign_escrow + pending_attempt_escrow + settled_gross + refunded
```

### 14.4 Cheque invariant

For every cheque:

```text
amount_total = cheque_escrow + claims + refunds
```

### 14.5 Stars

- Every `paid` order has exactly one top-up transaction and a matching `telegram_payment_charge_id`.
- Every `refunded` order has exactly one refund transaction.
- No order is `paid` without a `successful_payment` event.
- `payment_clearing` negative magnitude is explainable by paid/refunded orders plus documented platform capital entries.

### 14.6 Referral

- At most one `referral_rewards` row per completion.
- Carry numerator is always `0..9999`.
- Sum of credited rewards + carry equals the exact fractional entitlement within one Point (by construction).
- `referral_payable.balance` equals `SUM(reward_amount)` over rows with `status='accrued'`.
- `referral_expense.balance` equals the negative of the same sum while no funded settlement is pending.
- Every `paid` row has a unique non-null ledger transaction; every `calculated`/`accrued` row has a null payout transaction.
- No accrued reward appears in any `user_available` balance.

### 14.7 Account sign checks

```sql
SELECT id, account_type, balance
FROM wallet_accounts
WHERE (account_type IN ('user_available','campaign_escrow','attempt_escrow',
                        'cheque_escrow','refund_escrow','platform_fee_revenue',
                        'marketing_budget','referral_payable')
       AND balance < 0)
   OR (account_type = 'referral_expense' AND balance > 0);
```

Must return zero rows. `payment_clearing` and `platform_adjustment` are excluded and reconciled separately.

### 14.8 Alerting

Reconciliation drift > 0 is a page-worthy incident. Do not auto-correct balances; investigate and post a documented compensating transaction.

---

## 15. Economy acceptance checklist

- [x] Integer-only formulas for fee, reward, referral, campaign capacity, cheque split, Stars.
- [x] One-Point edge case documented.
- [x] Double-entry examples for every financial flow.
- [x] Referral carry preserves fractions.
- [x] Referral rewards funded from `marketing_budget`; unfunded obligations accrued in `referral_payable`; no negative user balance and no generic negative treasury.
- [x] Fee waiver interaction with referral funding documented.
- [x] Stars refund documented as a locked, reserved, idempotent saga with reconciliation.
- [x] Campaign `draining` and reservation rules defined for every task type.
- [x] Refund policy avoids negative user balances.
- [x] Campaign and cheque invariants defined.
- [x] Idempotency key conventions and delivery-vs-financial dedupe distinction defined.
- [x] Ledger transaction shape rules and negative tests defined.
- [x] Locking rules defined.
- [x] Reconciliation queries defined, including referral and account-sign checks.
- [x] Withdrawals explicitly disabled.
- [x] Ledger implementation and tests (Phase 2, `596c41844c6d`; referral and wallet services covered by real-PostgreSQL tests).

---

## 16. Phase 7 advertiser campaign economics

### 16.1 Wizard economics

- The advertiser enters **gross cost per completion** (1–1,000 Points) and a **total budget** (maximum 1,000,000 Points) that is an exact multiple of the gross cost.
- Capacity is `budget_total / gross_cost_per_completion`; the existing database check enforces the same equality.
- Platform fee is 10% (`fee_rate_bps = 1000`), performer share is 90% (`performer_share_bps = 9000`), and the 10% referral rate is funded by the existing marketing-budget/accrual path.
- All amounts are integer Points. The preview shows gross, performer reward, platform fee, expected completions, additional costs (zero in Phase 7), total reserve, and limitations.

### 16.2 Funding (one transaction at final confirmation)

| Account | Entry |
|---|---:|
| `user/{owner}/available` | `-budget_total` |
| `campaign/{id}/escrow` | `+budget_total` |

The `campaign_funding_operations` row stores `seq = 1`, `amount = budget_total`, `status = confirmed`, and the ledger transaction id. The `campaigns.funding_seq` becomes `1`. A repeated confirmation with the same `creation_key` returns the same campaign and posts nothing.

### 16.3 Attempt reservation and settlement (unchanged)

| Step | Debit | Credit |
|---|---|---|
| Start | `campaign/{id}/escrow -gross` | `attempt/{id}/escrow +gross` |
| Settle | `attempt/{id}/escrow -gross` | performer `+reward`, platform `+fee`, referral funding/accrual |
| Release | `attempt/{id}/escrow -gross` | `campaign/{id}/escrow +gross` |

Card viewing reserves nothing. Settlement and release are exactly once and idempotent. Corrections use compensating ledger transactions; balances are never edited directly.

### 16.4 Cancellation refund

| Account | Entry |
|---|---:|
| `campaign/{id}/escrow` | `-refund_amount` |
| `user/{owner}/available` | `+refund_amount` |

Only the **current unreserved** campaign-escrow balance is refunded. Active attempt reservations remain in attempt escrow. When the last reservation settles or releases, the released amount returns to campaign escrow and the shared finalizer refunds it once and closes the campaign. Each refund writes one `campaign_refund_operations` row and uses the idempotency key `campaign_refund:{campaign_id}:{operation_id}`.

### 16.5 Phase 7 invariants

- A campaign cannot be funded twice; a duplicate confirmation returns the original campaign.
- A campaign cannot spend more than its funded budget or exceed `max_completions`.
- A draft or cancelled campaign never creates a new attempt.
- A cancelled campaign never reserves money after cancellation.
- The owner's available balance never becomes negative; insufficient funds abort the whole funding transaction.
- `owner_available + campaign_escrow + active_attempt_reservations + spent + refunded` reconciles to the original owner funding for a campaign's lifecycle.
- Refund operations are append-only and unique by `(campaign_id, seq)`; the ledger idempotency key prevents a second posting.
