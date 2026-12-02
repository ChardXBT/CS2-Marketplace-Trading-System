# Offline synthetic ledger prototype

Date: 2026-12-02
Status: offline prototype only. This document and the referenced files make no runtime, workflow, price, cap, account, marketplace, or deployment change.

## Boundary

`src/synthetic_ledger/` is a synthetic validation model for the design constraints in `LEDGER_IDEMPOTENCY_REVIEW.md`. It uses generated fixture identities, generated digests, temporary SQLite databases, and test-controlled dispatcher callables only. It does not sign in, scan or contact a marketplace, read credentials or encrypted state, place bids, buy, sell, list, accept trades, or move money.

The fixture values in `tests/fixtures/synthetic_ledger/operations.json` are not market prices, account identifiers, item names, or strategy data. They exist only to exercise sign, conflict, reversal, migration, and redaction behavior.

## Model

The plaintext SQLite schema in `src/synthetic_ledger/schema.sql` has three durable record families:

1. `operation_intent`: the pre-dispatch durable intent, keyed by a scoped idempotency key and canonical payload hash.
2. `ledger_entry`: an insert-only signed integer-cent money fact. Update and delete triggers fail closed.
3. `idempotency_conflict`: durable quarantine when the same key is reused with a different payload or external identity.

The key contains schema version, synthetic marketplace scope, synthetic account scope, operation type, and a hash of the subject. Amount and evidence digest are deliberately not key components: changing either under the same logical operation must be a conflict. Exact replay returns the original result. A changed payload blocks automation.

## Recovery rules

The executor commits the intent before dispatch. It then marks the intent `dispatching` before invoking the local test dispatcher. A timeout or process-crash window leaves the operation `ambiguous` or `dispatching`; absence of evidence is not proof that the external effect did not happen, so automatic retry is blocked. Positive synthetic external evidence bound to the same idempotency key can reconcile the operation once. The ledger insert and intent confirmation occur in one local transaction.

Reversals and adjustments are new signed entries. The original row is not updated or deleted.

## Amount and rounding rules

Ledger amounts are nonzero signed integer cents in fixed `USD` currency. Sale proceeds are positive; purchase costs and marketplace fees are negative; adjustments, reversals, and imports may carry either sign. Boolean, float, zero, mixed-currency, and values beyond the symmetric signed 63-bit prototype boundary are rejected before insert.

`dollars_to_cents` accepts decimal strings only and converts with decimal half-up rounding at the one-cent boundary. Binary floating-point inputs are rejected. `calculate_fee_cents` uses the same rounding rule after basis-point multiplication; a zero-cent rounded fee is a calculation result, not a ledger entry.

## Offline verification

Run the isolated end-to-end fixture command:

```bash
python -X utf8 tools/synthetic_ledger_prototype.py tests/fixtures/synthetic_ledger/operations.json
```

The command prints a redacted JSON summary containing migration versions, counts, and a state digest. It does not print per-row subjects, account scopes, amounts, external transaction IDs, or evidence digests. Passing `--db` keeps the temporary SQLite file so a second invocation can prove migration and import reruns stable.

Run the prototype tests in a locked public checkout with:

```bash
PYTHONPATH=. python -X utf8 tests/test_synthetic_ledger.py
```

The tests use temporary directories, fake timestamps, generated evidence, and local threads. They do not use network access or credentials.
