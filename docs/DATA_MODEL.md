# PR Point — Data Model (Phase 0)

**Status:** Approved design — implemented through Phase 6 for the Earn flows  
**Date:** 19 November 2026 (Phase 6 record added 30 November 2026)  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (9 December 2026):** All 38 catalogued tables, native enums, constraints, indexes, ledger triggers, and seed rows exist in Alembic revision `596c41844c6d`, with the Phase 10 package/event migration `b3f6a1c9d2e4`. Wallet, double-entry ledger, idempotent posting, referral accrual/settlement, reconciliation, all seven Earn task types, `task_attempts`, `task_submissions`, `task_completions`, the cheque funding/claim/cancel/expiry workflow, and the Stars order/payment/refund/waiver workflow are implemented and tested against PostgreSQL 18.7. Retention and full moderation escalation *workflows* are not implemented. `campaign_status_events` is not implemented (ADR-063). Per-role database write privileges for the ledger are planned, not present.

> This is the logical and physical baseline for implementation. Field names may be adjusted only if the invariants, indexes, constraints, and deletion policies in this document are preserved and the change is recorded in `docs/DECISIONS.md`.

---

## 1. Conventions

| Concern | Decision |
|---|---|
| Primary keys | `BIGINT GENERATED ALWAYS AS IDENTITY` |
| Telegram IDs | `BIGINT` (never `INTEGER`) |
| Points | `BIGINT`, integer only; no `NUMERIC`/`FLOAT` for money |
| Timestamps | `TIMESTAMPTZ`, stored in UTC |
| Locale | `VARCHAR(8)`, BCP-47 subset (`ru`, `en`) |
| Country | `CHAR(2)`, ISO 3166-1 alpha-2 uppercase |
| Stable codes | Lowercase snake_case `TEXT`/`VARCHAR`, language-neutral |
| Mutable JSON | `JSONB` only for snapshots, verifier metadata, and non-queryable detail |
| Queryable business fields | First-class columns, not JSON |
| Enum storage | PostgreSQL enum types per entity (not one shared status enum) |
| Names | English identifiers; user-facing text lives in locale catalogs |
| Public bearer codes | Opaque random values; stored as hash + encrypted copy, never sequential IDs |

### 1.1 Why a cached account balance plus immutable entries

`wallet_accounts.balance` is a materialized balance used for locking and fast checks. `ledger_entries` is the immutable source of truth. Every balance change is written with the corresponding entry in the same transaction. A reconciliation job proves:

```sql
SELECT a.id, a.balance, COALESCE(SUM(e.amount), 0) AS ledger_sum
FROM wallet_accounts a
LEFT JOIN ledger_entries e ON e.account_id = a.id
GROUP BY a.id, a.balance
HAVING a.balance <> COALESCE(SUM(e.amount), 0);
```

The result must always be empty.

---

## 2. Enum types

Enums are separate per entity. Do not reuse a generic status enum.

```text
user_role: user | moderator | admin
user_status: active | restricted | suspended | anonymized
locale_source: manual | telegram | fallback
wallet_owner_type: user | campaign | attempt | cheque | star_order | system
wallet_account_type: user_available | campaign_escrow | attempt_escrow |
                     cheque_escrow | refund_escrow | platform_fee_revenue |
                     marketing_budget | referral_payable | referral_expense |
                     platform_adjustment | payment_clearing
wallet_account_status: active | frozen | closed
ledger_transaction_status: draft | posted
ledger_operation_type: campaign_fund | attempt_reserve | attempt_settle |
                       attempt_release | campaign_refund | cheque_create |
                       cheque_claim | cheque_refund | stars_topup | stars_refund |
                       refund_reserve | refund_release | referral_reward |
                       referral_accrual | referral_settlement |
                       marketing_allocation | admin_adjustment | reversal
campaign_target_type: channel | group | post | bot | web_app
campaign_status: draft | validating | active | draining | paused | completed |
                 rejected | cancelled | expired
pause_reason: owner_paused | bot_lost_admin | target_unavailable | budget_exhausted |
              policy_review | report_review | admin_paused | cancellation_pending
task_type: subscribe_channel | subscribe_group | view_post | reaction |
           bot_action | web_app | premium_boost
task_source_kind: manual | auto
task_status: draft | active | paused | completed | cancelled | unavailable | rejected
verifier_mode: automatic | timed_confirmation | manual | web_app | integration
attempt_status: started | waiting | submitted | pending_retention | settled |
                failed | expired | cancelled
submission_status: pending_review | approved | rejected | needs_resubmission |
                   escalated | expired
completion_status: settled | reversed
cheque_status: active | partially_claimed | fully_claimed | expired | cancelled
star_order_status: created | invoice_sent | pre_checkout_passed | paid | failed |
                   refund_pending | reconciling | refunded | support_review
referral_reward_status: calculated | accrued | paid | reversed
waiver_status: active | expired | revoked
report_target_type: task | campaign | user | cheque | message
report_status: open | in_review | escalated | resolved | rejected
support_status: open | in_progress | waiting_user | resolved | closed
auto_post_status: discovered | task_created | skipped | failed | support_review
outbox_status: pending | sending | sent | failed | dead
processed_update_status: processing | processed | failed
managed_chat_access_state: unknown | ok | missing_rights | chat_not_found |
                           kicked | paused
completion_review_result: pass | fail | inconclusive
```

`completion_review_result` is used inside verifier results, not as a completion status.

---

## 3. Entity-relationship overview

```mermaid
erDiagram
    USERS ||--o{ WALLET_ACCOUNTS : owns
    USERS ||--o{ CAMPAIGNS : owns
    USERS ||--o{ CHEQUES : creates
    USERS ||--o{ STAR_ORDERS : purchases
    USERS ||--o{ TASK_ATTEMPTS : starts
    USERS ||--o{ TASK_SUBMISSIONS : submits
    USERS ||--o{ TASK_COMPLETIONS : earns
    USERS ||--o{ REFERRAL_REWARDS : referrer
    USERS ||--o{ REFERRAL_REWARDS : referred
    USERS ||--o{ MANAGED_CHATS : manages
    USERS ||--o{ REPORTS : files
    USERS ||--o{ SUPPORT_TICKETS : opens
    USERS ||--o{ USER_HIDDEN_TASKS : hides
    USERS }o--|| LEVELS : has

    CAMPAIGNS ||--o{ TASKS : contains
    CAMPAIGNS ||--o{ CAMPAIGN_COUNTRIES : targets
    CAMPAIGNS ||--o| AUTO_CAMPAIGNS : configures
    AUTO_CAMPAIGNS ||--o{ AUTO_CAMPAIGN_POSTS : discovers

    TASKS ||--o{ TASK_ATTEMPTS : receives
    TASKS ||--o{ TASK_COMPLETIONS : records
    TASKS ||--o{ USER_HIDDEN_TASKS : hidden
    AUTO_CAMPAIGN_POSTS }o--|| TASKS : creates

    TASK_ATTEMPTS ||--o{ TASK_SUBMISSIONS : evidence
    TASK_ATTEMPTS ||--o| TASK_COMPLETIONS : settles
    TASK_ATTEMPTS ||--|| WALLET_ACCOUNTS : escrow

    CHEQUES ||--o{ CHEQUE_CLAIMS : claimed
    CHEQUES ||--|| WALLET_ACCOUNTS : escrow

    STAR_ORDERS ||--o| FEE_WAIVERS : grants
    STAR_ORDERS ||--o{ PAYMENT_EVENTS : events
    STAR_ORDERS ||--o| WALLET_ACCOUNTS : refund_escrow

    LEDGER_TRANSACTIONS ||--o{ LEDGER_ENTRIES : contains
    WALLET_ACCOUNTS ||--o{ LEDGER_ENTRIES : posted

    REFERRAL_REWARDS }o--|| TASK_COMPLETIONS : rewards
    REFERRAL_REWARDS }o--|| LEDGER_TRANSACTIONS : posts

    MANDATORY_SUBSCRIPTION_CONFIGS ||--o{ MANDATORY_SUBSCRIPTION_ITEMS : contains
    MANAGED_CHATS ||--o{ MANDATORY_SUBSCRIPTION_ITEMS : required
    MANDATORY_SUBSCRIPTION_CONFIGS ||--o{ MANDATORY_SUBSCRIPTION_CHECK_RUNS : checked

    CAMPAIGNS ||--o{ REPORTS : target
    TASKS ||--o{ REPORTS : target
```

---

## 4. Table catalogue

| Group | Tables |
|---|---|
| Identity | `users`, `user_preferences`, `levels` |
| Wallet/ledger | `wallet_accounts`, `ledger_transactions`, `ledger_entries` |
| Campaigns | `campaigns`, `campaign_countries`, `tasks`, `auto_source_connections`, `auto_source_requests`, `auto_source_posts`, `auto_campaigns`, `auto_campaign_work` |
| Task execution | `task_attempts`, `task_submissions`, `task_completions`, `user_hidden_tasks` |
| Cheques | `cheques`, `cheque_claims` |
| Payments | `star_packages`, `star_orders`, `payment_events`, `fee_waivers` |
| Referrals | `referral_rewards`, `referral_carries` |
| ОП | `managed_chats`, `mandatory_subscription_configs`, `mandatory_subscription_items`, `mandatory_subscription_check_runs` |
| Trust/safety | `reports`, `support_tickets`, `admin_audit_logs` |
| Platform | `settings`, `setting_history`, `notification_outbox`, `processed_updates`, `telegram_update_inbox` |
| Deferred | `quests`, `user_quest_progress` (not migrated in v1) |

---

## 5. Identity tables

### 5.1 `users`

