-- Offline synthetic ledger prototype schema.
-- This schema is for generated fixture data only. It is not wired to runtime
-- trading behavior, live marketplaces, accounts, credentials, or production state.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operation_intent (
    operation_intent_id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_hash TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    account_scope TEXT NOT NULL,
    operation_type TEXT NOT NULL CHECK (operation_type IN (
        'purchase_cost', 'sale_proceeds', 'marketplace_fee', 'adjustment', 'reversal', 'import'
    )),
    subject_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    state TEXT NOT NULL CHECK (state IN ('pending', 'dispatching', 'ambiguous', 'confirmed')),
    dispatch_attempts INTEGER NOT NULL DEFAULT 0 CHECK (dispatch_attempts >= 0),
    external_transaction_id TEXT,
    evidence_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (
        (operation_type = 'sale_proceeds' AND amount_cents > 0)
        OR (operation_type IN ('purchase_cost', 'marketplace_fee') AND amount_cents < 0)
        OR (operation_type IN ('adjustment', 'reversal', 'import') AND amount_cents <> 0)
    )
);

CREATE TABLE IF NOT EXISTS ledger_entry (
    ledger_entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_hash TEXT NOT NULL,
    entry_type TEXT NOT NULL CHECK (entry_type IN (
        'purchase_cost', 'sale_proceeds', 'marketplace_fee', 'adjustment', 'reversal', 'import'
    )),
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    operation_intent_id INTEGER NOT NULL REFERENCES operation_intent(operation_intent_id),
    external_transaction_id TEXT NOT NULL UNIQUE,
    evidence_digest TEXT NOT NULL,
    CHECK (
        (entry_type = 'sale_proceeds' AND amount_cents > 0)
        OR (entry_type IN ('purchase_cost', 'marketplace_fee') AND amount_cents < 0)
        OR (entry_type IN ('adjustment', 'reversal', 'import') AND amount_cents <> 0)
    )
);

CREATE TABLE IF NOT EXISTS idempotency_conflict (
    idempotency_key TEXT PRIMARY KEY,
    existing_payload_hash TEXT NOT NULL,
    attempted_payload_hash TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projection_total (
    entry_type TEXT PRIMARY KEY CHECK (entry_type IN (
        'purchase_cost', 'sale_proceeds', 'marketplace_fee', 'adjustment', 'reversal', 'import'
    )),
    entry_count INTEGER NOT NULL CHECK (entry_count >= 0),
    total_amount_cents INTEGER NOT NULL,
    last_ledger_entry_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS operation_recovery_hold (
    idempotency_key TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    evidence_digest TEXT NOT NULL,
    external_transaction_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS ledger_entry_append_only_update
BEFORE UPDATE ON ledger_entry
BEGIN
    SELECT RAISE(ABORT, 'ledger_entry is append-only');
END;

CREATE TRIGGER IF NOT EXISTS ledger_entry_append_only_delete
BEFORE DELETE ON ledger_entry
BEGIN
    SELECT RAISE(ABORT, 'ledger_entry is append-only');
END;
