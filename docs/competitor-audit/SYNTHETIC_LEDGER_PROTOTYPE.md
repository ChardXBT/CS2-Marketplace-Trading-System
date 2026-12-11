# Offline synthetic ledger prototype

Date: 2026-12-02
Status: offline prototype only. This document and the referenced files make no runtime, workflow, price, cap, account, marketplace, or deployment change.

## Boundary

`src/synthetic_ledger/` is a synthetic validation model for the design constraints in `LEDGER_IDEMPOTENCY_REVIEW.md`. It uses generated fixture identities, generated digests, temporary SQLite databases, and test-controlled dispatcher callables only. It does not sign in, scan or contact a marketplace, read credentials or encrypted state, place bids, buy, sell, list, accept trades, or move money.

The fixture values in `tests/fixtures/synthetic_ledger/operations.json` are not market prices, account identifiers, item names, or strategy data. They exist only to exercise sign, conflict, reversal, migration, and redaction behavior.

## Model

The plaintext SQLite schema in `src/synthetic_ledger/schema.sql` has four durable record families and one derived projection:

1. `operation_intent`: the pre-dispatch durable intent, keyed by a scoped idempotency key and canonical payload hash.
2. `ledger_entry`: an insert-only signed integer-cent money fact. Update and delete triggers fail closed.
3. `idempotency_conflict`: durable quarantine when the same key is reused with a different payload or external identity.
4. `operation_recovery_hold`: a durable fail-closed barrier created when positive synthetic evidence is absent from a restored stale backup.
5. `projection_total`: a mutable operation-type total that can be deleted and rebuilt from `ledger_entry`; it is operational state, not a money fact.

The key contains schema version, synthetic marketplace scope, synthetic account scope, operation type, and a hash of the subject. Amount and evidence digest are deliberately not key components: changing either under the same logical operation must be a conflict. Exact replay returns the original result. A changed payload blocks automation.

## Recovery rules

The executor commits the intent before dispatch. It then marks the intent `dispatching` before invoking the local test dispatcher. A timeout or process-crash window leaves the operation `ambiguous` or `dispatching`; absence of evidence is not proof that the external effect did not happen, so automatic retry is blocked. Positive synthetic external evidence bound to the same idempotency key can reconcile the operation once. The ledger insert and intent confirmation occur in one local transaction.

A persisted conflict also blocks replay of the original pending payload after a restart. The dispatch update checks for both a conflict and a recovery hold in the same SQL statement. Recovery cannot mark a held pending intent safe to send on the basis of missing evidence.

Reversals and adjustments are new signed entries. The original row is not updated or deleted.

## Import, projection, and backup rules

Fixture validation is two-phase: every row is validated before any row is imported, so a malformed row cannot leave a partial import. Unknown fixture schema versions fail closed. Valid rows are processed in timestamp and canonical-payload order, making out-of-order fixture input deterministic; the importer also applies the idempotent plaintext migration when needed rather than depending on call order.

`rebuild_projection` deletes and rebuilds `projection_total` exclusively from immutable ledger rows. Tests simulate projection loss by deleting the projection and prove the rebuild reproduces the same totals and state digest. The projection never rewrites ledger history.

`create_backup` writes a validated SQLite backup copy. `restore_ledger_state` accepts only a backup that exists, passes SQLite `integrity_check` and `foreign_key_check`, contains the required synthetic tables, has the schema migration marker, matches the prototype table/trigger schema exactly, and has internally consistent intent/ledger rows. Missing or corrupt primary state can be restored from that valid backup. If the caller supplies positive synthetic evidence that is missing from the restored backup, recovery writes an `operation_recovery_hold`; automatic redispatch is blocked until positive evidence reconciles the operation through `recover_operation`. This models the stale-backup barrier without using live accounts, marketplaces, credentials, or money.

Restore requires exclusive offline access. A locked or unreadable primary and an unrecognized SQLite schema stop recovery. The helper replaces a missing or empty primary, or a file that SQLite explicitly identifies as corrupt or invalid database content. The tests use disposable synthetic files only.

## Amount and rounding rules

Ledger amounts are nonzero signed integer cents in fixed `USD` currency. Sale proceeds are positive; purchase costs and marketplace fees are negative; adjustments, reversals, and imports may carry either sign. Boolean, float, zero, mixed-currency, and values beyond the symmetric signed 63-bit prototype boundary are rejected before insert.

`dollars_to_cents` accepts decimal strings only and converts with decimal half-up rounding at the one-cent boundary. Binary floating-point inputs are rejected. `calculate_fee_cents` uses the same rounding rule after basis-point multiplication; a zero-cent rounded fee is a calculation result, not a ledger entry.

## Offline verification

Run the isolated end-to-end fixture command:

```bash
python -X utf8 tools/synthetic_ledger_prototype.py tests/fixtures/synthetic_ledger/operations.json
```

The command prints a redacted JSON summary containing migration versions, counts, and a state digest. It does not print per-row subjects, account scopes, amounts, external transaction IDs, or evidence digests. Passing `--db` keeps the temporary SQLite file so a second invocation can prove migration and import reruns stable.

Run the isolated backup/restore/projection drill:

```bash
python -X utf8 tools/synthetic_ledger_recovery_drill.py tests/fixtures/synthetic_ledger/operations.json
```

The drill creates a temporary validated backup, deletes and rebuilds `projection_total`, restores the primary after simulated corruption and deletion, and prints only redacted counts, state digests, and statuses. Its repeat output is byte-stable for the same fixture because temporary database paths are excluded and all timestamps, identities, and evidence are deterministic synthetic values.

Run the prototype tests in a locked public checkout with:

```bash
python -X utf8 -m unittest discover -s tests -p "test_synthetic_ledger*.py"
```

The tests use temporary directories, fake timestamps, generated evidence, local threads, and temporary SQLite backup files. They do not use network access or credentials.