| Column | Type | Constraints / notes |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `telegram_id` | `BIGINT` | NOT NULL, UNIQUE, `> 0` |
| `username` | `TEXT` | Nullable; Telegram username without `@` |
| `first_name` | `TEXT` | Nullable; safe display name |
| `last_name` | `TEXT` | Nullable |
| `locale` | `VARCHAR(8)` | NOT NULL, default `'ru'`; supported value checked by app |
| `locale_source` | `locale_source` | NOT NULL, default `'fallback'` |
| `country_code` | `CHAR(2)` | Nullable, `^[A-Z]{2}$` |
| `country_selected_at` | `TIMESTAMPTZ` | Nullable |
| `is_premium` | `BOOLEAN` | NOT NULL, default `false` |
| `premium_checked_at` | `TIMESTAMPTZ` | Nullable |
| `role` | `user_role` | NOT NULL, default `'user'` |
| `status` | `user_status` | NOT NULL, default `'active'` |
| `status_reason_code` | `TEXT` | Nullable, stable code |
| `status_changed_by` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `status_changed_at` | `TIMESTAMPTZ` | Nullable |
| `referral_code` | `VARCHAR(32)` | NOT NULL, UNIQUE; opaque public code |
| `referred_by_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE RESTRICT` |
| `referral_bound_at` | `TIMESTAMPTZ` | Nullable |
| `current_level_id` | `BIGINT` | Nullable, FK `levels(id)` `ON DELETE RESTRICT` |
| `completed_tasks_count` | `INTEGER` | NOT NULL, default 0, `>= 0` |
| `last_seen_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `anonymized_at` | `TIMESTAMPTZ` | Nullable |

Constraints:

```sql
CHECK (telegram_id > 0)
CHECK (referred_by_user_id IS NULL OR referred_by_user_id <> id)
CHECK (completed_tasks_count >= 0)
CHECK (country_code IS NULL OR country_code ~ '^[A-Z]{2}$')
```

Indexes:

```sql
UNIQUE (telegram_id)
UNIQUE (referral_code)
INDEX (status)
INDEX (role)
INDEX (referred_by_user_id)
INDEX (lower(username))
INDEX (created_at)
```

Deletion policy: never hard-delete a user with ledger, campaign, cheque, order, report, or audit records. Use `anonymized` and null/obfuscate profile fields after financial closure. `users` rows are referenced with `ON DELETE RESTRICT` from financial tables.

Anonymization blockers:

- non-zero available balance;
- any campaign/cheque/attempt/order not in a terminal state;
- open reports/support tickets involving the user;
- pending reviews;
- positive referral carry (must be resolved or zeroed by policy).

### 5.2 `user_preferences`

| Column | Type | Constraints |
|---|---|---|
| `user_id` | `BIGINT` | PK, FK `users(id)` `ON DELETE CASCADE` |
| `notify_task_updates` | `BOOLEAN` | NOT NULL, default true |
| `notify_reviews` | `BOOLEAN` | NOT NULL, default true |
| `notify_payments` | `BOOLEAN` | NOT NULL, default true |
| `notify_marketing` | `BOOLEAN` | NOT NULL, default false |
| `hide_premium_only` | `BOOLEAN` | NOT NULL, default false |
| `preferred_page_size` | `SMALLINT` | NOT NULL, default 10; `CHECK (preferred_page_size BETWEEN 1 AND 50)` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

`ON DELETE CASCADE` is acceptable here because preferences are non-financial and can be recreated.

### 5.3 `levels`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `code` | `VARCHAR(32)` | NOT NULL, UNIQUE, stable code |
| `name_message_key` | `TEXT` | NOT NULL; locale catalog key |
| `description_message_key` | `TEXT` | NOT NULL; locale catalog key |
| `threshold_completed_tasks` | `INTEGER` | NOT NULL, `>= 0`, UNIQUE |
| `sort_order` | `INTEGER` | NOT NULL, UNIQUE |
| `benefits` | `JSONB` | NOT NULL, default `'{}'`; non-financial display/limits |
| `is_active` | `BOOLEAN` | NOT NULL, default true |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Level names/descriptions are localized by message key, not stored translated text. Thresholds are data-driven defaults; owner may change them.

Seed (provisional; owner may change):

| Code | Threshold | Display key |
|---|---:|---|
| `starter` | 0 | `level.starter.name` |
| `bronze` | 10 | `level.bronze.name` |
| `silver` | 50 | `level.silver.name` |
| `gold` | 200 | `level.gold.name` |
| `platinum` | 1,000 | `level.platinum.name` |

---

## 6. Wallet and ledger tables

### 6.1 `wallet_accounts`

| Column | Type | Constraints / notes |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `owner_type` | `wallet_owner_type` | NOT NULL |
| `owner_id` | `BIGINT` | NOT NULL; `0` for system accounts |
| `account_type` | `wallet_account_type` | NOT NULL |
| `currency` | `CHAR(3)` | NOT NULL, default `'PTS'` |
| `balance` | `BIGINT` | NOT NULL, default 0 |
| `status` | `wallet_account_status` | NOT NULL, default `'active'` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints:

```sql
UNIQUE (owner_type, owner_id, account_type, currency)

CHECK (owner_id >= 0)
CHECK (currency = 'PTS')

-- Account type must match owner type
CHECK (
  (account_type = 'user_available'      AND owner_type = 'user')     OR
  (account_type = 'campaign_escrow'     AND owner_type = 'campaign') OR
  (account_type = 'attempt_escrow'      AND owner_type = 'attempt')  OR
  (account_type = 'cheque_escrow'       AND owner_type = 'cheque')   OR
  (account_type = 'refund_escrow'       AND owner_type = 'star_order') OR
  (account_type IN ('platform_fee_revenue','marketing_budget',
                    'referral_payable','referral_expense',
                    'platform_adjustment','payment_clearing')
   AND owner_type = 'system')
)

-- Signed balance rules per account type.
CHECK (
  (account_type IN ('user_available','campaign_escrow','attempt_escrow',
                    'cheque_escrow','refund_escrow','platform_fee_revenue',
                    'marketing_budget','referral_payable')
   AND balance >= 0)
  OR
  (account_type = 'referral_expense' AND balance <= 0)
  OR
  (account_type IN ('payment_clearing','platform_adjustment'))
)
```

System accounts seeded once:

| owner_type | owner_id | account_type | Signed balance rule |
|---|---|---:|---|
| `system` | 0 | `platform_fee_revenue` | `>= 0` |
| `system` | 0 | `marketing_budget` | `>= 0` |
| `system` | 0 | `referral_payable` | `>= 0` |
| `system` | 0 | `referral_expense` | `<= 0` |
| `system` | 0 | `platform_adjustment` | unrestricted, audited per operation |
| `system` | 0 | `payment_clearing` | unrestricted (external contra) |

Why `payment_clearing` may be negative: it represents Points created by a Stars purchase (external value received) before/while the corresponding user liability exists. Its negative magnitude is the total outstanding purchased Points, reconciled against `star_orders`.

Why `platform_adjustment` may be negative: it is the cumulative net of audited admin credits and debits. Every entry references an `admin_operations` row with actor and reason. It is never used to fund referrals, and it is excluded from the "no negative" rule because it is an equity clearing line, not a spendable pool.

No generic `platform_treasury` account exists. Referral obligations are never financed by an unexplained negative balance: they are either paid from a funded `marketing_budget` or accrued in `referral_payable` against `referral_expense`.

Indexes:

```sql
UNIQUE (owner_type, owner_id, account_type, currency)
INDEX (owner_type, owner_id)
INDEX (account_type, status)
```

Deletion policy: never delete an account referenced by ledger entries. Close with `status='closed'` only after balance is zero and no entries are pending.

### 6.2 `ledger_transactions`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `operation_type` | `ledger_operation_type` | NOT NULL |
| `idempotency_key` | `VARCHAR(160)` | NOT NULL, UNIQUE |
| `status` | `ledger_transaction_status` | NOT NULL, default `'draft'` |
| `currency` | `CHAR(3)` | NOT NULL, default `'PTS'` |
| `reference_type` | `VARCHAR(32)` | NOT NULL, stable code |
| `reference_id` | `BIGINT` | NOT NULL |
| `actor_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `description_code` | `TEXT` | NOT NULL, language-neutral |
| `metadata` | `JSONB` | NOT NULL, default `'{}'`; no secrets |
| `reverses_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK self `ON DELETE RESTRICT` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `posted_at` | `TIMESTAMPTZ` | Nullable; required when `status='posted'` |

Indexes:

```sql
UNIQUE (idempotency_key)
INDEX (reference_type, reference_id)
INDEX (operation_type, created_at)
INDEX (actor_user_id, created_at)
INDEX (status, created_at)
CHECK (currency = 'PTS')
CHECK ((status = 'posted' AND posted_at IS NOT NULL)
    OR (status = 'draft'   AND posted_at IS NULL))
```

Deletion policy: never delete or update a posted transaction. A `draft` row that was never posted may be purged after the retention interval; corrections use a new transaction with `reverses_transaction_id` and compensating entries.

### 6.3 `ledger_entries`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `transaction_id` | `BIGINT` | NOT NULL, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `account_id` | `BIGINT` | NOT NULL, FK `wallet_accounts(id)` `ON DELETE RESTRICT` |
| `amount` | `BIGINT` | NOT NULL, `<> 0`; positive credit, negative debit |
| `balance_after` | `BIGINT` | NOT NULL; account balance after this entry |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Indexes:

```sql
UNIQUE (transaction_id, account_id)
INDEX (account_id, created_at)
INDEX (transaction_id)
```

Deletion policy: never delete or update.

### 6.4 Ledger enforcement

Rules for a **posted** transaction:

1. at least two entries;
2. at least two non-zero entries;
3. `SUM(amount) = 0`;
4. every entry uses the transaction's currency;
5. no entry amount is zero;
6. one entry per account per transaction.

Application checks alone are insufficient. PostgreSQL enforcement:

```sql
-- 1. Shape of each transaction, evaluated at commit.
CREATE CONSTRAINT TRIGGER ledger_transaction_shape
AFTER INSERT OR UPDATE ON ledger_entries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION assert_ledger_transaction_shape();

-- 2. Transactions created without entries. Attached to the transaction row so
--    an empty transaction cannot escape an entry-only trigger.
CREATE CONSTRAINT TRIGGER ledger_transaction_posted_valid
AFTER INSERT OR UPDATE ON ledger_transactions
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
WHEN (NEW.status = 'posted')
EXECUTE FUNCTION assert_ledger_transaction_posted_valid();

-- 3. Immutability.
CREATE TRIGGER ledger_posted_immutable
BEFORE UPDATE OR DELETE ON ledger_transactions
FOR EACH ROW
WHEN (OLD.status = 'posted')
EXECUTE FUNCTION reject_ledger_mutation();

