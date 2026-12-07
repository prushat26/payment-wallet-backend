BEGIN;

CREATE TABLE users (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL UNIQUE,
    kyc_status TEXT NOT NULL DEFAULT 'verified' CHECK (kyc_status IN ('pending', 'verified', 'rejected')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE accounts (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('user_wallet', 'cash_in', 'cash_out', 'fee_revenue')),
    currency TEXT NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    balance BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((kind = 'user_wallet' AND user_id IS NOT NULL AND balance >= 0) OR (kind <> 'user_wallet' AND user_id IS NULL))
);
CREATE UNIQUE INDEX uq_accounts_system_kind ON accounts(kind) WHERE user_id IS NULL;
CREATE INDEX idx_accounts_user ON accounts(user_id);

CREATE TABLE transfers (
    id BIGSERIAL PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN ('topup', 'peer', 'withdrawal', 'fee', 'reversal')),
    status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('pending', 'held', 'completed', 'rejected', 'reversed')),
    amount BIGINT NOT NULL CHECK (amount > 0),
    note TEXT NOT NULL DEFAULT '',
    source_account_id BIGINT REFERENCES accounts(id),
    destination_account_id BIGINT REFERENCES accounts(id),
    reverses_transfer_id BIGINT UNIQUE REFERENCES transfers(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (source_account_id IS DISTINCT FROM destination_account_id),
    CHECK (type <> 'reversal' OR reverses_transfer_id IS NOT NULL)
);
CREATE INDEX idx_transfers_source_created ON transfers(source_account_id, created_at DESC);
CREATE INDEX idx_transfers_dest_created ON transfers(destination_account_id, created_at DESC);

CREATE TABLE ledger_entries (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES accounts(id),
    transfer_id BIGINT NOT NULL REFERENCES transfers(id),
    direction TEXT NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount BIGINT NOT NULL CHECK (amount > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_ledger_entries_statement ON ledger_entries(account_id, created_at DESC, id DESC);
CREATE INDEX idx_ledger_entries_transfer ON ledger_entries(transfer_id);

CREATE FUNCTION forbid_ledger_mutation() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is forbidden on %', TG_OP, TG_TABLE_NAME;
END;
$$;
CREATE TRIGGER trg_ledger_append_only
BEFORE UPDATE OR DELETE ON ledger_entries
FOR EACH ROW EXECUTE FUNCTION forbid_ledger_mutation();

CREATE TABLE idempotency_keys (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    key UUID NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'completed')),
    response_code INT,
    response_body JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, key)
);
CREATE INDEX idx_idempotency_keys_created ON idempotency_keys(created_at);

CREATE TABLE transfer_audit_log (
    id BIGSERIAL PRIMARY KEY,
    transfer_id BIGINT NOT NULL REFERENCES transfers(id),
    actor TEXT NOT NULL,
    old_status TEXT,
    new_status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_transfer_audit_log_transfer ON transfer_audit_log(transfer_id);

CREATE TABLE job_locks (
    job_name TEXT PRIMARY KEY,
    locked_by TEXT,
    locked_at TIMESTAMPTZ
);

CREATE TABLE reconciliation_runs (
    id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'passed', 'failed')),
    issue_count INT NOT NULL DEFAULT 0
);

CREATE TABLE reconciliation_issues (
    id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES reconciliation_runs(id) ON DELETE CASCADE,
    check_name TEXT NOT NULL,
    entity_id BIGINT,
    expected_val TEXT NOT NULL,
    actual_val TEXT NOT NULL
);

CREATE TABLE risk_rules (
    id BIGSERIAL PRIMARY KEY,
    rule_code TEXT NOT NULL UNIQUE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    outcome TEXT NOT NULL CHECK (outcome IN ('hold', 'allow_with_flag')),
    params JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE risk_flags (
    id BIGSERIAL PRIMARY KEY,
    transfer_id BIGINT NOT NULL REFERENCES transfers(id),
    rule_id BIGINT NOT NULL REFERENCES risk_rules(id),
    outcome TEXT NOT NULL,
    llm_label TEXT CHECK (llm_label IN ('likely_ok', 'review', 'likely_fraud')),
    llm_explanation TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_risk_flags_transfer ON risk_flags(transfer_id);

INSERT INTO users (id, name, email, phone)
VALUES (0, 'System', 'system@local.invalid', '+910000000000')
ON CONFLICT DO NOTHING;

INSERT INTO accounts (kind)
SELECT k FROM unnest(ARRAY['cash_in', 'cash_out', 'fee_revenue']) AS k
ON CONFLICT DO NOTHING;

INSERT INTO job_locks (job_name)
VALUES ('nightly_reconciliation')
ON CONFLICT DO NOTHING;

INSERT INTO risk_rules (rule_code, outcome, params)
SELECT * FROM unnest(
    ARRAY['velocity_per_min', 'large_amount', 'new_wallet_large', 'many_recipients', 'round_trip'],
    ARRAY['allow_with_flag', 'hold', 'hold', 'allow_with_flag', 'allow_with_flag'],
    ARRAY['{"max_per_min":10}', '{"max_paise":5000000}', '{"min_paise":2000000}', '{"max_distinct":15}', '{"min_paise":50000}']::jsonb[]
)
ON CONFLICT DO NOTHING;

COMMIT;