"""initial schema

Revision ID: 596c41844c6d
Revises: 
Create Date: 2026-11-19 13:08:14.636697
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '596c41844c6d'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUM_TYPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("user_role", ("user", "moderator", "admin")),
    ("user_status", ("active", "restricted", "suspended", "anonymized")),
    ("locale_source", ("manual", "telegram", "fallback")),
    ("wallet_owner_type", ("user", "campaign", "attempt", "cheque", "star_order", "system")),
    (
        "wallet_account_type",
        (
            "user_available",
            "campaign_escrow",
            "attempt_escrow",
            "cheque_escrow",
            "refund_escrow",
            "platform_fee_revenue",
            "marketing_budget",
            "referral_payable",
            "referral_expense",
            "platform_adjustment",
            "payment_clearing",
        ),
    ),
    ("wallet_account_status", ("active", "frozen", "closed")),
    ("ledger_transaction_status", ("draft", "posted")),
    (
        "ledger_operation_type",
        (
            "campaign_fund",
            "attempt_reserve",
            "attempt_settle",
            "attempt_release",
            "campaign_refund",
            "cheque_create",
            "cheque_claim",
            "cheque_refund",
            "stars_topup",
            "stars_refund",
            "refund_reserve",
            "refund_release",
            "referral_reward",
            "referral_accrual",
            "referral_settlement",
            "marketing_allocation",
            "admin_adjustment",
            "reversal",
        ),
    ),
    ("campaign_target_type", ("channel", "group", "post", "bot", "web_app")),
    (
        "campaign_status",
        (
            "draft",
            "validating",
            "active",
            "draining",
            "paused",
            "completed",
            "rejected",
            "cancelled",
            "expired",
        ),
    ),
    (
        "pause_reason",
        (
            "owner_paused",
            "bot_lost_admin",
            "target_unavailable",
            "budget_exhausted",
            "policy_review",
            "report_review",
            "admin_paused",
            "cancellation_pending",
        ),
    ),
    (
        "task_type",
        (
            "subscribe_channel",
            "subscribe_group",
            "view_post",
            "reaction",
            "bot_action",
            "web_app",
            "premium_boost",
        ),
    ),
    ("task_source_kind", ("manual", "auto")),
    (
        "task_status",
        ("draft", "active", "paused", "completed", "cancelled", "unavailable", "rejected"),
    ),
    (
        "verifier_mode",
        ("automatic", "timed_confirmation", "manual", "web_app", "integration"),
    ),
    (
        "attempt_status",
        ("started", "waiting", "submitted", "pending_retention", "settled", "failed", "expired", "cancelled"),
    ),
    (
        "submission_status",
        ("pending_review", "approved", "rejected", "needs_resubmission", "escalated", "expired"),
    ),
    ("completion_status", ("settled", "reversed")),
    (
        "cheque_status",
        ("active", "partially_claimed", "fully_claimed", "expired", "cancelled"),
    ),
    (
        "star_order_status",
        (
            "created",
            "invoice_sent",
            "pre_checkout_passed",
            "paid",
            "failed",
            "refund_pending",
            "reconciling",
            "refunded",
            "support_review",
        ),
    ),
    ("referral_reward_status", ("calculated", "accrued", "paid", "reversed")),
    ("waiver_status", ("active", "expired", "revoked")),
    ("report_target_type", ("task", "campaign", "user", "cheque", "message")),
    ("report_status", ("open", "in_review", "escalated", "resolved", "rejected")),
    ("support_status", ("open", "in_progress", "waiting_user", "resolved", "closed")),
    ("auto_post_status", ("discovered", "task_created", "skipped", "failed", "support_review")),
    ("outbox_status", ("pending", "sending", "sent", "failed", "dead")),
    ("processed_update_status", ("processing", "processed", "failed")),
    (
        "managed_chat_access_state",
        ("unknown", "ok", "missing_rights", "chat_not_found", "kicked", "paused"),
    ),
    ("completion_review_result", ("pass", "fail", "inconclusive")),
)


def _create_enum_types() -> None:
    bind = op.get_bind()
    for name, values in ENUM_TYPES:
        postgresql.ENUM(*values, name=name).create(bind, checkfirst=True)


def _drop_enum_types() -> None:
    bind = op.get_bind()
    for name, values in reversed(ENUM_TYPES):
        postgresql.ENUM(*values, name=name).drop(bind, checkfirst=True)


LEDGER_FUNCTIONS = (
    """
CREATE OR REPLACE FUNCTION assert_ledger_transaction_shape() RETURNS trigger AS $$
DECLARE
    v_status ledger_transaction_status;
    v_currency char(3);
    v_count integer;
    v_nonzero integer;
    v_sum bigint;
    v_bad integer;
BEGIN
    SELECT status, currency INTO v_status, v_currency
    FROM ledger_transactions WHERE id = NEW.transaction_id;

    IF v_status IS NULL THEN
        RAISE EXCEPTION 'ledger entry references missing transaction %', NEW.transaction_id
            USING ERRCODE = '23514';
    END IF;

    IF v_status <> 'posted' THEN
        RETURN NULL;
    END IF;

    SELECT count(*), count(*) FILTER (WHERE amount <> 0), coalesce(sum(amount), 0)
    INTO v_count, v_nonzero, v_sum
    FROM ledger_entries WHERE transaction_id = NEW.transaction_id;

    IF v_count < 2 THEN
        RAISE EXCEPTION 'posted ledger transaction % must have at least two entries',
            NEW.transaction_id USING ERRCODE = '23514';
    END IF;
    IF v_nonzero < 2 THEN
        RAISE EXCEPTION 'posted ledger transaction % must have at least two non-zero entries',
            NEW.transaction_id USING ERRCODE = '23514';
    END IF;
    IF v_sum <> 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % does not balance (sum=%)',
            NEW.transaction_id, v_sum USING ERRCODE = '23514';
    END IF;

    SELECT count(*) INTO v_bad
    FROM ledger_entries e
    JOIN wallet_accounts a ON a.id = e.account_id
    WHERE e.transaction_id = NEW.transaction_id AND a.currency <> v_currency;

    IF v_bad > 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % mixes currencies', NEW.transaction_id
            USING ERRCODE = '23514';
    END IF;

    SELECT count(*) INTO v_bad
    FROM ledger_entries e
    JOIN wallet_accounts a ON a.id = e.account_id
    WHERE e.transaction_id = NEW.transaction_id AND a.status <> 'active';

    IF v_bad > 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % uses a non-active account',
            NEW.transaction_id USING ERRCODE = '23514';
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION assert_ledger_transaction_posted_valid() RETURNS trigger AS $$
DECLARE
    v_count integer;
    v_nonzero integer;
    v_sum bigint;
    v_bad integer;
BEGIN
    IF NEW.status <> 'posted' THEN
        RETURN NULL;
    END IF;

    SELECT count(*), count(*) FILTER (WHERE amount <> 0), coalesce(sum(amount), 0)
    INTO v_count, v_nonzero, v_sum
    FROM ledger_entries WHERE transaction_id = NEW.id;

    IF v_count < 2 THEN
        RAISE EXCEPTION 'posted ledger transaction % must have at least two entries', NEW.id
            USING ERRCODE = '23514';
    END IF;
    IF v_nonzero < 2 THEN
        RAISE EXCEPTION 'posted ledger transaction % must have at least two non-zero entries',
            NEW.id USING ERRCODE = '23514';
    END IF;
    IF v_sum <> 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % does not balance (sum=%)', NEW.id, v_sum
            USING ERRCODE = '23514';
    END IF;

    SELECT count(*) INTO v_bad
    FROM ledger_entries e
    JOIN wallet_accounts a ON a.id = e.account_id
    WHERE e.transaction_id = NEW.id AND a.currency <> NEW.currency;

    IF v_bad > 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % mixes currencies', NEW.id
            USING ERRCODE = '23514';
    END IF;

    SELECT count(*) INTO v_bad
    FROM ledger_entries e
    JOIN wallet_accounts a ON a.id = e.account_id
    WHERE e.transaction_id = NEW.id AND a.status <> 'active';

    IF v_bad > 0 THEN
        RAISE EXCEPTION 'posted ledger transaction % uses a non-active account', NEW.id
            USING ERRCODE = '23514';
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION reject_ledger_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'posted ledger rows are immutable' USING ERRCODE = '55000';
END;
$$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION assert_ledger_entry_draft() RETURNS trigger AS $$
DECLARE
    v_status ledger_transaction_status;
BEGIN
    SELECT status INTO v_status FROM ledger_transactions WHERE id = NEW.transaction_id;
    IF v_status IS NULL THEN
        RAISE EXCEPTION 'ledger entry references missing transaction %', NEW.transaction_id
            USING ERRCODE = '23503';
    END IF;
    IF v_status <> 'draft' THEN
        RAISE EXCEPTION 'entries may only be inserted while transaction % is draft',
            NEW.transaction_id USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION reject_append_only_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'append-only table rejects UPDATE and DELETE' USING ERRCODE = '55000';
END;
$$ LANGUAGE plpgsql;
""",
)

LEDGER_TRIGGERS = (
    """
CREATE CONSTRAINT TRIGGER ledger_transaction_shape
AFTER INSERT OR UPDATE ON ledger_entries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION assert_ledger_transaction_shape();
""",
    """
CREATE CONSTRAINT TRIGGER ledger_transaction_posted_valid
AFTER INSERT OR UPDATE ON ledger_transactions
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
WHEN (NEW.status = 'posted')
EXECUTE FUNCTION assert_ledger_transaction_posted_valid();
""",
    """