CREATE TRIGGER ledger_entries_immutable
BEFORE UPDATE OR DELETE ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION reject_ledger_mutation();
```

`assert_ledger_transaction_posted_valid()` locks the transaction's entries, counts them, checks non-zero entries, sums them, verifies the currency, and raises if any rule fails. Because it runs deferred at commit, the posting service can insert the transaction and its entries in any order inside one transaction.

Draft lifecycle: a transaction row is inserted as `draft`; entries are inserted; the service sets `status='posted'` and `posted_at`; commit runs the deferred validation. A transaction that remains `draft` at commit is allowed only for an explicit multi-step import and is never visible to balances; the retention job purges abandoned drafts.

Additional rules:

- Account updates use `SELECT ... FOR UPDATE` in ascending account ID order; check the signed balance rule after posting.
- The reconciliation job compares `balance` with `SUM(entries)` and checks transaction shape.
- Only the wallet service may insert ledger rows. This is enforced today by service ownership and review; separate least-privilege database roles for ledger writes are planned and not yet implemented.

### 6.5 Account lifecycle

| Account | Created when | Closed when |
|---|---|---|
| `user_available` | User registration | Never normally; `closed` only after anonymization and zero balance |
| `campaign_escrow` | Campaign funded | Campaign fully settled/cancelled and balance zero |
| `attempt_escrow` | Attempt reserved | Attempt settled/released and balance zero |
| `cheque_escrow` | Cheque created | Cheque fully claimed/cancelled/expired and balance zero |
| `refund_escrow` | Stars refund operation reserves Points | Refund finalized or released and balance zero |
| `platform_fee_revenue` | Seed | Never |
| `marketing_budget` | Seed | Never |
| `referral_payable` | Seed | Never |
| `referral_expense` | Seed | Never |
| `platform_adjustment` | Seed | Never |
| `payment_clearing` | Seed | Never |

Closing an account is an accounting state change, not a delete.

---

## 7. Campaign and task tables

### 7.1 `campaigns`

| Column | Type | Constraints / notes |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `owner_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `title` | `TEXT` | Nullable, advertiser-visible internal title |
| `task_type` | `task_type` | NOT NULL; primary task type |
| `target_type` | `campaign_target_type` | NOT NULL |
| `target_chat_id` | `BIGINT` | Nullable |
| `target_message_id` | `BIGINT` | Nullable |
| `target_url` | `TEXT` | Nullable; canonical validated URL |
| `verification_mode` | `verifier_mode` | NOT NULL |
| `budget_total` | `BIGINT` | NOT NULL, `> 0` |
| `gross_cost_per_completion` | `BIGINT` | NOT NULL, `> 0` |
| `max_completions` | `INTEGER` | NOT NULL, `>= 1` |
| `funding_seq` | `INTEGER` | NOT NULL, default 0, `>= 0`; display sequence, not an idempotency key |
| `refund_seq` | `INTEGER` | NOT NULL, default 0, `>= 0`; display sequence, not an idempotency key |
| `fee_rate_bps` | `INTEGER` | NOT NULL, `0..10000` |
| `performer_share_bps` | `INTEGER` | NOT NULL, `0..10000` |
| `fee_policy_snapshot` | `JSONB` | NOT NULL; rates, rounding version, waiver policy |
| `content_locale` | `VARCHAR(8)` | NOT NULL; advertiser-authored locale |
| `instructions` | `TEXT` | NOT NULL; user-authored content |
| `premium_only` | `BOOLEAN` | NOT NULL, default false |
| `retention_days` | `INTEGER` | Nullable, `1..30` |
| `auto_enabled` | `BOOLEAN` | NOT NULL, default false |
| `status` | `campaign_status` | NOT NULL, default `'draft'` |
| `pause_reason` | `pause_reason` | Nullable |
| `pause_detail` | `TEXT` | Nullable, safe internal detail |
| `expires_at` | `TIMESTAMPTZ` | Nullable |
| `activated_at` | `TIMESTAMPTZ` | Nullable |
| `draining_started_at` | `TIMESTAMPTZ` | Nullable; set when entering `draining` |
| `closed_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints:

```sql
CHECK (budget_total > 0)
CHECK (gross_cost_per_completion > 0)
CHECK (budget_total >= gross_cost_per_completion)
CHECK (max_completions >= 1)
CHECK (funding_seq >= 0)
CHECK (refund_seq >= 0)
CHECK (fee_rate_bps BETWEEN 0 AND 10000)
CHECK (performer_share_bps BETWEEN 0 AND 10000)
-- Nominal rates must partition 100%; the actual fee is floored at settlement
-- and snapshotted on each completion.
CHECK (fee_rate_bps + performer_share_bps = 10000)
CHECK (max_completions = budget_total / gross_cost_per_completion)
CHECK (retention_days IS NULL OR retention_days BETWEEN 1 AND 30)
-- A pause reason exists only while the campaign is paused. `cancellation_pending`
-- is a paused substate; when cancellation completes, status becomes cancelled
-- and pause_reason is cleared.
CHECK (pause_reason IS NULL OR status = 'paused')
-- draining is reachable only after activation.
CHECK (status <> 'draining' OR activated_at IS NOT NULL)
CHECK ((status = 'draining') = (draining_started_at IS NOT NULL))
```

`draining` semantics:

- `draining` accepts no new attempts/reservations.
- Existing attempts continue to `settled`, `failed`, `expired`, or `cancelled`.
- `completed` is permitted only when no attempt is in `started`, `waiting`, `submitted`, or `pending_retention` for any task of the campaign, and no attempt escrow has a non-zero balance. Enforced by the completion service inside the transaction plus a reconciliation check.
- `draining` → `active` is allowed only when the transition was automatic (capacity/budget/target-driven) and no human pause/cancel occurred. Until `campaign_status_events` exists (ADR-063), the service records the trigger in structured logs; administrative status changes are recorded in `admin_audit_logs`.
- `draining` → `cancelled`/`expired` follows the normal refund rules.

Indexes:

```sql
INDEX (owner_id, status)
INDEX (status, created_at)
INDEX (target_chat_id)
INDEX (status, expires_at)
```

Deletion policy: a `draft` campaign with no tasks and no ledger transactions may be hard-deleted after explicit cleanup. Any funded/published campaign is never deleted; cancel/close it.

`max_completions` is derived at funding time as `floor(budget_total / gross_cost_per_completion)`. A budget increase recalculates capacity from the new total; already settled/reserved amounts still count. The escrow, not this number, is the hard spending limit.

Because the equality check above is immediate, a budget increase must update `budget_total` and `max_completions` in the same `UPDATE` statement (or use a deferrable constraint). Do not update them in two statements inside one transaction.

### 7.1.1 `campaign_funding_operations`

One row per confirmed funding or budget-increase operation. The client may create the row in `pending` before showing the confirmation screen; confirming reuses the same row.

| Column | Type | Constraints |
|---|---|---|
| `id` | `UUID` | PK, server-generated; used in the idempotency key |
| `campaign_id` | `BIGINT` | NOT NULL, FK `campaigns(id)` `ON DELETE RESTRICT` |
| `seq` | `INTEGER` | NOT NULL, `> 0`; display order |
| `amount` | `BIGINT` | NOT NULL, `> 0` |
| `status` | `TEXT` | NOT NULL, `pending` \| `confirmed` \| `cancelled` |
| `ledger_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` |
| `created_by` | `BIGINT` | NOT NULL, FK `users(id)` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `confirmed_at` | `TIMESTAMPTZ` | Nullable |

Constraints/indexes: `UNIQUE (campaign_id, seq)`, `UNIQUE (ledger_transaction_id) WHERE NOT NULL`, `INDEX (campaign_id, status)`.

`seq` is `max(seq)+1` computed under the campaign row lock. The idempotency key is `campaign_fund:{campaign_id}:{id}`; retrying the confirmation reuses `id` and returns the stored transaction.

### 7.1.2 `campaign_refund_operations`

| Column | Type | Constraints |
|---|---|---|
| `id` | `UUID` | PK, server-generated |
| `campaign_id` | `BIGINT` | NOT NULL, FK `campaigns(id)` `ON DELETE RESTRICT` |
| `seq` | `INTEGER` | NOT NULL, `> 0` |
| `amount` | `BIGINT` | NOT NULL, `> 0` |
| `reason_code` | `TEXT` | NOT NULL |
| `ledger_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` |
| `created_by` | `BIGINT` | Nullable, FK `users(id)`; null for system expiry |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes: `UNIQUE (campaign_id, seq)`, `UNIQUE (ledger_transaction_id) WHERE NOT NULL`.

### 7.2 `campaign_countries`

| Column | Type | Constraints |
|---|---|---|
| `campaign_id` | `BIGINT` | FK `campaigns(id)` `ON DELETE CASCADE` |
| `country_code` | `CHAR(2)` | `^[A-Z]{2}$` |
| | | PK `(campaign_id, country_code)` |

Index: `INDEX (country_code, campaign_id)` for targeting queries.

### 7.3 `tasks`

| Column | Type | Constraints / notes |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `campaign_id` | `BIGINT` | NOT NULL, FK `campaigns(id)` `ON DELETE RESTRICT` |
| `source_kind` | `task_source_kind` | NOT NULL, default `'manual'` |
| `task_type` | `task_type` | NOT NULL |
| `target_chat_id` | `BIGINT` | Nullable |
| `target_message_id` | `BIGINT` | Nullable |
| `target_bot_username` | `TEXT` | Nullable |
| `web_app_url` | `TEXT` | Nullable |
| `verifier_mode` | `verifier_mode` | NOT NULL |
| `instructions` | `TEXT` | NOT NULL |
| `content_locale` | `VARCHAR(8)` | NOT NULL |
| `verifier_config` | `JSONB` | NOT NULL, default `'{}'`; no secrets |
| `retention_days` | `INTEGER` | Nullable, `1..30` |
| `max_completions` | `INTEGER` | NOT NULL, `>= 1` |
| `completed_count` | `INTEGER` | NOT NULL, default 0, `>= 0` |
| `status` | `task_status` | NOT NULL, default `'draft'` |
| `pause_reason` | `pause_reason` | Nullable |
| `pause_detail` | `TEXT` | Nullable |
| `activated_at` | `TIMESTAMPTZ` | Nullable |
| `closed_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints:

```sql
CHECK (completed_count BETWEEN 0 AND max_completions)
CHECK (max_completions >= 1)
CHECK (retention_days IS NULL OR retention_days BETWEEN 1 AND 30)
CHECK (pause_reason IS NULL OR status = 'paused')
```

A task has no independent expiry status in v1. It closes when its campaign expires/cancels (`task_status='cancelled'`) or by explicit admin/owner action. The campaign `expires_at` is authoritative; a task-level expiry column would introduce a second, conflicting clock.

Unique/index:

```sql
-- One manual task per campaign; auto campaigns may create many tasks.
CREATE UNIQUE INDEX tasks_one_manual_per_campaign
  ON tasks (campaign_id)
  WHERE source_kind = 'manual';

INDEX (campaign_id, status)
INDEX (status, task_type, created_at)
INDEX (target_chat_id, target_message_id)
```

Deletion policy: never delete a task with attempts/completions. Draft tasks with no activity may be deleted with their draft campaign. Otherwise archive via status.

### 7.4 `auto_source_connections`

Owner-verified public channel source. This table is separate from `managed_chats` (administrator-verifier capability); reception requires bot membership only.

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `owner_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `telegram_chat_id` | `BIGINT` | NOT NULL, UNIQUE, `< 0` |
| `username` | `TEXT` | NOT NULL, `^[A-Za-z0-9_]{4,32}$`; displayed/observed username |
| `verified_username` | `TEXT` | Nullable, `^[A-Za-z0-9_]{4,32}$`; last owner-verified public username snapshot |
| `username_verified_at` | `TIMESTAMPTZ` | Nullable; when the snapshot was last confirmed |
| `username_stale` | `BOOLEAN` | NOT NULL, default false; blocks ingestion/new tasks until explicit re-verification |
| `title` | `TEXT` | Nullable |
| `status` | `auto_source_status` | NOT NULL, default `'pending'` (`pending`, `active`, `disabled`) |
| `ingestion_enabled` | `BOOLEAN` | NOT NULL, default false |
| `bot_member_status` | `TEXT` | NOT NULL, default `'unknown'` |
| `bot_is_member` | `BOOLEAN` | NOT NULL, default false |
| `membership_observed_at` | `TIMESTAMPTZ` | Nullable |
| `last_membership_update_id` | `BIGINT` | Nullable |
| `disabled_at` | `TIMESTAMPTZ` | Nullable |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Migration `a7d3e9b1c2f4` adds `verified_username`, `username_verified_at`, `username_stale`, and the `verified_username_format` check, and backfills the snapshot from `username` for existing rows. The canonical identity is `telegram_chat_id`; a post identity is `(source_chat_id, source_message_id)`. A missing or changed observed username sets `username_stale` and disables ingestion; `ingestion`, task creation, catalogue rendering, and Starts require a non-stale snapshot whose `username` matches `verified_username` and whose task URL (if any) embeds that same username. Re-selecting the same canonical chat id through a fresh `ChatShared` replaces `verified_username` and clears staleness without auto-resuming campaigns or tasks.

Indexes: `INDEX (owner_id, status)`, `INDEX (ingestion_enabled, status)`.

### 7.5 `auto_source_requests`, `auto_source_posts`, `auto_campaigns`, `auto_campaign_work`

`auto_source_requests` stores single-use `KeyboardButtonRequestChat` selections bound to `(bot_id, request_id)` and the pressing Telegram user: `id`, `request_id`, `bot_id`, `owner_id`, `requested_by_telegram_id`, creation/membership/channel flags (all constrained true), `issued_at`, `expires_at`, `consumed_at`, `selected_chat_id`, `connection_id`. `UNIQUE (bot_id, request_id)`, `INDEX (owner_id, issued_at)`.

`auto_source_posts` is the permanent compact post identity: `id`, `source_connection_id`, `source_chat_id`, `source_message_id`, `source_username`, `source_url`, `revision` (`>= 1`), `status` (`auto_post_status`), `first_seen_at`, `last_seen_at`, `edited_at`, `last_edit_update_id`, `created_at`. `UNIQUE (source_chat_id, source_message_id)`. A post observed while the source is stale or whose username is missing/changed is retained as a `skipped` tombstone with `source_url` null and no work, so a later redelivery cannot become a task.

`auto_campaigns` links a campaign to its source: `id`, `campaign_id` (NOT NULL, UNIQUE, FK), `source_connection_id` (nullable FK `auto_source_connections`), `source_chat_id`, `is_active`, `queue_epoch` (`>= 0`), `capacity_notice_last_at`, `capacity_dropped_total` (`>= 0`), timestamps. Partial unique index `auto_campaigns_one_active_per_source` on `(source_chat_id)` where `is_active` enforces one active auto campaign per source.

`auto_campaign_work` is the bounded per-campaign queue: `id`, `auto_campaign_id`, `source_post_id`, `task_id` (nullable, UNIQUE), `status` (`auto_work_status`: `pending`, `processing`, `task_created`, `deferred_queue_full`, `cancelled`, `expired`, `skipped`, `failed`), `queue_epoch`, `attempt_count` (`>= 0`), `next_attempt_at`, `deferral_origin_at`, `lease_owner`, `lease_expires_at`, `failure_code`, `terminal_at`, timestamps. `UNIQUE (auto_campaign_id, source_post_id)`. Deferral under temporary reservation pressure returns a leased row to `pending` with `failure_code = 'reservation_pressure'`, incremented `attempt_count`, cleared lease, and backoff `next_attempt_at`; bounded by `deferral_origin_at` and the deferral-expiry sweep.

The legacy `auto_campaign_posts` table remains from the initial schema and is retained; Phase 12 ingestion, task linkage, and deduplication use `auto_source_posts` and `auto_campaign_work`.

---

## 8. Task execution tables

### 8.1 `task_attempts`

| Column | Type | Constraints / notes |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `task_id` | `BIGINT` | NOT NULL, FK `tasks(id)` `ON DELETE RESTRICT` |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `nonce` | `UUID` | NOT NULL, UNIQUE, server-generated |
| `status` | `attempt_status` | NOT NULL, default `'started'` |
| `reserved_amount` | `BIGINT` | NOT NULL, `> 0`; snapshotted gross cost |
| `fee_rate_bps` | `INTEGER` | NOT NULL, `0..10000`; snapshotted at creation |
| `performer_share_bps` | `INTEGER` | NOT NULL, `0..10000`; `fee_rate_bps + performer_share_bps = 10000` |
| `fee_policy_snapshot` | `JSONB` | NOT NULL; fee policy, rounding version, and waiver policy copied at creation; does **not** decide waiver eligibility |
| `escrow_account_id` | `BIGINT` | NOT NULL, UNIQUE, FK `wallet_accounts(id)` `ON DELETE RESTRICT` |
| `started_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `confirm_after` | `TIMESTAMPTZ` | Nullable; timer gate for `view_post` |
| `expires_at` | `TIMESTAMPTZ` | NOT NULL |
| `retention_until` | `TIMESTAMPTZ` | Nullable |
| `submitted_at` | `TIMESTAMPTZ` | Nullable |
| `settled_at` | `TIMESTAMPTZ` | Nullable |
| `closed_at` | `TIMESTAMPTZ` | Nullable |
| `verifier_payload` | `JSONB` | NOT NULL, default `'{}'`; no secrets |
| `failure_code` | `TEXT` | Nullable, stable code |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints:

```sql
CHECK (reserved_amount > 0)
CHECK (expires_at > started_at)
CHECK (confirm_after IS NULL OR confirm_after >= started_at)
CHECK (retention_until IS NULL OR retention_until > started_at)
CHECK (fee_rate_bps BETWEEN 0 AND 10000)
CHECK (performer_share_bps BETWEEN 0 AND 10000)
CHECK (fee_rate_bps + performer_share_bps = 10000)
```

Creation and reservation are atomic: the attempt row, its `attempt_escrow` account, the `task_attempt_reserve` ledger transaction, the campaign escrow decrement, and the capacity check commit in one PostgreSQL transaction under a campaign row lock. Merely opening a task card never inserts an attempt.

An attempt may end without a completion. `task_completions` is optional (`0..1` per attempt); only a settled attempt creates one. Failed, expired, cancelled, and rejected attempts never create a completion row.

Active attempt uniqueness:

```sql
CREATE UNIQUE INDEX task_attempts_one_active
  ON task_attempts (task_id, user_id)
  WHERE status IN ('started','waiting','submitted','pending_retention');
```

Indexes:

```sql
INDEX (user_id, status, created_at)
INDEX (task_id, status)
INDEX (status, expires_at)
INDEX (status, retention_until)
```

Deletion policy: never delete an attempt with a ledger transaction, submission, or completion. Failed/expired/cancelled attempts remain for audit.

### 8.2 `task_submissions`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `attempt_id` | `BIGINT` | NOT NULL, FK `task_attempts(id)` `ON DELETE RESTRICT` |
| `task_id` | `BIGINT` | NOT NULL, FK `tasks(id)` `ON DELETE RESTRICT` |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `sequence_no` | `INTEGER` | NOT NULL, `> 0` |
| `media_type` | `TEXT` | NOT NULL, e.g. `photo`, `document` |
| `telegram_file_id` | `TEXT` | NOT NULL |
| `telegram_file_unique_id` | `TEXT` | NOT NULL |
| `caption` | `TEXT` | Nullable |
| `review_status` | `submission_status` | NOT NULL, default `'pending_review'` |
| `reviewer_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `decision_reason_code` | `TEXT` | Nullable |
| `decision_note` | `TEXT` | Nullable |
| `submitted_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `reviewed_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes:

```sql
UNIQUE (attempt_id, sequence_no)
INDEX (review_status, submitted_at)
INDEX (task_id, user_id)
INDEX (telegram_file_unique_id)
CHECK (sequence_no > 0)
```

`telegram_file_unique_id` is a dedupe signal, not a hard uniqueness rule (the same screenshot could be reused across different tasks, which is suspicious but not impossible). Review tooling surfaces duplicates.

Deletion/purge policy: financial records remain. Screenshot `telegram_file_id`, `telegram_file_unique_id`, and `caption` are purged (set to a safe tombstone) after the configured retention period (default 90 days after final decision), unless an open dispute/support ticket references them. `media_type` and metadata remain for audit.

### 8.3 `task_completions`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `task_id` | `BIGINT` | NOT NULL, FK `tasks(id)` `ON DELETE RESTRICT` |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `attempt_id` | `BIGINT` | NOT NULL, UNIQUE, FK `task_attempts(id)` `ON DELETE RESTRICT` |
| `submission_id` | `BIGINT` | Nullable, UNIQUE, FK `task_submissions(id)` `ON DELETE RESTRICT` |
| `verifier_type` | `task_type` | NOT NULL |
| `verifier_result` | `JSONB` | NOT NULL; normalized result, no secrets |
| `gross_cost` | `BIGINT` | NOT NULL, `> 0` |
| `performer_reward` | `BIGINT` | NOT NULL, `>= 0` |
| `platform_fee` | `BIGINT` | NOT NULL, `>= 0` |
| `fee_rate_bps` | `INTEGER` | NOT NULL, `0..10000` |
| `fee_waiver_id` | `BIGINT` | Nullable, FK `fee_waivers(id)` `ON DELETE SET NULL` |
| `settlement_transaction_id` | `BIGINT` | NOT NULL, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `status` | `completion_status` | NOT NULL, default `'settled'` |
| `settled_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `reversed_at` | `TIMESTAMPTZ` | Nullable |
| `reversal_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `reversal_reason_code` | `TEXT` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints:

```sql
CHECK (gross_cost > 0)
CHECK (performer_reward >= 0)
CHECK (platform_fee >= 0)
CHECK (performer_reward + platform_fee = gross_cost)
CHECK (fee_rate_bps BETWEEN 0 AND 10000)