CREATE TRIGGER ledger_posted_immutable
BEFORE UPDATE OR DELETE ON ledger_transactions
FOR EACH ROW
WHEN (OLD.status = 'posted')
EXECUTE FUNCTION reject_ledger_mutation();
""",
    """
CREATE TRIGGER ledger_entries_immutable
BEFORE UPDATE OR DELETE ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION reject_ledger_mutation();
""",
    """
CREATE TRIGGER ledger_entries_draft_only
BEFORE INSERT ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION assert_ledger_entry_draft();
""",
    """
CREATE TRIGGER admin_audit_logs_append_only
BEFORE UPDATE OR DELETE ON admin_audit_logs
FOR EACH ROW
EXECUTE FUNCTION reject_append_only_mutation();
""",
)

SEED_SQL = (
    """
INSERT INTO levels
    (code, name_message_key, description_message_key, threshold_completed_tasks,
     sort_order, benefits, is_active)
VALUES
    ('starter', 'level.starter.name', 'level.starter.description', 0, 0, '{}'::jsonb, true),
    ('bronze', 'level.bronze.name', 'level.bronze.description', 10, 1, '{}'::jsonb, true),
    ('silver', 'level.silver.name', 'level.silver.description', 50, 2, '{}'::jsonb, true),
    ('gold', 'level.gold.name', 'level.gold.description', 200, 3, '{}'::jsonb, true),
    ('platinum', 'level.platinum.name', 'level.platinum.description', 1000, 4, '{}'::jsonb, true)
ON CONFLICT (code) DO NOTHING;
""",
    """
INSERT INTO wallet_accounts
    (owner_type, owner_id, account_type, currency, balance, status)
VALUES
    ('system', 0, 'platform_fee_revenue', 'PTS', 0, 'active'),
    ('system', 0, 'marketing_budget', 'PTS', 0, 'active'),
    ('system', 0, 'referral_payable', 'PTS', 0, 'active'),
    ('system', 0, 'referral_expense', 'PTS', 0, 'active'),
    ('system', 0, 'platform_adjustment', 'PTS', 0, 'active'),
    ('system', 0, 'payment_clearing', 'PTS', 0, 'active')
ON CONFLICT (owner_type, owner_id, account_type, currency) DO NOTHING;
""",
    """
INSERT INTO settings (key, value, value_type, version)
VALUES
    ('economy.points_per_star', '10'::jsonb, 'int', 1),
    ('economy.platform_fee_bps', '1000'::jsonb, 'int', 1),
    ('economy.min_gross_cost', '1'::jsonb, 'int', 1),
    ('economy.max_gross_cost', '1000'::jsonb, 'int', 1),
    ('economy.max_campaign_budget', '1000000'::jsonb, 'int', 1),
    ('economy.referral_standard_bps', '1000'::jsonb, 'int', 1),
    ('economy.referral_premium_bps', '1000'::jsonb, 'int', 1),
    ('economy.min_cheque', '10'::jsonb, 'int', 1),
    ('economy.waiver_min_stars', '50'::jsonb, 'int', 1),
    ('economy.waiver_hours', '24'::jsonb, 'int', 1),
    ('economy.withdrawals_enabled', 'false'::jsonb, 'bool', 1)