UNIQUE (task_id, user_id)  -- one successful completion per task/user in v1
UNIQUE (attempt_id)         -- one completion per attempt, non-null
UNIQUE (settlement_transaction_id)
UNIQUE (reversal_transaction_id)
CHECK ((status = 'reversed') = (reversed_at IS NOT NULL))
CHECK ((status = 'reversed') = (reversal_transaction_id IS NOT NULL))
```

`attempt_id` is `NOT NULL` and `UNIQUE`: a completion always references exactly one attempt, and an attempt has at most one completion. Attempts that never settle have no completion row; they are not forced to create one.

Phase 6 uses the existing schema without a migration. Manual approvals populate the previously nullable `submission_id` so the completion is traceable to the reviewed `task_submissions` row. Reaction, Web App, and Premium Boost configuration/results live in the existing `tasks.verifier_config` and `task_attempts.verifier_payload` JSONB fields; no new columns or tables were added.

Fee-policy timing:

- The attempt snapshots the campaign's base policy (`fee_rate_bps`, `performer_share_bps`, `rounding_version`, waiver policy) when it is created (ADR-036).
- Waiver **eligibility is resolved at settlement**, using `settled_at` and the active `fee_waivers` rows then. Starting or viewing a task never consumes or reserves waiver time.
- Only the settlement transaction writes the completion: it stores the applied `fee_rate_bps` (0 when waived), the single effective `fee_waiver_id`, `platform_fee`, and `performer_reward`. Historical completions are never recalculated from current settings or later waivers.
- When several waiver rows overlap, `fee_waiver_id` records the deterministic choice: the row with the earliest `ends_at`, then the lowest `id`. The financial result is the same for every active row (fee 0).
- A default waiver is a **time window**, not a single-use token: it may cover several completions that settle inside the window. One completion can reference only one waiver row, and the `UNIQUE(attempt_id)` constraint plus the `task_attempt_settlement:{attempt_id}` idempotency key prevent a repeated settlement from recording a second fee decision. A future per-waiver cap needs its own counter/constraint in a migration; the default policy has no cap.

Reversal never deletes the row and never edits `settlement_transaction_id`. It sets `status='reversed'` and adds a compensating transaction, preserving both sides of history.

Indexes: `INDEX (user_id, settled_at)`, `INDEX (task_id)`, `INDEX (status)`.

`UNIQUE (task_id, user_id)` enforces the one-time rule for all v1 task types. If a future task type supports repeat completions, add an explicit repeat policy and a partial unique index instead of weakening this blindly.

Deletion policy: never delete. A reversal uses `status='reversed'` plus a compensating ledger transaction; the original row and transaction remain.

### 8.4 `user_hidden_tasks`

| Column | Type | Constraints |
|---|---|---|
| `user_id` | `BIGINT` | FK `users(id)` `ON DELETE CASCADE` |
| `task_id` | `BIGINT` | FK `tasks(id)` `ON DELETE CASCADE` |
| `hidden_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| | | PK `(user_id, task_id)` |

Index: `INDEX (task_id)`.

`ON DELETE CASCADE` is acceptable because this is a non-financial preference; tasks with financial records are not hard-deleted.

---

## 9. Cheque tables

### 9.1 `cheques`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `creator_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `code_hash` | `BYTEA` | NOT NULL, UNIQUE; keyed lookup hash |
| `code_ciphertext` | `BYTEA` | NOT NULL; encrypted bearer code for creator re-display |
| `code_key_version` | `INTEGER` | NOT NULL, default `0`; key version for both `code_hash` and `code_ciphertext`; contract range 0–65535 |
| `amount_total` | `BIGINT` | NOT NULL, `> 0` |
| `activation_limit` | `INTEGER` | NOT NULL, `>= 1` |
| `activation_count` | `INTEGER` | NOT NULL, default 0 |
| `amount_per_activation` | `BIGINT` | NOT NULL, `> 0` |
| `status` | `cheque_status` | NOT NULL, default `'active'` |
| `escrow_account_id` | `BIGINT` | NOT NULL, UNIQUE, FK `wallet_accounts(id)` `ON DELETE RESTRICT` |
| `expires_at` | `TIMESTAMPTZ` | NOT NULL |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `cancelled_at` | `TIMESTAMPTZ` | Nullable |
| `cancel_reason_code` | `TEXT` | Nullable |

Constraints:

```sql
CHECK (amount_total > 0)
CHECK (activation_limit >= 1)
CHECK (activation_count BETWEEN 0 AND activation_limit)
CHECK (amount_total % activation_limit = 0)
CHECK (amount_per_activation = amount_total / activation_limit)
CHECK (expires_at > created_at)
```

Indexes: `INDEX (creator_id, status)`, `INDEX (status, expires_at)`, `UNIQUE (code_hash)`, `UNIQUE (escrow_account_id)`.

Code handling:

- Generate 160 bits with `secrets.token_bytes(20)`, encode lowercase base32 without padding (32 chars). Version-0 links are `https://t.me/<bot>?start=cheque_<code>` (39-character payload); non-zero versions use `cheque_<version>_<code>` (at most 45 characters), still inside Telegram's 64-character limit.
- Store `code_hash = HMAC-SHA256(lookup_key[version], code)` and `code_ciphertext = AES-GCM(cipher_key[version], code)` for creator re-display. `code_key_version` records the version used for both; legacy rows default to 0. Never log the code, hash input, ciphertext, or key material.
- `code_ciphertext` is decrypted only on the creator's own cheque screen and only with the row's stored version. A missing or incorrect key is a controlled failure; it never falls back to another version.

Deletion policy: never delete. Expire/cancel and retain ledger records.

### 9.2 `cheque_claims`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `cheque_id` | `BIGINT` | NOT NULL, FK `cheques(id)` `ON DELETE RESTRICT` |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `amount` | `BIGINT` | NOT NULL, `> 0` |
| `claim_transaction_id` | `BIGINT` | NOT NULL, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `claimed_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes:

```sql
UNIQUE (cheque_id, user_id)
INDEX (user_id, claimed_at)
INDEX (cheque_id)
CHECK (amount > 0)
```

---

## 10. Payment tables

### 10.1 `star_packages`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `code` | `VARCHAR(32)` | NOT NULL, UNIQUE |
| `stars_amount` | `INTEGER` | NOT NULL, `> 0` |
| `points_amount` | `BIGINT` | NOT NULL, `> 0` |
| `is_active` | `BOOLEAN` | NOT NULL, default true |
| `sort_order` | `INTEGER` | NOT NULL |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Orders snapshot the actual Stars/Points amounts; changing a package never changes an existing order.

### 10.2 `star_orders`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `package_id` | `BIGINT` | Nullable, FK `star_packages(id)` `ON DELETE SET NULL` |
| `payload` | `VARCHAR(128)` | NOT NULL, UNIQUE |
| `stars_amount` | `INTEGER` | NOT NULL, `> 0` |
| `points_amount` | `BIGINT` | NOT NULL, `> 0` |
| `status` | `star_order_status` | NOT NULL, default `'created'` |
| `telegram_payment_charge_id` | `TEXT` | Nullable, UNIQUE when populated |
| `provider_payment_charge_id` | `TEXT` | Nullable |
| `invoice_message_id` | `BIGINT` | Nullable |
| `pre_checkout_at` | `TIMESTAMPTZ` | Nullable |
| `paid_at` | `TIMESTAMPTZ` | Nullable |
| `refunded_at` | `TIMESTAMPTZ` | Nullable |
| `refund_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `refund_reason_code` | `TEXT` | Nullable |
| `refund_reserved_points` | `BIGINT` | Nullable, `>= 0`; Points held in `refund_escrow` |
| `refund_escrow_account_id` | `BIGINT` | Nullable, UNIQUE, FK `wallet_accounts(id)` |
| `reconciling_since` | `TIMESTAMPTZ` | Nullable |
| `last_refund_error_code` | `TEXT` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `expires_at` | `TIMESTAMPTZ` | NOT NULL |

Constraints/indexes:

```sql
CHECK (stars_amount > 0)
CHECK (points_amount > 0)
CHECK (expires_at > created_at)
CHECK (refund_reserved_points IS NULL OR refund_reserved_points >= 0)
CHECK (refund_reserved_points IS NULL OR refund_reserved_points <= points_amount)
-- A reservation exists only while a refund is in flight.
CHECK ((status IN ('refund_pending','reconciling')) = (refund_reserved_points IS NOT NULL))
CHECK ((status = 'reconciling') = (reconciling_since IS NOT NULL))

UNIQUE (payload)
CREATE UNIQUE INDEX star_orders_charge_unique
  ON star_orders (telegram_payment_charge_id)
  WHERE telegram_payment_charge_id IS NOT NULL;
UNIQUE (refund_transaction_id) WHERE NOT NULL
UNIQUE (refund_escrow_account_id) WHERE NOT NULL
INDEX (user_id, status, created_at)
INDEX (status, expires_at)
INDEX (status, reconciling_since)
```

Refund state machine: `paid → refund_pending → refunded`, or `refund_pending → paid` on a definitive Telegram rejection (reservation released), or `refund_pending → reconciling → refunded|paid` when the API outcome is unknown. An order in `refund_pending` or `reconciling` holds its Points in `refund_escrow`; it never has a negative user balance.

### 10.2.1 `star_refund_operations`

| Column | Type | Constraints |
|---|---|---|
| `id` | `UUID` | PK, server-generated; used in the idempotency key |
| `order_id` | `BIGINT` | NOT NULL, FK `star_orders(id)` `ON DELETE RESTRICT` |
| `offered_by` | `BIGINT` | NOT NULL, FK `users(id)`; admin/support actor |
| `reason_code` | `TEXT` | NOT NULL |
| `state` | `TEXT` | NOT NULL: `reserved`, `sent`, `confirmed`, `rejected`, `unknown`, `settled` |
| `reserved_points` | `BIGINT` | NOT NULL, `> 0` |
| `telegram_charge_id` | `TEXT` | NOT NULL |
| `telegram_response_code` | `TEXT` | Nullable, sanitized |
| `attempt_count` | `INTEGER` | NOT NULL, default 0 |
| `last_attempt_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes: `UNIQUE (order_id) WHERE state IN ('reserved','sent','unknown')` (only one non-terminal refund per order), `UNIQUE (order_id, id)` for the key, `INDEX (state, updated_at)`.

A retry of the same operation reuses `id`; a new operation is rejected while a non-terminal one exists. The external call is attempted at most once per operation unless reconciliation proves the first call never reached Telegram; an unknown outcome is reconciled, not retried blindly.

Deletion policy: never delete.

### 10.3 `payment_events`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `order_id` | `BIGINT` | Nullable, FK `star_orders(id)` `ON DELETE RESTRICT` |
| `update_id` | `BIGINT` | NOT NULL; diagnostic and delivery dedupe only |
| `event_type` | `TEXT` | NOT NULL; `pre_checkout`, `successful_payment`, `refund`, `chargeback`, `anomaly` |
| `charge_id` | `TEXT` | Nullable |
| `safe_payload` | `JSONB` | NOT NULL, default `'{}'`; no secrets |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Indexes: `INDEX (update_id)`, `INDEX (order_id, event_type)`, `INDEX (created_at)`, `UNIQUE (charge_id) WHERE event_type = 'successful_payment' AND charge_id IS NOT NULL`.

`update_id` is stored for diagnostics and short-term delivery dedupe only. Telegram may reset `update_id` after a long gap, so it is never a financial identity. Payment identity is `telegram_payment_charge_id` plus the immutable order; `payload` is unique and immutable. `payment_events` therefore has no global uniqueness on `update_id`; only successful-payment `charge_id` is unique.

### 10.4 `fee_waivers`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `source_order_id` | `BIGINT` | NOT NULL, UNIQUE, FK `star_orders(id)` `ON DELETE RESTRICT` |
| `starts_at` | `TIMESTAMPTZ` | NOT NULL |
| `ends_at` | `TIMESTAMPTZ` | NOT NULL |
| `status` | `waiver_status` | NOT NULL, default `'active'` |
| `revoked_at` | `TIMESTAMPTZ` | Nullable |
| `revoke_reason_code` | `TEXT` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes:

```sql
CHECK (ends_at > starts_at)
UNIQUE (source_order_id)
INDEX (user_id, status, ends_at)
```

Stacking policy (default): each qualifying paid order creates its own waiver row; the effective window is the union of active rows. No cap unless the owner configures one. A refund revokes only the unused future portion of the waiver from that order.

Resolution policy (ADR-064): eligibility is evaluated at settlement against `settled_at`; the completion stores the applied rate and at most one `fee_waiver_id`. Starting an attempt never reserves waiver time. Because the default entitlement is a window rather than a single-use token, one waiver may discount several settlements inside its window; this is not double-spending. A capped entitlement would require an explicit counter and constraint added by migration.

### 10.5 Phase 10 implementation notes

- Migration `b3f6a1c9d2e4` seeds the initial `star_packages` rows (`stars_50`, `stars_100`, `stars_250`, `stars_500`, `stars_1000`) and widens `ck_payment_events_event_type_valid` to allow `anomaly`.
- `star_orders.payload` is the immutable invoice lookup key. `telegram_payment_charge_id` stays nullable until settlement and is unique when present. The refund escrow account is linked by `refund_escrow_account_id`; the refund operation itself is linked from `star_refund_operations.order_id`.
- `payment_events` stores `pre_checkout` results and `anomaly` codes with bounded safe payloads (amounts, prior status, reason code). It never stores a bot token, provider token, raw update object, or secret.
- The successful-payment partial unique index is the final duplicate guard. `update_id` remains diagnostic only. Event insertion and the ledger posting share one transaction.
- An order in `refund_pending` or `reconciling` has `refund_reserved_points`, `refund_escrow_account_id`, and (for `reconciling`) `reconciling_since`. A terminal refund clears the reservation and sets `refunded_at` and `refund_transaction_id`.
- The Phase 10 tests use the real PostgreSQL schema, seed packages, and a fake Telegram gateway; no live Telegram token is used.
- The hardening pass needs no new migration. The unique `star_orders.payload` carries durable per-render request idempotency; `invoice_message_id` stays nullable while an order is claimed `invoice_sent` before the network call; `star_refund_operations.state` plus `created_at`/`last_attempt_at` distinguish an abandoned `reserved` claim from a `sent` call that may have happened.
- `star_orders.points_amount` is the immutable settlement snapshot. Telegram is authoritative only for `stars_amount`, currency, and charge id; the conversion policy is read only for the live waiver threshold/hours.
- `star_orders.invoice_message_id` is optional metadata, not a state machine input. It may remain null after an ambiguous send and may be filled later while the order is `invoice_sent`, `pre_checkout_passed`, or `paid`; filling it never changes the status and never overwrites a different stored value. No schema change is needed for the reliability correction.

---

## 11. Referral tables

### 11.1 `referral_rewards`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `referrer_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `referred_user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `completion_id` | `BIGINT` | NOT NULL, UNIQUE, FK `task_completions(id)` `ON DELETE RESTRICT` |
| `base_reward_amount` | `BIGINT` | NOT NULL, `>= 0` |
| `rate_bps` | `INTEGER` | NOT NULL, `0..10000` |
| `reward_amount` | `BIGINT` | NOT NULL, `>= 0` |
| `carry_before` | `INTEGER` | NOT NULL, `0..9999` |
| `carry_after` | `INTEGER` | NOT NULL, `0..9999` |
| `status` | `referral_reward_status` | NOT NULL, default `'calculated'` |
| `accrual_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `payout_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `reversal_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` `ON DELETE RESTRICT` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `paid_at` | `TIMESTAMPTZ` | Nullable |
| `reversed_at` | `TIMESTAMPTZ` | Nullable |

Constraints:

```sql
CHECK (referrer_id <> referred_user_id)
CHECK (base_reward_amount >= 0)
CHECK (reward_amount >= 0)
CHECK (rate_bps BETWEEN 0 AND 10000)
CHECK (carry_before BETWEEN 0 AND 9999)
CHECK (carry_after BETWEEN 0 AND 9999)
UNIQUE (completion_id)

-- Status must match the transactions that exist.
CHECK (
  (status = 'calculated' AND reward_amount = 0
     AND accrual_transaction_id IS NULL AND payout_transaction_id IS NULL)
  OR (status = 'accrued' AND reward_amount > 0
     AND accrual_transaction_id IS NOT NULL AND payout_transaction_id IS NULL)
  OR (status = 'paid' AND reward_amount > 0
     AND payout_transaction_id IS NOT NULL)
  OR (status = 'reversed' AND reversal_transaction_id IS NOT NULL)
)
CHECK (status <> 'paid' OR paid_at IS NOT NULL)
CHECK ((status = 'reversed') = (reversed_at IS NOT NULL))
CHECK ((status = 'reversed') = (reversal_transaction_id IS NOT NULL))
```

Status meaning:

| Status | Spendable for referrer | Meaning |
|---|---|---|
| `calculated` | no | Rounded reward was zero; row exists for audit/carry only |
| `accrued` | **no** | Marketing budget was short; obligation recorded in `referral_payable` |
| `paid` | yes | Points credited to `user_available`; funded from `marketing_budget` |
| `reversed` | depends | Compensating transaction posted; see ECONOMY 9.4 |

A zero-Point reward still creates the calculation row (for audit and carry continuity) but no ledger transaction, because ledger entries cannot have a zero amount.

Indexes: `INDEX (referrer_id, created_at)`, `INDEX (referred_user_id)`, `INDEX (status, created_at)`.

`carry_before`/`carry_after` are in ten-thousandths of a Point (basis-point numerator). See `docs/ECONOMY.md`.

### 11.2 `referral_carries`

| Column | Type | Constraints |
|---|---|---|
| `referrer_id` | `BIGINT` | FK `users(id)` `ON DELETE RESTRICT` |
| `rate_bps` | `INTEGER` | `0..10000` |
| `numerator` | `INTEGER` | NOT NULL, `0..9999` |
| `denominator` | `INTEGER` | NOT NULL, default 10000, `> 0` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| | | PK `(referrer_id, rate_bps)` |

Constraint: `CHECK (numerator >= 0 AND numerator < denominator)`.

One carry bucket per referrer/rate, so a future premium rate can coexist without losing fractions from the standard rate.

---

## 12. Mandatory Subscription (ОП) tables

### 12.1 `managed_chats`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `owner_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `telegram_chat_id` | `BIGINT` | NOT NULL |
| `chat_type` | `TEXT` | NOT NULL; `channel`, `group`, `supergroup` |
| `title` | `TEXT` | Nullable |
| `username` | `TEXT` | Nullable |
| `invite_link_ciphertext` | `BYTEA` | Nullable; AES-GCM encrypted at rest, never plaintext |
| `invite_link_fingerprint` | `BYTEA` | Nullable; keyed hash for equality/dedupe without decryption |
| `invite_link_updated_at` | `TIMESTAMPTZ` | Nullable |
| `bot_member_status` | `TEXT` | NOT NULL, default `'unknown'` |
| `can_check_members` | `BOOLEAN` | NOT NULL, default false |
| `access_state` | `managed_chat_access_state` | NOT NULL, default `'unknown'` |
| `last_checked_at` | `TIMESTAMPTZ` | Nullable |
| `removed_at` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Constraints/indexes:

```sql
UNIQUE (owner_id, telegram_chat_id)
INDEX (telegram_chat_id)
INDEX (owner_id, access_state)
```

Deletion policy: soft remove via `removed_at`; never hard-delete while referenced by a mandatory subscription item or check run.

Private invite links are bearer secrets:

- only `invite_link_ciphertext` and `invite_link_fingerprint` are stored; there is no plaintext column;
- the application decrypts a link only server-side to build a Telegram *URL button* for a participant who has not passed the check; the URL is never included in message text, logs, errors, analytics, or outbox payloads;
- owner-facing screens show only a masked form (`https://t.me/+••••••••`);
- fingerprint equality is keyed (HMAC-SHA-256); the encryption key and the lookup key are derived with HKDF domain separation from the retained cheque keyring, so no new deployment secret is introduced;
- a missing or invalid key disables setting/replacing private links and fails closed; an undecryptable retained envelope hides the join button instead of surfacing ciphertext;
- replacing a link overwrites the stored envelope and fingerprint; the bot cannot revoke the old Telegram invite, so the owner must revoke it in Telegram;
- a leaked link is treated as an incident under `SECURITY.md`.


### 12.2 `mandatory_subscription_configs`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `owner_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `name` | `TEXT` | NOT NULL |
| `is_active` | `BOOLEAN` | NOT NULL, default true |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Index: `UNIQUE (owner_id, name)`.

### 12.3 `mandatory_subscription_items`

| Column | Type | Constraints |
|---|---|---|
| `config_id` | `BIGINT` | FK `mandatory_subscription_configs(id)` `ON DELETE CASCADE` |
| `managed_chat_id` | `BIGINT` | FK `managed_chats(id)` `ON DELETE RESTRICT` |
| `sort_order` | `INTEGER` | NOT NULL, `>= 0` |
| `is_required` | `BOOLEAN` | NOT NULL, default true |
| | | PK `(config_id, managed_chat_id)` |

Index: `UNIQUE (config_id, sort_order)`.