ON CONFLICT (key) DO NOTHING;
""",
)

DROP_LEDGER_TRIGGERS = (
    "DROP TRIGGER IF EXISTS ledger_transaction_shape ON ledger_entries",
    "DROP TRIGGER IF EXISTS ledger_transaction_posted_valid ON ledger_transactions",
    "DROP TRIGGER IF EXISTS ledger_posted_immutable ON ledger_transactions",
    "DROP TRIGGER IF EXISTS ledger_entries_immutable ON ledger_entries",
    "DROP TRIGGER IF EXISTS ledger_entries_draft_only ON ledger_entries",
    "DROP TRIGGER IF EXISTS admin_audit_logs_append_only ON admin_audit_logs",
    "DROP FUNCTION IF EXISTS assert_ledger_transaction_shape()",
    "DROP FUNCTION IF EXISTS assert_ledger_transaction_posted_valid()",
    "DROP FUNCTION IF EXISTS reject_ledger_mutation()",
    "DROP FUNCTION IF EXISTS assert_ledger_entry_draft()",
    "DROP FUNCTION IF EXISTS reject_append_only_mutation()",
)


def _run_all(statements: tuple[str, ...]) -> None:
    for statement in statements:
        op.execute(statement)


def upgrade() -> None:
    _create_enum_types()
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table('levels',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name_message_key', sa.Text(), nullable=False),
    sa.Column('description_message_key', sa.Text(), nullable=False),
    sa.Column('threshold_completed_tasks', sa.Integer(), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.Column('benefits', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('sort_order >= 0', name=op.f('ck_levels_sort_order_non_negative')),
    sa.CheckConstraint('threshold_completed_tasks >= 0', name=op.f('ck_levels_threshold_non_negative')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_levels')),
    sa.UniqueConstraint('code', name=op.f('uq_levels_code')),
    sa.UniqueConstraint('sort_order', name=op.f('uq_levels_sort_order')),
    sa.UniqueConstraint('threshold_completed_tasks', name=op.f('uq_levels_threshold_completed_tasks'))
    )
    op.create_table('processed_updates',
    sa.Column('update_id', sa.BigInteger(), nullable=False),
    sa.Column('source', sa.Text(), nullable=False),
    sa.Column('status', postgresql.ENUM('processing', 'processed', 'failed', name='processed_update_status', create_type=False), server_default=sa.text("'processing'"), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_error_code', sa.Text(), nullable=True),
    sa.CheckConstraint("source IN ('telegram','webhook','integration')", name=op.f('ck_processed_updates_source_valid')),
    sa.PrimaryKeyConstraint('update_id', 'source', name=op.f('pk_processed_updates'))
    )
    op.create_index('ix_processed_updates_status_received', 'processed_updates', ['status', 'received_at'], unique=False)
    op.create_table('star_packages',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('stars_amount', sa.Integer(), nullable=False),
    sa.Column('points_amount', sa.BigInteger(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('points_amount > 0', name=op.f('ck_star_packages_points_positive')),
    sa.CheckConstraint('stars_amount > 0', name=op.f('ck_star_packages_stars_positive')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_star_packages')),
    sa.UniqueConstraint('code', name=op.f('uq_star_packages_code'))
    )
    op.create_table('wallet_accounts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('owner_type', postgresql.ENUM('user', 'campaign', 'attempt', 'cheque', 'star_order', 'system', name='wallet_owner_type', create_type=False), nullable=False),
    sa.Column('owner_id', sa.BigInteger(), nullable=False),
    sa.Column('account_type', postgresql.ENUM('user_available', 'campaign_escrow', 'attempt_escrow', 'cheque_escrow', 'refund_escrow', 'platform_fee_revenue', 'marketing_budget', 'referral_payable', 'referral_expense', 'platform_adjustment', 'payment_clearing', name='wallet_account_type', create_type=False), nullable=False),
    sa.Column('currency', sa.CHAR(length=3), server_default=sa.text("'PTS'"), nullable=False),
    sa.Column('balance', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
    sa.Column('status', postgresql.ENUM('active', 'frozen', 'closed', name='wallet_account_status', create_type=False), server_default=sa.text("'active'"), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("\n    (account_type = 'user_available' AND owner_type = 'user') OR\n    (account_type = 'campaign_escrow' AND owner_type = 'campaign') OR\n    (account_type = 'attempt_escrow' AND owner_type = 'attempt') OR\n    (account_type = 'cheque_escrow' AND owner_type = 'cheque') OR\n    (account_type = 'refund_escrow' AND owner_type = 'star_order') OR\n    (account_type IN ('platform_fee_revenue','marketing_budget',\n                      'referral_payable','referral_expense',\n                      'platform_adjustment','payment_clearing')\n     AND owner_type = 'system')\n", name=op.f('ck_wallet_accounts_owner_type_matches_account_type')),
    sa.CheckConstraint("\n    (account_type IN ('user_available','campaign_escrow','attempt_escrow','cheque_escrow','refund_escrow','platform_fee_revenue','marketing_budget','referral_payable') AND balance >= 0) OR\n    (account_type = 'referral_expense' AND balance <= 0) OR\n    (account_type IN ('payment_clearing','platform_adjustment'))\n", name=op.f('ck_wallet_accounts_signed_balance_rule')),
    sa.CheckConstraint("currency = 'PTS'", name=op.f('ck_wallet_accounts_currency_pts')),
    sa.CheckConstraint('owner_id >= 0', name=op.f('ck_wallet_accounts_owner_id_non_negative')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_wallet_accounts')),
    sa.UniqueConstraint('owner_type', 'owner_id', 'account_type', 'currency', name='uq_wallet_identity')
    )
    op.create_index('ix_wallet_accounts_owner', 'wallet_accounts', ['owner_type', 'owner_id'], unique=False)
    op.create_index('ix_wallet_accounts_type_status', 'wallet_accounts', ['account_type', 'status'], unique=False)
    op.create_table('users',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('telegram_id', sa.BigInteger(), nullable=False),
    sa.Column('username', sa.Text(), nullable=True),
    sa.Column('first_name', sa.Text(), nullable=True),
    sa.Column('last_name', sa.Text(), nullable=True),
    sa.Column('locale', sa.String(length=8), server_default=sa.text("'ru'"), nullable=False),
    sa.Column('locale_source', postgresql.ENUM('manual', 'telegram', 'fallback', name='locale_source', create_type=False), server_default=sa.text("'fallback'"), nullable=False),
    sa.Column('country_code', sa.CHAR(length=2), nullable=True),
    sa.Column('country_selected_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('is_premium', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('premium_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('role', postgresql.ENUM('user', 'moderator', 'admin', name='user_role', create_type=False), server_default=sa.text("'user'"), nullable=False),
    sa.Column('status', postgresql.ENUM('active', 'restricted', 'suspended', 'anonymized', name='user_status', create_type=False), server_default=sa.text("'active'"), nullable=False),
    sa.Column('status_reason_code', sa.Text(), nullable=True),
    sa.Column('status_changed_by', sa.BigInteger(), nullable=True),
    sa.Column('status_changed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('referral_code', sa.String(length=32), nullable=False),
    sa.Column('referred_by_user_id', sa.BigInteger(), nullable=True),
    sa.Column('referral_bound_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('current_level_id', sa.BigInteger(), nullable=True),
    sa.Column('completed_tasks_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('anonymized_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("country_code IS NULL OR country_code ~ '^[A-Z]{2}$'", name=op.f('ck_users_country_code_format')),
    sa.CheckConstraint('completed_tasks_count >= 0', name=op.f('ck_users_completed_tasks_non_negative')),
    sa.CheckConstraint('referred_by_user_id IS NULL OR referred_by_user_id <> id', name=op.f('ck_users_not_self_referred')),
    sa.CheckConstraint('telegram_id > 0', name=op.f('ck_users_telegram_id_positive')),
    sa.ForeignKeyConstraint(['current_level_id'], ['levels.id'], name=op.f('fk_users_current_level_id_levels'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['referred_by_user_id'], ['users.id'], name=op.f('fk_users_referred_by_user_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['status_changed_by'], ['users.id'], name=op.f('fk_users_status_changed_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('referral_code', name=op.f('uq_users_referral_code')),
    sa.UniqueConstraint('telegram_id', name=op.f('uq_users_telegram_id'))
    )
    op.create_index('ix_users_created_at', 'users', ['created_at'], unique=False)
    op.create_index('ix_users_referred_by_user_id', 'users', ['referred_by_user_id'], unique=False)
    op.create_index('ix_users_role', 'users', ['role'], unique=False)
    op.create_index('ix_users_status', 'users', ['status'], unique=False)
    op.create_index('ix_users_username_lower', 'users', [sa.literal_column('lower(username)')], unique=False)
    op.create_table('admin_audit_logs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('actor_user_id', sa.BigInteger(), nullable=True),
    sa.Column('action_code', sa.Text(), nullable=False),
    sa.Column('entity_type', sa.Text(), nullable=False),
    sa.Column('entity_id', sa.BigInteger(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('before_state', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('after_state', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('correlation_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_admin_audit_logs_actor_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_audit_logs'))
    )
    op.create_index('ix_admin_audit_action_created', 'admin_audit_logs', ['action_code', 'created_at'], unique=False)
    op.create_index('ix_admin_audit_actor_created', 'admin_audit_logs', ['actor_user_id', 'created_at'], unique=False)
    op.create_index('ix_admin_audit_entity', 'admin_audit_logs', ['entity_type', 'entity_id'], unique=False)
    op.create_table('campaigns',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('owner_id', sa.BigInteger(), nullable=False),
    sa.Column('title', sa.Text(), nullable=True),
    sa.Column('task_type', postgresql.ENUM('subscribe_channel', 'subscribe_group', 'view_post', 'reaction', 'bot_action', 'web_app', 'premium_boost', name='task_type', create_type=False), nullable=False),
    sa.Column('target_type', postgresql.ENUM('channel', 'group', 'post', 'bot', 'web_app', name='campaign_target_type', create_type=False), nullable=False),
    sa.Column('target_chat_id', sa.BigInteger(), nullable=True),
    sa.Column('target_message_id', sa.BigInteger(), nullable=True),
    sa.Column('target_url', sa.Text(), nullable=True),
    sa.Column('verification_mode', postgresql.ENUM('automatic', 'timed_confirmation', 'manual', 'web_app', 'integration', name='verifier_mode', create_type=False), nullable=False),
    sa.Column('budget_total', sa.BigInteger(), nullable=False),
    sa.Column('gross_cost_per_completion', sa.BigInteger(), nullable=False),
    sa.Column('max_completions', sa.Integer(), nullable=False),
    sa.Column('funding_seq', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('refund_seq', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('fee_rate_bps', sa.Integer(), nullable=False),
    sa.Column('performer_share_bps', sa.Integer(), nullable=False),
    sa.Column('fee_policy_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('content_locale', sa.String(length=8), nullable=False),
    sa.Column('instructions', sa.Text(), nullable=False),
    sa.Column('premium_only', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('retention_days', sa.Integer(), nullable=True),
    sa.Column('auto_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('status', postgresql.ENUM('draft', 'validating', 'active', 'draining', 'paused', 'completed', 'rejected', 'cancelled', 'expired', name='campaign_status', create_type=False), server_default=sa.text("'draft'"), nullable=False),
    sa.Column('pause_reason', postgresql.ENUM('owner_paused', 'bot_lost_admin', 'target_unavailable', 'budget_exhausted', 'policy_review', 'report_review', 'admin_paused', 'cancellation_pending', name='pause_reason', create_type=False), nullable=True),
    sa.Column('pause_detail', sa.Text(), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('activated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('draining_started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'draining') = (draining_started_at IS NOT NULL)", name=op.f('ck_campaigns_draining_flag_matches_status')),
    sa.CheckConstraint("pause_reason IS NULL OR status = 'paused'", name=op.f('ck_campaigns_pause_reason_only_when_paused')),
    sa.CheckConstraint("status <> 'draining' OR activated_at IS NOT NULL", name=op.f('ck_campaigns_draining_requires_activation')),
    sa.CheckConstraint('budget_total > 0', name=op.f('ck_campaigns_budget_positive')),
    sa.CheckConstraint('budget_total >= gross_cost_per_completion', name=op.f('ck_campaigns_budget_covers_one_completion')),
    sa.CheckConstraint('fee_rate_bps + performer_share_bps = 10000', name=op.f('ck_campaigns_rates_partition_10000')),
    sa.CheckConstraint('fee_rate_bps BETWEEN 0 AND 10000', name=op.f('ck_campaigns_fee_rate_range')),
    sa.CheckConstraint('funding_seq >= 0', name=op.f('ck_campaigns_funding_seq_non_negative')),
    sa.CheckConstraint('gross_cost_per_completion > 0', name=op.f('ck_campaigns_gross_cost_positive')),
    sa.CheckConstraint('max_completions = budget_total / gross_cost_per_completion', name=op.f('ck_campaigns_capacity_matches_budget')),
    sa.CheckConstraint('max_completions >= 1', name=op.f('ck_campaigns_max_completions_positive')),
    sa.CheckConstraint('performer_share_bps BETWEEN 0 AND 10000', name=op.f('ck_campaigns_performer_share_range')),
    sa.CheckConstraint('refund_seq >= 0', name=op.f('ck_campaigns_refund_seq_non_negative')),
    sa.CheckConstraint('retention_days IS NULL OR retention_days BETWEEN 1 AND 30', name=op.f('ck_campaigns_retention_days_range')),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_campaigns_owner_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_campaigns'))
    )
    op.create_index('ix_campaigns_owner_status', 'campaigns', ['owner_id', 'status'], unique=False)
    op.create_index('ix_campaigns_status_created', 'campaigns', ['status', 'created_at'], unique=False)
    op.create_index('ix_campaigns_status_expires', 'campaigns', ['status', 'expires_at'], unique=False)
    op.create_index('ix_campaigns_target_chat', 'campaigns', ['target_chat_id'], unique=False)
    op.create_table('cheques',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('creator_id', sa.BigInteger(), nullable=False),
    sa.Column('code_hash', sa.LargeBinary(), nullable=False),
    sa.Column('code_ciphertext', sa.LargeBinary(), nullable=False),
    sa.Column('amount_total', sa.BigInteger(), nullable=False),
    sa.Column('activation_limit', sa.Integer(), nullable=False),
    sa.Column('activation_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('amount_per_activation', sa.BigInteger(), nullable=False),
    sa.Column('status', postgresql.ENUM('active', 'partially_claimed', 'fully_claimed', 'expired', 'cancelled', name='cheque_status', create_type=False), server_default=sa.text("'active'"), nullable=False),
    sa.Column('escrow_account_id', sa.BigInteger(), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancel_reason_code', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('activation_count BETWEEN 0 AND activation_limit', name=op.f('ck_cheques_activation_count_range')),
    sa.CheckConstraint('activation_limit >= 1', name=op.f('ck_cheques_activation_limit_positive')),
    sa.CheckConstraint('amount_per_activation = amount_total / activation_limit', name=op.f('ck_cheques_per_activation_matches_total')),
    sa.CheckConstraint('amount_total % activation_limit = 0', name=op.f('ck_cheques_amount_divisible_by_limit')),
    sa.CheckConstraint('amount_total > 0', name=op.f('ck_cheques_amount_total_positive')),
    sa.CheckConstraint('expires_at > created_at', name=op.f('ck_cheques_expires_after_creation')),
    sa.ForeignKeyConstraint(['creator_id'], ['users.id'], name=op.f('fk_cheques_creator_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['escrow_account_id'], ['wallet_accounts.id'], name=op.f('fk_cheques_escrow_account_id_wallet_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cheques')),
    sa.UniqueConstraint('code_hash', name=op.f('uq_cheques_code_hash')),
    sa.UniqueConstraint('escrow_account_id', name=op.f('uq_cheques_escrow_account_id'))
    )
    op.create_index('ix_cheques_creator_status', 'cheques', ['creator_id', 'status'], unique=False)
    op.create_index('ix_cheques_status_expires', 'cheques', ['status', 'expires_at'], unique=False)
    op.create_table('ledger_transactions',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('operation_type', postgresql.ENUM('campaign_fund', 'attempt_reserve', 'attempt_settle', 'attempt_release', 'campaign_refund', 'cheque_create', 'cheque_claim', 'cheque_refund', 'stars_topup', 'stars_refund', 'refund_reserve', 'refund_release', 'referral_reward', 'referral_accrual', 'referral_settlement', 'marketing_allocation', 'admin_adjustment', 'reversal', name='ledger_operation_type', create_type=False), nullable=False),
    sa.Column('idempotency_key', sa.String(length=160), nullable=False),
    sa.Column('status', postgresql.ENUM('draft', 'posted', name='ledger_transaction_status', create_type=False), server_default=sa.text("'draft'"), nullable=False),
    sa.Column('currency', sa.CHAR(length=3), server_default=sa.text("'PTS'"), nullable=False),
    sa.Column('reference_type', sa.String(length=32), nullable=False),
    sa.Column('reference_id', sa.BigInteger(), nullable=False),
    sa.Column('actor_user_id', sa.BigInteger(), nullable=True),
    sa.Column('description_code', sa.Text(), nullable=False),
    sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('reverses_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(status = 'posted' AND posted_at IS NOT NULL) OR (status = 'draft' AND posted_at IS NULL)", name=op.f('ck_ledger_transactions_posted_at_matches_status')),
    sa.CheckConstraint("currency = 'PTS'", name=op.f('ck_ledger_transactions_currency_pts')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_ledger_transactions_actor_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['reverses_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_ledger_transactions_reverses_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ledger_transactions')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_ledger_transactions_idempotency_key')),
    sa.UniqueConstraint('reverses_transaction_id', name=op.f('uq_ledger_transactions_reverses_transaction_id'))
    )
    op.create_index('ix_ledger_transactions_actor_created', 'ledger_transactions', ['actor_user_id', 'created_at'], unique=False)
    op.create_index('ix_ledger_transactions_operation_created', 'ledger_transactions', ['operation_type', 'created_at'], unique=False)
    op.create_index('ix_ledger_transactions_reference', 'ledger_transactions', ['reference_type', 'reference_id'], unique=False)
    op.create_index('ix_ledger_transactions_status_created', 'ledger_transactions', ['status', 'created_at'], unique=False)
    op.create_table('managed_chats',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('owner_id', sa.BigInteger(), nullable=False),
    sa.Column('telegram_chat_id', sa.BigInteger(), nullable=False),
    sa.Column('chat_type', sa.Text(), nullable=False),
    sa.Column('title', sa.Text(), nullable=True),
    sa.Column('username', sa.Text(), nullable=True),
    sa.Column('invite_link_ciphertext', sa.LargeBinary(), nullable=True),
    sa.Column('invite_link_fingerprint', sa.LargeBinary(), nullable=True),
    sa.Column('invite_link_updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('bot_member_status', sa.Text(), server_default=sa.text("'unknown'"), nullable=False),
    sa.Column('can_check_members', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('access_state', postgresql.ENUM('unknown', 'ok', 'missing_rights', 'chat_not_found', 'kicked', 'paused', name='managed_chat_access_state', create_type=False), server_default=sa.text("'unknown'"), nullable=False),
    sa.Column('last_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("chat_type IN ('channel','group','supergroup')", name=op.f('ck_managed_chats_chat_type_valid')),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_managed_chats_owner_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_managed_chats')),
    sa.UniqueConstraint('owner_id', 'telegram_chat_id', name='uq_managed_chat_owner_chat')
    )
    op.create_index('ix_managed_chats_owner_access', 'managed_chats', ['owner_id', 'access_state'], unique=False)
    op.create_index('ix_managed_chats_telegram_chat', 'managed_chats', ['telegram_chat_id'], unique=False)
    op.create_table('mandatory_subscription_configs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('owner_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_mandatory_subscription_configs_owner_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mandatory_subscription_configs')),
    sa.UniqueConstraint('owner_id', 'name', name='uq_subscription_config_owner_name')
    )
    op.create_table('notification_outbox',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('event_type', sa.Text(), nullable=False),
    sa.Column('recipient_user_id', sa.BigInteger(), nullable=True),
    sa.Column('telegram_chat_id', sa.BigInteger(), nullable=True),
    sa.Column('locale', sa.String(length=8), nullable=False),
    sa.Column('template_key', sa.Text(), nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('idempotency_key', sa.String(length=160), nullable=False),
    sa.Column('status', postgresql.ENUM('pending', 'sending', 'sent', 'failed', 'dead', name='outbox_status', create_type=False), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_error_code', sa.Text(), nullable=True),
    sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['recipient_user_id'], ['users.id'], name=op.f('fk_notification_outbox_recipient_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_notification_outbox')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_notification_outbox_idempotency_key'))
    )
    op.create_index('ix_notification_outbox_recipient_created', 'notification_outbox', ['recipient_user_id', 'created_at'], unique=False)
    op.create_index('ix_notification_outbox_status_next', 'notification_outbox', ['status', 'next_attempt_at'], unique=False)
    op.create_table('referral_carries',
    sa.Column('referrer_id', sa.BigInteger(), nullable=False),
    sa.Column('rate_bps', sa.Integer(), nullable=False),
    sa.Column('numerator', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('denominator', sa.Integer(), server_default=sa.text('10000'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('denominator > 0', name=op.f('ck_referral_carries_denominator_positive')),
    sa.CheckConstraint('numerator >= 0 AND numerator < denominator', name=op.f('ck_referral_carries_numerator_range')),
    sa.CheckConstraint('rate_bps BETWEEN 0 AND 10000', name=op.f('ck_referral_carries_rate_range')),
    sa.ForeignKeyConstraint(['referrer_id'], ['users.id'], name=op.f('fk_referral_carries_referrer_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('referrer_id', 'rate_bps', name=op.f('pk_referral_carries'))
    )
    op.create_table('reports',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('reporter_id', sa.BigInteger(), nullable=False),
    sa.Column('target_type', postgresql.ENUM('task', 'campaign', 'user', 'cheque', 'message', name='report_target_type', create_type=False), nullable=False),
    sa.Column('target_id', sa.BigInteger(), nullable=False),
    sa.Column('reason_code', sa.Text(), nullable=False),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('status', postgresql.ENUM('open', 'in_review', 'escalated', 'resolved', 'rejected', name='report_status', create_type=False), server_default=sa.text("'open'"), nullable=False),
    sa.Column('assignee_id', sa.BigInteger(), nullable=True),
    sa.Column('decision_code', sa.Text(), nullable=True),
    sa.Column('decision_note', sa.Text(), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['assignee_id'], ['users.id'], name=op.f('fk_reports_assignee_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['reporter_id'], ['users.id'], name=op.f('fk_reports_reporter_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reports'))
    )
    op.create_index('ix_reports_reporter', 'reports', ['reporter_id'], unique=False)
    op.create_index('ix_reports_status_created', 'reports', ['status', 'created_at'], unique=False)
    op.create_index('ix_reports_target', 'reports', ['target_type', 'target_id'], unique=False)
    op.create_table('setting_history',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('key', sa.Text(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('value', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('actor_user_id', sa.BigInteger(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('version >= 1', name=op.f('ck_setting_history_version_positive')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_setting_history_actor_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_setting_history')),
    sa.UniqueConstraint('key', 'version', name='uq_setting_history_version')
    )
    op.create_table('settings',
    sa.Column('key', sa.Text(), nullable=False),
    sa.Column('value', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('value_type', sa.Text(), nullable=False),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('updated_by', sa.BigInteger(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("value_type IN ('int','bool','string','json')", name=op.f('ck_settings_value_type_valid')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_settings_version_positive')),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_settings_updated_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('key', name=op.f('pk_settings'))
    )
    op.create_table('support_tickets',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('category', sa.Text(), nullable=False),
    sa.Column('subject', sa.Text(), nullable=False),
    sa.Column('status', postgresql.ENUM('open', 'in_progress', 'waiting_user', 'resolved', 'closed', name='support_status', create_type=False), server_default=sa.text("'open'"), nullable=False),
    sa.Column('related_type', sa.Text(), nullable=True),
    sa.Column('related_id', sa.BigInteger(), nullable=True),
    sa.Column('assignee_id', sa.BigInteger(), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['assignee_id'], ['users.id'], name=op.f('fk_support_tickets_assignee_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_support_tickets_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_support_tickets'))
    )
    op.create_index('ix_support_tickets_related', 'support_tickets', ['related_type', 'related_id'], unique=False)
    op.create_index('ix_support_tickets_status_created', 'support_tickets', ['status', 'created_at'], unique=False)
    op.create_index('ix_support_tickets_user_created', 'support_tickets', ['user_id', 'created_at'], unique=False)
    op.create_table('user_preferences',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('notify_task_updates', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('notify_reviews', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('notify_payments', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('notify_marketing', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('hide_premium_only', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('preferred_page_size', sa.SmallInteger(), server_default=sa.text('10'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('preferred_page_size BETWEEN 1 AND 50', name=op.f('ck_user_preferences_page_size_range')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_preferences_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_user_preferences'))
    )
    op.create_table('admin_operations',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('actor_user_id', sa.BigInteger(), nullable=False),
    sa.Column('operation_type', sa.Text(), nullable=False),
    sa.Column('target_type', sa.Text(), nullable=False),
    sa.Column('target_id', sa.BigInteger(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('reason_code', sa.Text(), nullable=False),
    sa.Column('audit_log_id', sa.BigInteger(), nullable=False),
    sa.Column('ledger_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('applied_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("operation_type IN ('adjustment','referral_settlement','stars_refund_override')", name=op.f('ck_admin_operations_operation_type_valid')),
    sa.CheckConstraint("status IN ('pending','applied','cancelled')", name=op.f('ck_admin_operations_status_valid')),
    sa.CheckConstraint('amount <> 0', name=op.f('ck_admin_operations_amount_non_zero')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_admin_operations_actor_user_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['audit_log_id'], ['admin_audit_logs.id'], name=op.f('fk_admin_operations_audit_log_id_admin_audit_logs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ledger_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_admin_operations_ledger_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_operations')),
    sa.UniqueConstraint('audit_log_id', name=op.f('uq_admin_operations_audit_log_id')),
    sa.UniqueConstraint('ledger_transaction_id', name=op.f('uq_admin_operations_ledger_transaction_id'))
    )
    op.create_table('auto_campaigns',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('source_chat_id', sa.BigInteger(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_auto_campaigns_campaign_id_campaigns'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_auto_campaigns')),
    sa.UniqueConstraint('campaign_id', name=op.f('uq_auto_campaigns_campaign_id'))
    )
    op.create_index('ix_auto_campaigns_source_active', 'auto_campaigns', ['source_chat_id', 'is_active'], unique=False)
    op.create_table('campaign_countries',
    sa.Column('campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('country_code', sa.CHAR(length=2), nullable=False),
    sa.CheckConstraint("country_code ~ '^[A-Z]{2}$'", name=op.f('ck_campaign_countries_country_code_format')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_campaign_countries_campaign_id_campaigns'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('campaign_id', 'country_code', name=op.f('pk_campaign_countries'))
    )
    op.create_index('ix_campaign_countries_country_campaign', 'campaign_countries', ['country_code', 'campaign_id'], unique=False)
    op.create_table('campaign_funding_operations',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('ledger_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('created_by', sa.BigInteger(), nullable=False),
    sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending','confirmed','cancelled')", name=op.f('ck_campaign_funding_operations_status_valid')),
    sa.CheckConstraint('amount > 0', name=op.f('ck_campaign_funding_operations_amount_positive')),
    sa.CheckConstraint('seq > 0', name=op.f('ck_campaign_funding_operations_seq_positive')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_campaign_funding_operations_campaign_id_campaigns'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_campaign_funding_operations_created_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ledger_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_campaign_funding_operations_ledger_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_campaign_funding_operations')),
    sa.UniqueConstraint('campaign_id', 'seq', name='uq_funding_campaign_seq'),
    sa.UniqueConstraint('ledger_transaction_id', name=op.f('uq_campaign_funding_operations_ledger_transaction_id'))
    )
    op.create_index('ix_funding_operations_campaign_status', 'campaign_funding_operations', ['campaign_id', 'status'], unique=False)
    op.create_table('campaign_refund_operations',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('reason_code', sa.Text(), nullable=False),
    sa.Column('ledger_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('created_by', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount > 0', name=op.f('ck_campaign_refund_operations_amount_positive')),
    sa.CheckConstraint('seq > 0', name=op.f('ck_campaign_refund_operations_seq_positive')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_campaign_refund_operations_campaign_id_campaigns'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_campaign_refund_operations_created_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ledger_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_campaign_refund_operations_ledger_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_campaign_refund_operations')),
    sa.UniqueConstraint('campaign_id', 'seq', name='uq_refund_campaign_seq'),
    sa.UniqueConstraint('ledger_transaction_id', name=op.f('uq_campaign_refund_operations_ledger_transaction_id'))
    )
    op.create_table('cheque_claims',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('cheque_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('claim_transaction_id', sa.BigInteger(), nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount > 0', name=op.f('ck_cheque_claims_amount_positive')),
    sa.ForeignKeyConstraint(['cheque_id'], ['cheques.id'], name=op.f('fk_cheque_claims_cheque_id_cheques'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['claim_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_cheque_claims_claim_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_cheque_claims_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cheque_claims')),
    sa.UniqueConstraint('cheque_id', 'user_id', name='uq_cheque_claim_user'),
    sa.UniqueConstraint('claim_transaction_id', name=op.f('uq_cheque_claims_claim_transaction_id'))
    )
    op.create_index('ix_cheque_claims_cheque', 'cheque_claims', ['cheque_id'], unique=False)
    op.create_index('ix_cheque_claims_user_claimed', 'cheque_claims', ['user_id', 'claimed_at'], unique=False)
    op.create_table('ledger_entries',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('transaction_id', sa.BigInteger(), nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('balance_after', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount <> 0', name=op.f('ck_ledger_entries_amount_non_zero')),
    sa.ForeignKeyConstraint(['account_id'], ['wallet_accounts.id'], name=op.f('fk_ledger_entries_account_id_wallet_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['transaction_id'], ['ledger_transactions.id'], name=op.f('fk_ledger_entries_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ledger_entries')),
    sa.UniqueConstraint('transaction_id', 'account_id', name='uq_ledger_entry_account')
    )
    op.create_index('ix_ledger_entries_account_created', 'ledger_entries', ['account_id', 'created_at'], unique=False)
    op.create_index('ix_ledger_entries_transaction', 'ledger_entries', ['transaction_id'], unique=False)
    op.create_table('mandatory_subscription_check_runs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('config_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('result', sa.Text(), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('checked_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("result IN ('pass','fail','partial','error')", name=op.f('ck_mandatory_subscription_check_runs_result_valid')),
    sa.ForeignKeyConstraint(['config_id'], ['mandatory_subscription_configs.id'], name=op.f('fk_mandatory_subscription_check_runs_config_id_mandatory_subscription_configs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_mandatory_subscription_check_runs_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mandatory_subscription_check_runs'))
    )
    op.create_index('ix_subscription_runs_config_checked', 'mandatory_subscription_check_runs', ['config_id', 'checked_at'], unique=False)
    op.create_index('ix_subscription_runs_user_checked', 'mandatory_subscription_check_runs', ['user_id', 'checked_at'], unique=False)
    op.create_table('mandatory_subscription_items',
    sa.Column('config_id', sa.BigInteger(), nullable=False),
    sa.Column('managed_chat_id', sa.BigInteger(), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.Column('is_required', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.CheckConstraint('sort_order >= 0', name=op.f('ck_mandatory_subscription_items_sort_order_non_negative')),
    sa.ForeignKeyConstraint(['config_id'], ['mandatory_subscription_configs.id'], name=op.f('fk_mandatory_subscription_items_config_id_mandatory_subscription_configs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['managed_chat_id'], ['managed_chats.id'], name=op.f('fk_mandatory_subscription_items_managed_chat_id_managed_chats'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('config_id', 'managed_chat_id', name=op.f('pk_mandatory_subscription_items')),
    sa.UniqueConstraint('config_id', 'sort_order', name='uq_subscription_item_order')
    )
    op.create_table('star_orders',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('package_id', sa.BigInteger(), nullable=True),
    sa.Column('payload', sa.String(length=128), nullable=False),
    sa.Column('stars_amount', sa.Integer(), nullable=False),
    sa.Column('points_amount', sa.BigInteger(), nullable=False),
    sa.Column('status', postgresql.ENUM('created', 'invoice_sent', 'pre_checkout_passed', 'paid', 'failed', 'refund_pending', 'reconciling', 'refunded', 'support_review', name='star_order_status', create_type=False), server_default=sa.text("'created'"), nullable=False),
    sa.Column('telegram_payment_charge_id', sa.Text(), nullable=True),
    sa.Column('provider_payment_charge_id', sa.Text(), nullable=True),
    sa.Column('invoice_message_id', sa.BigInteger(), nullable=True),
    sa.Column('pre_checkout_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('refunded_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('refund_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('refund_reason_code', sa.Text(), nullable=True),
    sa.Column('refund_reserved_points', sa.BigInteger(), nullable=True),
    sa.Column('refund_escrow_account_id', sa.BigInteger(), nullable=True),
    sa.Column('reconciling_since', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_refund_error_code', sa.Text(), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'reconciling') = (reconciling_since IS NOT NULL)", name=op.f('ck_star_orders_reconciling_time_matches_status')),
    sa.CheckConstraint("(status IN ('refund_pending','reconciling')) = (refund_reserved_points IS NOT NULL)", name=op.f('ck_star_orders_reservation_matches_status')),
    sa.CheckConstraint('expires_at > created_at', name=op.f('ck_star_orders_expires_after_creation')),
    sa.CheckConstraint('points_amount > 0', name=op.f('ck_star_orders_points_positive')),
    sa.CheckConstraint('refund_reserved_points IS NULL OR refund_reserved_points <= points_amount', name=op.f('ck_star_orders_refund_reserved_within_order')),
    sa.CheckConstraint('refund_reserved_points IS NULL OR refund_reserved_points >= 0', name=op.f('ck_star_orders_refund_reserved_non_negative')),
    sa.CheckConstraint('stars_amount > 0', name=op.f('ck_star_orders_stars_positive')),
    sa.ForeignKeyConstraint(['package_id'], ['star_packages.id'], name=op.f('fk_star_orders_package_id_star_packages'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['refund_escrow_account_id'], ['wallet_accounts.id'], name=op.f('fk_star_orders_refund_escrow_account_id_wallet_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['refund_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_star_orders_refund_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_star_orders_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_star_orders')),
    sa.UniqueConstraint('payload', name=op.f('uq_star_orders_payload')),
    sa.UniqueConstraint('refund_escrow_account_id', name=op.f('uq_star_orders_refund_escrow_account_id')),
    sa.UniqueConstraint('refund_transaction_id', name=op.f('uq_star_orders_refund_transaction_id'))
    )
    op.create_index('ix_star_orders_status_expires', 'star_orders', ['status', 'expires_at'], unique=False)
    op.create_index('ix_star_orders_status_reconciling', 'star_orders', ['status', 'reconciling_since'], unique=False)
    op.create_index('ix_star_orders_user_status_created', 'star_orders', ['user_id', 'status', 'created_at'], unique=False)
    op.create_index('star_orders_charge_unique', 'star_orders', ['telegram_payment_charge_id'], unique=True, postgresql_where=sa.text('telegram_payment_charge_id IS NOT NULL'))
    op.create_table('tasks',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('source_kind', postgresql.ENUM('manual', 'auto', name='task_source_kind', create_type=False), server_default=sa.text("'manual'"), nullable=False),
    sa.Column('task_type', postgresql.ENUM('subscribe_channel', 'subscribe_group', 'view_post', 'reaction', 'bot_action', 'web_app', 'premium_boost', name='task_type', create_type=False), nullable=False),
    sa.Column('target_chat_id', sa.BigInteger(), nullable=True),
    sa.Column('target_message_id', sa.BigInteger(), nullable=True),
    sa.Column('target_bot_username', sa.Text(), nullable=True),
    sa.Column('web_app_url', sa.Text(), nullable=True),
    sa.Column('verifier_mode', postgresql.ENUM('automatic', 'timed_confirmation', 'manual', 'web_app', 'integration', name='verifier_mode', create_type=False), nullable=False),
    sa.Column('instructions', sa.Text(), nullable=False),
    sa.Column('content_locale', sa.String(length=8), nullable=False),
    sa.Column('verifier_config', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('retention_days', sa.Integer(), nullable=True),
    sa.Column('max_completions', sa.Integer(), nullable=False),
    sa.Column('completed_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('status', postgresql.ENUM('draft', 'active', 'paused', 'completed', 'cancelled', 'unavailable', 'rejected', name='task_status', create_type=False), server_default=sa.text("'draft'"), nullable=False),
    sa.Column('pause_reason', postgresql.ENUM('owner_paused', 'bot_lost_admin', 'target_unavailable', 'budget_exhausted', 'policy_review', 'report_review', 'admin_paused', 'cancellation_pending', name='pause_reason', create_type=False), nullable=True),
    sa.Column('pause_detail', sa.Text(), nullable=True),
    sa.Column('activated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("pause_reason IS NULL OR status = 'paused'", name=op.f('ck_tasks_pause_reason_only_when_paused')),
    sa.CheckConstraint('completed_count BETWEEN 0 AND max_completions', name=op.f('ck_tasks_count_in_range')),
    sa.CheckConstraint('max_completions >= 1', name=op.f('ck_tasks_max_completions_positive')),
    sa.CheckConstraint('retention_days IS NULL OR retention_days BETWEEN 1 AND 30', name=op.f('ck_tasks_retention_days_range')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_tasks_campaign_id_campaigns'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tasks'))
    )
    op.create_index('ix_tasks_campaign_status', 'tasks', ['campaign_id', 'status'], unique=False)
    op.create_index('ix_tasks_status_type_created', 'tasks', ['status', 'task_type', 'created_at'], unique=False)
    op.create_index('ix_tasks_target', 'tasks', ['target_chat_id', 'target_message_id'], unique=False)
    op.create_index('tasks_one_manual_per_campaign', 'tasks', ['campaign_id'], unique=True, postgresql_where=sa.text("source_kind = 'manual'"))
    op.create_table('auto_campaign_posts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('auto_campaign_id', sa.BigInteger(), nullable=False),
    sa.Column('task_id', sa.BigInteger(), nullable=True),
    sa.Column('telegram_chat_id', sa.BigInteger(), nullable=False),
    sa.Column('source_message_id', sa.BigInteger(), nullable=False),
    sa.Column('status', postgresql.ENUM('discovered', 'task_created', 'skipped', 'failed', 'support_review', name='auto_post_status', create_type=False), server_default=sa.text("'discovered'"), nullable=False),
    sa.Column('skip_reason_code', sa.Text(), nullable=True),
    sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['auto_campaign_id'], ['auto_campaigns.id'], name=op.f('fk_auto_campaign_posts_auto_campaign_id_auto_campaigns'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_auto_campaign_posts_task_id_tasks'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_auto_campaign_posts')),
    sa.UniqueConstraint('task_id', name=op.f('uq_auto_campaign_posts_task_id')),
    sa.UniqueConstraint('telegram_chat_id', 'source_message_id', name='uq_auto_post_source')
    )
    op.create_index('ix_auto_posts_campaign_status', 'auto_campaign_posts', ['auto_campaign_id', 'status'], unique=False)
    op.create_index('ix_auto_posts_status_created', 'auto_campaign_posts', ['status', 'created_at'], unique=False)
    op.create_table('fee_waivers',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('source_order_id', sa.BigInteger(), nullable=False),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', postgresql.ENUM('active', 'expired', 'revoked', name='waiver_status', create_type=False), server_default=sa.text("'active'"), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoke_reason_code', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('ends_at > starts_at', name=op.f('ck_fee_waivers_window_positive')),
    sa.ForeignKeyConstraint(['source_order_id'], ['star_orders.id'], name=op.f('fk_fee_waivers_source_order_id_star_orders'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_fee_waivers_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fee_waivers')),
    sa.UniqueConstraint('source_order_id', name=op.f('uq_fee_waivers_source_order_id'))
    )
    op.create_index('ix_fee_waivers_user_status_ends', 'fee_waivers', ['user_id', 'status', 'ends_at'], unique=False)
    op.create_table('payment_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('order_id', sa.BigInteger(), nullable=True),
    sa.Column('update_id', sa.BigInteger(), nullable=False),
    sa.Column('event_type', sa.Text(), nullable=False),
    sa.Column('charge_id', sa.Text(), nullable=True),
    sa.Column('safe_payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("event_type IN ('pre_checkout','successful_payment','refund','chargeback')", name=op.f('ck_payment_events_event_type_valid')),
    sa.ForeignKeyConstraint(['order_id'], ['star_orders.id'], name=op.f('fk_payment_events_order_id_star_orders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_events'))
    )
    op.create_index('ix_payment_events_created', 'payment_events', ['created_at'], unique=False)
    op.create_index('ix_payment_events_order_type', 'payment_events', ['order_id', 'event_type'], unique=False)
    op.create_index('ix_payment_events_update', 'payment_events', ['update_id'], unique=False)
    op.create_index('payment_events_success_charge_unique', 'payment_events', ['charge_id'], unique=True, postgresql_where=sa.text("event_type = 'successful_payment' AND charge_id IS NOT NULL"))
    op.create_table('star_refund_operations',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('order_id', sa.BigInteger(), nullable=False),
    sa.Column('offered_by', sa.BigInteger(), nullable=False),
    sa.Column('reason_code', sa.Text(), nullable=False),
    sa.Column('state', sa.Text(), nullable=False),
    sa.Column('reserved_points', sa.BigInteger(), nullable=False),
    sa.Column('telegram_charge_id', sa.Text(), nullable=False),
    sa.Column('telegram_response_code', sa.Text(), nullable=True),
    sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_attempt_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("state IN ('reserved','sent','confirmed','rejected','unknown','settled')", name=op.f('ck_star_refund_operations_state_valid')),
    sa.CheckConstraint('reserved_points > 0', name=op.f('ck_star_refund_operations_reserved_points_positive')),
    sa.ForeignKeyConstraint(['offered_by'], ['users.id'], name=op.f('fk_star_refund_operations_offered_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['order_id'], ['star_orders.id'], name=op.f('fk_star_refund_operations_order_id_star_orders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_star_refund_operations'))
    )
    op.create_index('ix_star_refund_operations_state_updated', 'star_refund_operations', ['state', 'updated_at'], unique=False)
    op.create_index('star_refund_operations_one_open', 'star_refund_operations', ['order_id'], unique=True, postgresql_where=sa.text("state IN ('reserved','sent','unknown')"))
    op.create_table('task_attempts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('task_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('nonce', sa.UUID(), nullable=False),
    sa.Column('status', postgresql.ENUM('started', 'waiting', 'submitted', 'pending_retention', 'settled', 'failed', 'expired', 'cancelled', name='attempt_status', create_type=False), server_default=sa.text("'started'"), nullable=False),
    sa.Column('reserved_amount', sa.BigInteger(), nullable=False),
    sa.Column('fee_rate_bps', sa.Integer(), nullable=False),
    sa.Column('performer_share_bps', sa.Integer(), nullable=False),
    sa.Column('fee_policy_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('escrow_account_id', sa.BigInteger(), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('confirm_after', sa.DateTime(timezone=True), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('retention_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('settled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('verifier_payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('failure_code', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('confirm_after IS NULL OR confirm_after >= started_at', name=op.f('ck_task_attempts_confirm_after_not_before_start')),
    sa.CheckConstraint('expires_at > started_at', name=op.f('ck_task_attempts_expires_after_start')),
    sa.CheckConstraint('fee_rate_bps + performer_share_bps = 10000', name=op.f('ck_task_attempts_rates_partition_10000')),
    sa.CheckConstraint('fee_rate_bps BETWEEN 0 AND 10000', name=op.f('ck_task_attempts_fee_rate_range')),
    sa.CheckConstraint('performer_share_bps BETWEEN 0 AND 10000', name=op.f('ck_task_attempts_performer_share_range')),
    sa.CheckConstraint('reserved_amount > 0', name=op.f('ck_task_attempts_reserved_amount_positive')),
    sa.CheckConstraint('retention_until IS NULL OR retention_until > started_at', name=op.f('ck_task_attempts_retention_after_start')),
    sa.ForeignKeyConstraint(['escrow_account_id'], ['wallet_accounts.id'], name=op.f('fk_task_attempts_escrow_account_id_wallet_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_task_attempts_task_id_tasks'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_task_attempts_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_task_attempts')),
    sa.UniqueConstraint('escrow_account_id', name=op.f('uq_task_attempts_escrow_account_id')),
    sa.UniqueConstraint('nonce', name=op.f('uq_task_attempts_nonce'))
    )
    op.create_index('ix_task_attempts_status_expires', 'task_attempts', ['status', 'expires_at'], unique=False)
    op.create_index('ix_task_attempts_status_retention', 'task_attempts', ['status', 'retention_until'], unique=False)
    op.create_index('ix_task_attempts_task_status', 'task_attempts', ['task_id', 'status'], unique=False)
    op.create_index('ix_task_attempts_user_status_created', 'task_attempts', ['user_id', 'status', 'created_at'], unique=False)
    op.create_index('task_attempts_one_active', 'task_attempts', ['task_id', 'user_id'], unique=True, postgresql_where=sa.text("status IN ('started','waiting','submitted','pending_retention')"))
    op.create_table('user_hidden_tasks',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('task_id', sa.BigInteger(), nullable=False),
    sa.Column('hidden_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_user_hidden_tasks_task_id_tasks'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_hidden_tasks_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'task_id', name=op.f('pk_user_hidden_tasks'))
    )
    op.create_table('task_submissions',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('attempt_id', sa.BigInteger(), nullable=False),
    sa.Column('task_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('sequence_no', sa.Integer(), nullable=False),
    sa.Column('media_type', sa.Text(), nullable=False),
    sa.Column('telegram_file_id', sa.Text(), nullable=False),
    sa.Column('telegram_file_unique_id', sa.Text(), nullable=False),
    sa.Column('caption', sa.Text(), nullable=True),
    sa.Column('review_status', postgresql.ENUM('pending_review', 'approved', 'rejected', 'needs_resubmission', 'escalated', 'expired', name='submission_status', create_type=False), server_default=sa.text("'pending_review'"), nullable=False),
    sa.Column('reviewer_user_id', sa.BigInteger(), nullable=True),
    sa.Column('decision_reason_code', sa.Text(), nullable=True),
    sa.Column('decision_note', sa.Text(), nullable=True),
    sa.Column('submitted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('sequence_no > 0', name=op.f('ck_task_submissions_sequence_positive')),
    sa.ForeignKeyConstraint(['attempt_id'], ['task_attempts.id'], name=op.f('fk_task_submissions_attempt_id_task_attempts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reviewer_user_id'], ['users.id'], name=op.f('fk_task_submissions_reviewer_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_task_submissions_task_id_tasks'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_task_submissions_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_task_submissions')),
    sa.UniqueConstraint('attempt_id', 'sequence_no', name='uq_submission_attempt_sequence')
    )
    op.create_index('ix_task_submissions_file_unique', 'task_submissions', ['telegram_file_unique_id'], unique=False)
    op.create_index('ix_task_submissions_review_submitted', 'task_submissions', ['review_status', 'submitted_at'], unique=False)
    op.create_index('ix_task_submissions_task_user', 'task_submissions', ['task_id', 'user_id'], unique=False)
    op.create_table('task_completions',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('task_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('attempt_id', sa.BigInteger(), nullable=False),
    sa.Column('submission_id', sa.BigInteger(), nullable=True),
    sa.Column('verifier_type', postgresql.ENUM('subscribe_channel', 'subscribe_group', 'view_post', 'reaction', 'bot_action', 'web_app', 'premium_boost', name='task_type', create_type=False), nullable=False),
    sa.Column('verifier_result', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('gross_cost', sa.BigInteger(), nullable=False),
    sa.Column('performer_reward', sa.BigInteger(), nullable=False),
    sa.Column('platform_fee', sa.BigInteger(), nullable=False),
    sa.Column('fee_rate_bps', sa.Integer(), nullable=False),
    sa.Column('fee_waiver_id', sa.BigInteger(), nullable=True),
    sa.Column('settlement_transaction_id', sa.BigInteger(), nullable=False),
    sa.Column('status', postgresql.ENUM('settled', 'reversed', name='completion_status', create_type=False), server_default=sa.text("'settled'"), nullable=False),
    sa.Column('settled_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reversal_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('reversal_reason_code', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'reversed') = (reversal_transaction_id IS NOT NULL)", name=op.f('ck_task_completions_reversal_transaction_matches_status')),
    sa.CheckConstraint("(status = 'reversed') = (reversed_at IS NOT NULL)", name=op.f('ck_task_completions_reversed_at_matches_status')),
    sa.CheckConstraint('fee_rate_bps BETWEEN 0 AND 10000', name=op.f('ck_task_completions_fee_rate_range')),
    sa.CheckConstraint('gross_cost > 0', name=op.f('ck_task_completions_gross_cost_positive')),
    sa.CheckConstraint('performer_reward + platform_fee = gross_cost', name=op.f('ck_task_completions_split_matches_gross')),
    sa.CheckConstraint('performer_reward >= 0', name=op.f('ck_task_completions_performer_reward_non_negative')),
    sa.CheckConstraint('platform_fee >= 0', name=op.f('ck_task_completions_platform_fee_non_negative')),
    sa.ForeignKeyConstraint(['attempt_id'], ['task_attempts.id'], name=op.f('fk_task_completions_attempt_id_task_attempts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reversal_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_task_completions_reversal_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['settlement_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_task_completions_settlement_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['submission_id'], ['task_submissions.id'], name=op.f('fk_task_completions_submission_id_task_submissions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_task_completions_task_id_tasks'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_task_completions_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_task_completions')),
    sa.UniqueConstraint('attempt_id', name=op.f('uq_task_completions_attempt_id')),
    sa.UniqueConstraint('reversal_transaction_id', name=op.f('uq_task_completions_reversal_transaction_id')),
    sa.UniqueConstraint('settlement_transaction_id', name=op.f('uq_task_completions_settlement_transaction_id')),
    sa.UniqueConstraint('submission_id', name=op.f('uq_task_completions_submission_id')),
    sa.UniqueConstraint('task_id', 'user_id', name='uq_completion_task_user')
    )
    op.create_index('ix_task_completions_status', 'task_completions', ['status'], unique=False)
    op.create_index('ix_task_completions_task', 'task_completions', ['task_id'], unique=False)
    op.create_index('ix_task_completions_user_settled', 'task_completions', ['user_id', 'settled_at'], unique=False)
    op.create_table('referral_rewards',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('referrer_id', sa.BigInteger(), nullable=False),
    sa.Column('referred_user_id', sa.BigInteger(), nullable=False),
    sa.Column('completion_id', sa.BigInteger(), nullable=False),
    sa.Column('base_reward_amount', sa.BigInteger(), nullable=False),
    sa.Column('rate_bps', sa.Integer(), nullable=False),
    sa.Column('reward_amount', sa.BigInteger(), nullable=False),
    sa.Column('carry_before', sa.Integer(), nullable=False),
    sa.Column('carry_after', sa.Integer(), nullable=False),
    sa.Column('status', postgresql.ENUM('calculated', 'accrued', 'paid', 'reversed', name='referral_reward_status', create_type=False), server_default=sa.text("'calculated'"), nullable=False),
    sa.Column('accrual_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('payout_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('reversal_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'calculated' AND reward_amount = 0 AND accrual_transaction_id IS NULL AND payout_transaction_id IS NULL) OR (status = 'accrued' AND reward_amount > 0 AND accrual_transaction_id IS NOT NULL AND payout_transaction_id IS NULL) OR (status = 'paid' AND reward_amount > 0 AND payout_transaction_id IS NOT NULL) OR (status = 'reversed' AND reversal_transaction_id IS NOT NULL)", name=op.f('ck_referral_rewards_status_matches_transactions')),
    sa.CheckConstraint("(status = 'reversed') = (reversal_transaction_id IS NOT NULL)", name=op.f('ck_referral_rewards_reversal_transaction_matches_status')),
    sa.CheckConstraint("(status = 'reversed') = (reversed_at IS NOT NULL)", name=op.f('ck_referral_rewards_reversed_time_matches_status')),
    sa.CheckConstraint("status <> 'paid' OR paid_at IS NOT NULL", name=op.f('ck_referral_rewards_paid_requires_time')),
    sa.CheckConstraint('base_reward_amount >= 0', name=op.f('ck_referral_rewards_base_reward_non_negative')),
    sa.CheckConstraint('carry_after BETWEEN 0 AND 9999', name=op.f('ck_referral_rewards_carry_after_range')),
    sa.CheckConstraint('carry_before BETWEEN 0 AND 9999', name=op.f('ck_referral_rewards_carry_before_range')),
    sa.CheckConstraint('rate_bps BETWEEN 0 AND 10000', name=op.f('ck_referral_rewards_rate_range')),
    sa.CheckConstraint('referrer_id <> referred_user_id', name=op.f('ck_referral_rewards_not_self_referral')),
    sa.CheckConstraint('reward_amount >= 0', name=op.f('ck_referral_rewards_reward_non_negative')),
    sa.ForeignKeyConstraint(['accrual_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_referral_rewards_accrual_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['completion_id'], ['task_completions.id'], name=op.f('fk_referral_rewards_completion_id_task_completions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['payout_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_referral_rewards_payout_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['referred_user_id'], ['users.id'], name=op.f('fk_referral_rewards_referred_user_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['referrer_id'], ['users.id'], name=op.f('fk_referral_rewards_referrer_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reversal_transaction_id'], ['ledger_transactions.id'], name=op.f('fk_referral_rewards_reversal_transaction_id_ledger_transactions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_referral_rewards')),
    sa.UniqueConstraint('accrual_transaction_id', name=op.f('uq_referral_rewards_accrual_transaction_id')),
    sa.UniqueConstraint('completion_id', name=op.f('uq_referral_rewards_completion_id')),
    sa.UniqueConstraint('payout_transaction_id', name=op.f('uq_referral_rewards_payout_transaction_id')),
    sa.UniqueConstraint('reversal_transaction_id', name=op.f('uq_referral_rewards_reversal_transaction_id'))
    )
    op.create_index('ix_referral_rewards_referred', 'referral_rewards', ['referred_user_id'], unique=False)
    op.create_index('ix_referral_rewards_referrer_created', 'referral_rewards', ['referrer_id', 'created_at'], unique=False)
    op.create_index('ix_referral_rewards_status_created', 'referral_rewards', ['status', 'created_at'], unique=False)
    # ### end Alembic commands ###
    op.create_foreign_key(
        'fk_task_completions_fee_waiver_id_fee_waivers',
        'task_completions',
        'fee_waivers',
        ['fee_waiver_id'],
        ['id'],
        ondelete='SET NULL',
    )
    _run_all(LEDGER_FUNCTIONS)
    _run_all(LEDGER_TRIGGERS)
    _run_all(SEED_SQL)


def downgrade() -> None:
    _run_all(DROP_LEDGER_TRIGGERS)
    op.drop_constraint(
        'fk_task_completions_fee_waiver_id_fee_waivers',
        'task_completions',
        type_='foreignkey',
    )
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index('ix_referral_rewards_status_created', table_name='referral_rewards')
    op.drop_index('ix_referral_rewards_referrer_created', table_name='referral_rewards')
    op.drop_index('ix_referral_rewards_referred', table_name='referral_rewards')
    op.drop_table('referral_rewards')
    op.drop_index('ix_task_completions_user_settled', table_name='task_completions')
    op.drop_index('ix_task_completions_task', table_name='task_completions')
    op.drop_index('ix_task_completions_status', table_name='task_completions')
    op.drop_table('task_completions')
    op.drop_index('ix_task_submissions_task_user', table_name='task_submissions')
    op.drop_index('ix_task_submissions_review_submitted', table_name='task_submissions')
    op.drop_index('ix_task_submissions_file_unique', table_name='task_submissions')
    op.drop_table('task_submissions')
    op.drop_table('user_hidden_tasks')
    op.drop_index('task_attempts_one_active', table_name='task_attempts', postgresql_where=sa.text("status IN ('started','waiting','submitted','pending_retention')"))
    op.drop_index('ix_task_attempts_user_status_created', table_name='task_attempts')
    op.drop_index('ix_task_attempts_task_status', table_name='task_attempts')
    op.drop_index('ix_task_attempts_status_retention', table_name='task_attempts')
    op.drop_index('ix_task_attempts_status_expires', table_name='task_attempts')
    op.drop_table('task_attempts')
    op.drop_index('star_refund_operations_one_open', table_name='star_refund_operations', postgresql_where=sa.text("state IN ('reserved','sent','unknown')"))
    op.drop_index('ix_star_refund_operations_state_updated', table_name='star_refund_operations')
    op.drop_table('star_refund_operations')
    op.drop_index('payment_events_success_charge_unique', table_name='payment_events', postgresql_where=sa.text("event_type = 'successful_payment' AND charge_id IS NOT NULL"))
    op.drop_index('ix_payment_events_update', table_name='payment_events')
    op.drop_index('ix_payment_events_order_type', table_name='payment_events')
    op.drop_index('ix_payment_events_created', table_name='payment_events')
    op.drop_table('payment_events')
    op.drop_index('ix_fee_waivers_user_status_ends', table_name='fee_waivers')
    op.drop_table('fee_waivers')
    op.drop_index('ix_auto_posts_status_created', table_name='auto_campaign_posts')
    op.drop_index('ix_auto_posts_campaign_status', table_name='auto_campaign_posts')
    op.drop_table('auto_campaign_posts')
    op.drop_index('tasks_one_manual_per_campaign', table_name='tasks', postgresql_where=sa.text("source_kind = 'manual'"))
    op.drop_index('ix_tasks_target', table_name='tasks')
    op.drop_index('ix_tasks_status_type_created', table_name='tasks')
    op.drop_index('ix_tasks_campaign_status', table_name='tasks')
    op.drop_table('tasks')
    op.drop_index('star_orders_charge_unique', table_name='star_orders', postgresql_where=sa.text('telegram_payment_charge_id IS NOT NULL'))
    op.drop_index('ix_star_orders_user_status_created', table_name='star_orders')
    op.drop_index('ix_star_orders_status_reconciling', table_name='star_orders')
    op.drop_index('ix_star_orders_status_expires', table_name='star_orders')
    op.drop_table('star_orders')
    op.drop_table('mandatory_subscription_items')
    op.drop_index('ix_subscription_runs_user_checked', table_name='mandatory_subscription_check_runs')
    op.drop_index('ix_subscription_runs_config_checked', table_name='mandatory_subscription_check_runs')
    op.drop_table('mandatory_subscription_check_runs')
    op.drop_index('ix_ledger_entries_transaction', table_name='ledger_entries')
    op.drop_index('ix_ledger_entries_account_created', table_name='ledger_entries')
    op.drop_table('ledger_entries')
    op.drop_index('ix_cheque_claims_user_claimed', table_name='cheque_claims')
    op.drop_index('ix_cheque_claims_cheque', table_name='cheque_claims')
    op.drop_table('cheque_claims')
    op.drop_table('campaign_refund_operations')
    op.drop_index('ix_funding_operations_campaign_status', table_name='campaign_funding_operations')
    op.drop_table('campaign_funding_operations')
    op.drop_index('ix_campaign_countries_country_campaign', table_name='campaign_countries')
    op.drop_table('campaign_countries')
    op.drop_index('ix_auto_campaigns_source_active', table_name='auto_campaigns')
    op.drop_table('auto_campaigns')
    op.drop_table('admin_operations')
    op.drop_table('user_preferences')
    op.drop_index('ix_support_tickets_user_created', table_name='support_tickets')
    op.drop_index('ix_support_tickets_status_created', table_name='support_tickets')
    op.drop_index('ix_support_tickets_related', table_name='support_tickets')
    op.drop_table('support_tickets')
    op.drop_table('settings')
    op.drop_table('setting_history')
    op.drop_index('ix_reports_target', table_name='reports')
    op.drop_index('ix_reports_status_created', table_name='reports')
    op.drop_index('ix_reports_reporter', table_name='reports')
    op.drop_table('reports')
    op.drop_table('referral_carries')
    op.drop_index('ix_notification_outbox_status_next', table_name='notification_outbox')
    op.drop_index('ix_notification_outbox_recipient_created', table_name='notification_outbox')
    op.drop_table('notification_outbox')
    op.drop_table('mandatory_subscription_configs')
    op.drop_index('ix_managed_chats_telegram_chat', table_name='managed_chats')
    op.drop_index('ix_managed_chats_owner_access', table_name='managed_chats')
    op.drop_table('managed_chats')
    op.drop_index('ix_ledger_transactions_status_created', table_name='ledger_transactions')
    op.drop_index('ix_ledger_transactions_reference', table_name='ledger_transactions')
    op.drop_index('ix_ledger_transactions_operation_created', table_name='ledger_transactions')
    op.drop_index('ix_ledger_transactions_actor_created', table_name='ledger_transactions')
    op.drop_table('ledger_transactions')
    op.drop_index('ix_cheques_status_expires', table_name='cheques')
    op.drop_index('ix_cheques_creator_status', table_name='cheques')
    op.drop_table('cheques')
    op.drop_index('ix_campaigns_target_chat', table_name='campaigns')
    op.drop_index('ix_campaigns_status_expires', table_name='campaigns')
    op.drop_index('ix_campaigns_status_created', table_name='campaigns')
    op.drop_index('ix_campaigns_owner_status', table_name='campaigns')
    op.drop_table('campaigns')
    op.drop_index('ix_admin_audit_entity', table_name='admin_audit_logs')
    op.drop_index('ix_admin_audit_actor_created', table_name='admin_audit_logs')
    op.drop_index('ix_admin_audit_action_created', table_name='admin_audit_logs')
    op.drop_table('admin_audit_logs')
    op.drop_index('ix_users_username_lower', table_name='users')
    op.drop_index('ix_users_status', table_name='users')
    op.drop_index('ix_users_role', table_name='users')
    op.drop_index('ix_users_referred_by_user_id', table_name='users')
    op.drop_index('ix_users_created_at', table_name='users')
    op.drop_table('users')
    op.drop_index('ix_wallet_accounts_type_status', table_name='wallet_accounts')
    op.drop_index('ix_wallet_accounts_owner', table_name='wallet_accounts')
    op.drop_table('wallet_accounts')
    op.drop_table('star_packages')
    op.drop_index('ix_processed_updates_status_received', table_name='processed_updates')
    op.drop_table('processed_updates')
    op.drop_table('levels')
    _drop_enum_types()
    # ### end Alembic commands ###