### 12.4 `mandatory_subscription_check_runs`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `config_id` | `BIGINT` | NOT NULL, FK `mandatory_subscription_configs(id)` `ON DELETE RESTRICT` |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `result` | `TEXT` | NOT NULL; `pass`, `fail`, `partial`, `error` |
| `details` | `JSONB` | NOT NULL, default `'{}'`; per-chat result, no secrets |
| `checked_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Indexes: `INDEX (user_id, checked_at)`, `INDEX (config_id, checked_at)`.

This table is audit/UX support, not a reward source. It must not be joined to `task_completions`.

### 12.5 Phase 11 implementation notes

- No migration was added: the four tables and their constraints already existed at migration head `b3f6a1c9d2e4`; `alembic check` reports no new upgrade operations.
- `mandatory_subscription_check_runs.details` stores only `managed_chat_id`, `required`, per-item result, member status, retry-after, a safe reason, and a safe blocked detail. It never stores invite links, Telegram payloads, or member personal data.
- `managed_chats.invite_link_fingerprint` is a keyed HMAC-SHA-256 digest (32 bytes). The ciphertext is an AES-256-GCM envelope with a key-version header. Both keys are derived from the retained cheque keyring with HKDF domain separation.
- Service-layer ownership predicates are part of every config/chat/item query (`owner_id` is always bound). Row locks (`SELECT … FOR UPDATE`) protect owner, config, chat, and item mutations; duplicate item inserts are idempotent and reordering parks rows above the current range before assigning contiguous orders, so the unique `(config_id, sort_order)` constraint cannot be violated by a swap.
- Telegram calls happen outside open database transactions: the check plan is read in a short session, the gateway is called with no transaction open, and the result is recorded in a new `UnitOfWork`.
- A removed chat keeps `removed_at` set and is never resurrected by a later `my_chat_member` update. Access restoration updates metadata only; `is_active` is not changed.
- `MANDATORY_GLOBAL_CONFIG_ID` is deployment configuration, not a database policy column. The database row remains owner-scoped. Trust is evaluated by joining the config to its owner's `role`.


---

## 13. Trust, safety, and support tables

### 13.1 `reports`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `reporter_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `target_type` | `report_target_type` | NOT NULL |
| `target_id` | `BIGINT` | NOT NULL |
| `reason_code` | `TEXT` | NOT NULL, stable code |
| `comment` | `TEXT` | Nullable |
| `status` | `report_status` | NOT NULL, default `'open'` |
| `assignee_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `decision_code` | `TEXT` | Nullable |
| `decision_note` | `TEXT` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `resolved_at` | `TIMESTAMPTZ` | Nullable |

Indexes: `INDEX (status, created_at)`, `INDEX (target_type, target_id)`, `INDEX (reporter_id)`.

### 13.2 `support_tickets`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `category` | `TEXT` | NOT NULL, stable code |
| `subject` | `TEXT` | NOT NULL |
| `status` | `support_status` | NOT NULL, default `'open'` |
| `related_type` | `TEXT` | Nullable; `star_order`, `cheque`, `campaign`, `task`, `review` |
| `related_id` | `BIGINT` | Nullable |
| `assignee_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `closed_at` | `TIMESTAMPTZ` | Nullable |

Indexes: `INDEX (status, created_at)`, `INDEX (user_id, created_at)`, `INDEX (related_type, related_id)`.

### 13.3 `admin_audit_logs`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `actor_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `action_code` | `TEXT` | NOT NULL, stable code |
| `entity_type` | `TEXT` | NOT NULL |
| `entity_id` | `BIGINT` | Nullable |
| `reason` | `TEXT` | Nullable; required for financial/config actions |
| `before_state` | `JSONB` | Nullable; safe subset only |
| `after_state` | `JSONB` | Nullable; safe subset only |
| `correlation_id` | `UUID` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Indexes: `INDEX (entity_type, entity_id)`, `INDEX (actor_user_id, created_at)`, `INDEX (action_code, created_at)`.

Append-only: reject `UPDATE`/`DELETE` via trigger. Never store secrets, full cheque codes, tokens, or raw payment payloads in `before_state`/`after_state`.

### 13.4 `admin_operations`

Financial admin actions (manual credit/debit, accrual settlement, refund override) require their own stable operation row so the idempotency key survives retries.

| Column | Type | Constraints |
|---|---|---|
| `id` | `UUID` | PK, server-generated |
| `actor_user_id` | `BIGINT` | NOT NULL, FK `users(id)` `ON DELETE RESTRICT` |
| `operation_type` | `TEXT` | NOT NULL; `adjustment`, `referral_settlement`, `stars_refund_override` |
| `target_type` | `TEXT` | NOT NULL |
| `target_id` | `BIGINT` | NOT NULL |
| `amount` | `BIGINT` | NOT NULL, `<> 0` |
| `reason_code` | `TEXT` | NOT NULL |
| `audit_log_id` | `BIGINT` | NOT NULL, UNIQUE, FK `admin_audit_logs(id)` |
| `ledger_transaction_id` | `BIGINT` | Nullable, UNIQUE, FK `ledger_transactions(id)` |
| `status` | `TEXT` | NOT NULL; `pending`, `applied`, `cancelled` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `applied_at` | `TIMESTAMPTZ` | Nullable |

Idempotency key: `admin_adjustment:{admin_operations.id}` for adjustments, or the operation-specific key documented in `ECONOMY.md` 13.1. A retry reuses `id`; the unique `ledger_transaction_id` prevents a second posting.

---

## 14. Platform tables

### 14.1 `settings`

| Column | Type | Constraints |
|---|---|---|
| `key` | `TEXT` | PK, stable dotted key |
| `value` | `JSONB` | NOT NULL |
| `value_type` | `TEXT` | NOT NULL; `int`, `bool`, `string`, `json` |
| `version` | `INTEGER` | NOT NULL, default 1 |
| `updated_by` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Settings are typed and validated by Pydantic. Financial settings are snapshotted on the records they affect; changing a setting never rewrites history.

### 14.2 `setting_history`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `key` | `TEXT` | NOT NULL |
| `version` | `INTEGER` | NOT NULL |
| `value` | `JSONB` | NOT NULL |
| `actor_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `reason` | `TEXT` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

Index: `UNIQUE (key, version)`.

### 14.3 `notification_outbox`

| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGINT` | PK, identity |
| `event_type` | `TEXT` | NOT NULL, stable code |
| `recipient_user_id` | `BIGINT` | Nullable, FK `users(id)` `ON DELETE SET NULL` |
| `telegram_chat_id` | `BIGINT` | Nullable |
| `locale` | `VARCHAR(8)` | NOT NULL; snapshot at event time |
| `template_key` | `TEXT` | NOT NULL; locale catalog key |
| `params` | `JSONB` | NOT NULL, default `'{}'`; no secrets |
| `idempotency_key` | `VARCHAR(160)` | NOT NULL, UNIQUE |
| `status` | `outbox_status` | NOT NULL, default `'pending'` |
| `attempts` | `INTEGER` | NOT NULL, default 0 |
| `next_attempt_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `last_error_code` | `TEXT` | Nullable |
| `locked_until` | `TIMESTAMPTZ` | Nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `sent_at` | `TIMESTAMPTZ` | Nullable |

Indexes: `INDEX (status, next_attempt_at)`, `INDEX (recipient_user_id, created_at)`, `UNIQUE (idempotency_key)`.

Deletion policy: purge `sent` rows after 90 days and `dead` rows after 180 days, subject to operational policy. Never purge unsent financial notifications without an audit decision.

### 14.4 `processed_updates`

| Column | Type | Constraints |
|---|---|---|
| `update_id` | `BIGINT` | Part of PK |
| `source` | `TEXT` | NOT NULL; `telegram`, `webhook`, `integration`; part of PK |
| `status` | `processed_update_status` | NOT NULL, default `'processing'` |
| `received_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `processed_at` | `TIMESTAMPTZ` | Nullable |
| `attempts` | `INTEGER` | NOT NULL, default 0 |
| `last_error_code` | `TEXT` | Nullable |

Primary key: `(source, update_id)`. Index: `INDEX (status, received_at)`.

The composite key prevents a Telegram `update_id` from colliding with an integration/webhook sequence. The table is **delivery-level** dedupe only: it is purged after 30 days and is never referenced by a ledger, settlement, claim, or refund. If Telegram resets the sequence after a long gap, a delivered update may be processed twice, and the domain idempotency key absorbs it. Stale `processing` rows are recoverable after a lease timeout.

### 14.5 `telegram_update_inbox`

Phase 12 critical-update inbox added by migration `f1a2b3c4d5e6`: `bot_id`, `update_id`, `update_type`, `payload` JSONB, `status` (`processing`, `processed`, `failed`), `received_at`, `processed_at`, `error_code`. Primary key `(bot_id, update_id)`, index `(status, received_at)`. The polling runner's first statement in a critical-update transaction is `INSERT ... ON CONFLICT DO NOTHING RETURNING` on this table; the domain transaction and inbox mark commit together, so the offset advances only after commit. It is a pre-lock delivery dedupe gate, never a domain lock.

---

## 15. Deferred tables (not migrated in v1)

Quests/achievements are explicitly a later module. The schema may reserve these shapes, but they must not block launch and must not be created in the v1 migration unless the owner approves.

### 15.1 `quests` (deferred)

`id`, `code`, `name_message_key`, `description_message_key`, `period` (`daily`, `weekly`, `one_time`), `criteria` JSONB, `reward_points`, `is_active`, `starts_at`, `ends_at`, timestamps.

### 15.2 `user_quest_progress` (deferred)

`user_id`, `quest_id`, `period_key`, `progress`, `target`, `status`, `rewarded_transaction_id`, `updated_at`, PK `(user_id, quest_id, period_key)`.

Quest rewards must use the ledger service; no UI-only reward logic.

---

## 16. Financial invariants

### 16.1 Ledger

1. Every transaction's entries sum to exactly zero.
2. Every entry references an existing account and transaction.
3. Entries are immutable.
4. No available/escrow account has a negative balance.
5. The only accounts allowed to be negative are `payment_clearing` (external contra; its negative magnitude reconciles with paid/refunded Stars orders) and `platform_adjustment` (cumulative net of individually audited admin operations, each tied to an `admin_operations` row). No spendable user balance, escrow, marketing budget, referral payable, or platform fee revenue may be negative; `referral_expense` follows its signed convention (`<= 0`).
6. Every completion has exactly one settlement transaction.
7. Every cheque claim has exactly one claim transaction.
8. Every paid Star order has exactly one top-up transaction and at most one refund transaction.

### 16.2 Campaign

Let:

- `F` = total funded amount (sum of funding transactions);
- `C` = current campaign escrow balance;
- `R` = sum of attempt escrow balances for attempts belonging to the campaign;
- `S` = sum of settled gross costs for the campaign;
- `X` = sum of refunds to the owner.

Invariant:

```text
F = C + R + S + X
```

At all times, and `C >= 0`, `R >= 0`.

For auto campaigns use `B0` (initial funded budget), `G` (gross cost per completion), `M = floor(B0 / G)`, `C` (sum of completed counts), and `A` (active reservations); the same invariant holds as `R + E + F + C*G = B0`. Temporary reservation pressure is `C < M and C + A >= M`: the campaign and `AutoCampaign` remain active, the epoch is unchanged, new Starts are rejected temporarily, and posts defer under queue policy until a reservation resolves. Permanent exhaustion is `C >= M`: no new ingestion/task creation, the `AutoCampaign` is deactivated with an epoch bump, completion waits for all active reservations to resolve, and the remainder `B0 mod G` is refunded exactly once. Never infer completion from `R < G` alone. Expiry drains are staged with `pause_detail = expiry_pending` and finalize as `expired`; cancellation drains use `cancellation_requested_at` and finalize as `cancelled`.

The task `completed_count` must equal the number of settled completions for that task, and must never exceed `max_completions`.

### 16.3 Cheque

Let:

- `T` = total cheque amount;
- `E` = current cheque escrow balance;
- `K` = sum of claims;
- `X` = sum of refunds.

Invariant:

```text
T = E + K + X
```

`0 <= activation_count <= activation_limit`; `K = activation_count * amount_per_activation`.

### 16.4 Referral

`referral_rewards.reward_amount` is credited from `marketing_budget` when funded, or accrued to `referral_payable` when the budget is short; the carry numerator remains in `[0, 9999]`. No referral reward is created for top-ups, cheque claims, refunds, admin adjustments, or unsettled attempts.

### 16.5 Stars

For each paid order:

```text
points_amount = stars_amount * points_per_star
```

The top-up transaction credits the user and debits `payment_clearing`. A refund reverses exactly those Points, and only when the user has sufficient available balance; otherwise the order enters `support_review`.

`points_amount` is written once when the order is created and is never recalculated. Settlement validates the Telegram Stars amount/currency/charge and credits this stored value, so changing `points_per_star` affects only new orders. The unique payload is also the durable key for one rendered purchase action, and the refund operation state (`reserved` vs `sent`) records whether an external refund may have been initiated.

---

## 17. Deletion and retention policies

| Table group | Policy |
|---|---|
| `users` | Soft anonymize; never hard-delete with financial/audit records. |
| `user_preferences`, `user_hidden_tasks` | Cascade on hard delete; normally retained with user. |
| `wallet_accounts`, `ledger_transactions`, `ledger_entries` | Never delete; close zero-balance accounts only. |
| `campaigns` | Draft with no activity may be deleted; funded campaigns are cancelled/closed. |
| `campaign_countries` | Cascade with draft campaign. |
| `tasks` | Draft with no activity may be deleted; otherwise archive by status. |
| `task_attempts`, `task_submissions`, `task_completions` | Never delete; purge screenshot payloads after retention, keep financial/metadata. |
| `cheques`, `cheque_claims` | Never delete. |
| `star_packages` | Deactivate; do not delete if referenced. |
| `star_orders`, `payment_events`, `fee_waivers` | Never delete. |
| `referral_rewards`, `referral_carries` | Never delete; carry may be zeroed only by a documented policy. |
| `managed_chats` | Soft remove via `removed_at`. |
| `mandatory_subscription_*` | Configs cascade items; check runs retained. |
| `reports`, `support_tickets` | Retain at least 1 year; resolve/close rather than delete. |
| `admin_audit_logs` | Append-only; retain at least 1 year, longer for financial actions. |
| `settings`, `setting_history` | Never delete history; update with a new version. |
| `notification_outbox` | Purge sent/dead after retention; never purge unsent financial notifications blindly. |
| `processed_updates` | Purge processed rows after 30 days. |

Default screenshot retention: 90 days after final decision, unless an open dispute/support ticket requires it. Default audit retention: 1 year. Default outbox retention: 90 days sent, 180 days dead. These are configurable and must be disclosed in the privacy policy.

---

## 18. Migration order (implemented in `596c41844c6d`)

The initial revision followed this order:

1. Extensions and enum types.
2. `settings`, `setting_history`, `levels`.
3. `users`, `user_preferences`.
4. `wallet_accounts`, `ledger_transactions`, `ledger_entries`, deferred constraint/immutability triggers.
5. `campaigns`, `campaign_funding_operations`, `campaign_refund_operations`, `campaign_countries`, `tasks`.
6. `task_attempts`, `task_submissions`, `task_completions`, `user_hidden_tasks`.
7. `cheques`, `cheque_claims`.
8. `star_packages`, `star_orders`, `star_refund_operations`, `payment_events`, `fee_waivers`.
9. `referral_rewards`, `referral_carries`.
10. `managed_chats`, `mandatory_subscription_configs`, `mandatory_subscription_items`, `mandatory_subscription_check_runs`.
11. `auto_campaigns`, `auto_campaign_posts`.
12. `reports`, `support_tickets`, `admin_audit_logs`, `admin_operations`.
13. `notification_outbox`, `processed_updates`.
14. Seed system wallet accounts, default settings, default levels.

Phase 12 migrations: `f1a2b3c4d5e6` adds `auto_source_connections`, `auto_source_requests`, `auto_source_posts`, `auto_campaigns` source/epoch/capacity extensions, `auto_campaign_work`, `tasks` source snapshot columns, and `telegram_update_inbox`. `a7d3e9b1c2f4` (current head) adds `auto_source_connections.verified_username`, `username_verified_at`, and `username_stale` with the verified-username check constraint and backfills the snapshot from `username`; downgrade drops only those additions.

Migrations must be reversible where safe. Destructive down-migrations for financial tables are not acceptable in production; use forward fixes.

---

## 19. Data model acceptance checklist

- [x] Every canonical core table is represented.
- [x] Separate enums per entity.
- [x] BigInteger Points everywhere.
- [x] Unique Telegram ID, ledger idempotency key, cheque claim, task completion, auto post, charge ID.
- [x] Partial unique active attempt.
- [x] Cross-row ledger sum enforcement strategy.
- [x] Campaign/cheque financial invariants.
- [x] Explicit deletion/retention policies.
- [x] Indexes for catalogue, review, outbox, ledger, and reconciliation queries.
- [x] System accounts and seed data identified.
- [x] SQLAlchemy models and the initial migration (`596c41844c6d`, Phase 2).

---

## 20. Phase 7 additive schema

Phase 7 reuses the existing campaign, task, country, funding-operation, and refund-operation tables. The only schema change is the additive migration `9f2c7a1b4d6e_phase7_campaign_management.py`, which revises `596c41844c6d`.

### 20.1 `campaigns.creation_key`

- Type: `varchar(64)`, nullable.
- Constraint: unique (`uq_campaigns_creation_key`); PostgreSQL permits multiple `NULL` values.
- Purpose: idempotent final wizard confirmation. The bot generates a random key per wizard run; a repeated confirmation with the same key returns the same campaign and never posts a second funding operation.
- A key owned by a different user is rejected as a conflict.

### 20.2 `campaigns.cancellation_requested_at`

- Type: `timestamptz`, nullable.
- Purpose: marks a campaign whose owner requested cancellation. It survives the `draining` phase so the settlement/release path can refund newly unreserved escrow exactly once and close the campaign as `cancelled`.
- It is independent of `pause_detail = 'cancellation_pending'`, which is presentation/diagnostic text.

### 20.3 Reused entities

- `campaigns`: lifecycle, budget, gross cost, capacity, fee snapshot, targeting, locale, instructions, premium flag, retention.
- `tasks`: one manual task per campaign, task type, verifier mode/config, target ids, capacity, status.
- `campaign_countries`: optional targeting rows.
- `campaign_funding_operations`: one confirmed operation per funded campaign, linked to the ledger transaction.
- `campaign_refund_operations`: one or more refund operations, each linked to the ledger transaction.
- `wallet_accounts` / `ledger_transactions` / `ledger_entries`: all money movement.
- `task_attempts` / `task_completions` / `task_submissions`: reservations, settlement, and pending-review statistics.
- `notification_outbox`: activation, pause, resume, and cancellation notifications.

### 20.4 Constraints preserved

- `max_completions = budget_total / gross_cost_per_completion`.
- `fee_rate_bps + performer_share_bps = 10000`.
- `(status = 'draining') = (draining_started_at IS NOT NULL)`.
- `status <> 'draining' OR activated_at IS NOT NULL`.
- `pause_reason IS NULL OR status = 'paused'` on campaigns and tasks.
- One manual task per campaign (`tasks_one_manual_per_campaign`).

---

## 21. Phase 8 cheque workflow — reused schema

### 21.1 Tables and columns

No schema change was needed. Phase 8 uses the existing cheque tables:

- `cheques`: `id`, `creator_id`, `code_hash` (HMAC-SHA256 digest), `code_ciphertext` (AES-256-GCM `nonce || ciphertext`), `code_key_version` (key version for both code fields), `amount_total`, `activation_limit`, `activation_count`, `amount_per_activation`, `status`, `escrow_account_id`, `expires_at`, `created_at`, `cancelled_at`, `cancel_reason_code`.
- `cheque_claims`: `cheque_id`, `user_id`, `amount`, `claim_transaction_id`, `claimed_at`, with unique `(cheque_id, user_id)`.
- `wallet_accounts`: one `cheque_escrow` account per cheque, `owner_type = 'cheque'`, `owner_id = cheque.id`.
- `ledger_transactions` / `ledger_entries`: `cheque_create`, `cheque_claim`, and `cheque_refund` postings.

### 21.2 Invariants preserved

- `amount_total = activation_limit × amount_per_activation`; the total must divide exactly.
- `0 <= activation_count <= activation_limit`.
- `activation_count = count(cheque_claims)` for the cheque.
- The cheque escrow starts at `amount_total` and holds exactly the unclaimed remainder.
- `(cheque_id, user_id)` is unique, so one user gets at most one activation.
- A cancelled or expired cheque has no active escrow and no further claims.
- The creator cannot claim their own cheque.
- Expiry is evaluated with the database clock; the worker and a concurrent claim serialize on the cheque row.

### 21.3 Status and terminal values

`active` and `partially_claimed` are the only claimable statuses. `fully_claimed` is terminal with a zero remainder. `cancelled` and `expired` are terminal and record `cancel_reason_code = 'creator_cancelled'` or `'expired'`. Duplicate cancel/expiry returns the terminal state without a second posting.
