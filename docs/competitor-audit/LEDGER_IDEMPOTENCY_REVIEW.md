# Ledger and idempotency review

Date: 2026-12-02
Review refresh: 2026-12-11
Status: documentation-only design note. This file proposes no runtime, workflow, price, cap, account, marketplace, or deployment change.

## Evidence boundary

This review uses only public plaintext evidence:

- this repository's public plaintext `README.md`, `.gitattributes`, GitHub Actions workflow YAML, `docs/BID_SYNC_RECEIPTS.md`, `src/bid_sync_receipts/contract.py`, `tests/test_bid_sync_receipts.py`, and synthetic receipt fixtures at original base commit `11948a2ad171eb224c1bef213ca647b260f9bf91`;
- the plaintext cross-market contract files now present on the rebased review base, especially `src/market_contracts/operations.py`, `tests/test_market_contracts.py`, and `docs/competitor-audit/IMPLEMENTATION_LOG.md`;
- the public `marcusmalloc/skinshift-public` repository at commit `8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0`;
- public issue and pull-request metadata in this repository.

The repository-wide git-crypt rule means most runtime source, state, test, and documentation blobs in this checkout are ciphertext. In particular, `AGENTS.md` is git-crypt ciphertext in this checkout and could not be read without decrypting secrets-protected content. No git-crypt key, credential, cookie, environment secret, live account, marketplace, or Steam session was used to produce this note. The public README links to related bot repositories, but linked code that is not publicly readable, or public files whose contents are git-crypt ciphertext, is outside the evidence boundary. File names alone are not treated as proof of their contents.

Public draft reviews [#62](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/62), [#63](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/63), and [#64](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/64) reach the same high-level limitation: encrypted implementation and tests prevent honest source-level verification in a locked checkout. The newer plaintext `src/market_contracts` package is a narrow exception, but its own implementation log says it is not integrated into the protected monitor write path. This note therefore compares public designs and evidence contracts; it is not a source audit of encrypted runtime behavior.

## Public findings

### Skinshift competitor design

Skinshift is a useful competitor reference because its database schema is public and explicit:

1. **Append-only ledger with integer cents.** Its initial migration creates `ledger_entry` with a unique non-empty `idempotency_key`, `amount_usd_cents bigint not null check (amount_usd_cents <> 0)`, typed positive sale proceeds, typed negative purchase costs and marketplace fees, and adjustments that may carry either sign. A database trigger raises `ledger_entry is append-only` before update or delete. See [initial schema lines 319-337](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1778699647_initial_schema.sql#L319-L337) and [lines 365-380](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1778699647_initial_schema.sql#L365-L380).
2. **Corrections are compensating entries.** The later Market CSGO relink migration moves sale proceeds between sale attempts by inserting a negative adjustment on the stale attempt and a positive adjustment on the corrected attempt; it explicitly says this avoids updating append-only ledger rows. See [migration lines 24-84](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1783536592_market_csgo_sale_ledger_relink.sql#L24-L84).
3. **Natural external identifiers are constrained.** Purchases, trade offers, sale listings, sale trades, and open item attempts have partial unique indexes. See [initial schema lines 400-418](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1778699647_initial_schema.sql#L400-L418). This is a strong base for durable idempotency because a retry can be tied to a marketplace-scoped external object rather than to wall-clock time.
4. **Sale state is forward-only and conflicts require attention.** The public architecture document says terminal states never move, backward moves are ignored, identity conflicts set `needs_attention`, and flagged items stay off the market. See [architecture lines 75-88](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L75-L88).
5. **Durable versus volatile state is explicit.** Postgres holds records including sale attempts, marketplace events, ledger entries, purchases, and buy orders; Redis grain state is operational and some of it is lost on restart in development. See [architecture lines 136-154](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L136-L154).

The public Skinshift code also shows weaknesses that should not be copied blindly:

- **Read-then-insert is not enough under concurrency.** `LedgerEntryTable.InsertAsync` performs a plain insert and sale sync paths first call `GetByIdempotencyKeyAsync`, then insert. Two workers can both observe absence; one then hits the unique constraint. Unless that constraint violation is classified and reread as an exact or conflicting duplicate, a harmless retry becomes an operational failure. See [LedgerEntryTable lines 53-105](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Tables/LedgerEntryTable.cs#L53-L105), [MarketCsgoTradeStateSync lines 839-865](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/MarketCsgo/MarketCsgoTradeStateSync.cs#L839-L865), and [EmpireTradeStateSync lines 869-896](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/Csgoempire/Services/EmpireTradeStateSync.cs#L869-L896).
- **`ON CONFLICT DO NOTHING` does not prove sameness.** The public purchase importers insert purchase cost and fee entries with deterministic keys and use `on conflict (idempotency_key) do nothing`. That prevents duplicates, but it also silently ignores a conflicting payload under the same key unless a separate payload hash or comparison exists. For example, see [SkinportPurchaseImporter lines 378-445](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/tools/SkinportPurchaseImporter/Program.cs#L378-L445).
- **Append-only money evidence can sit beside mutable operational evidence.** A correction migration updates `sale_attempt` and `marketplace_operation_event` rows while preserving the ledger through adjustment entries. That is reasonable operationally, but downstream auditors must distinguish immutable money facts from mutable state projections. See [backfill migration lines 118-143](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1783536591_market_csgo_sale_accounting_backfill.sql#L118-L143).
- **Integer cents need an explicit currency boundary.** Skinshift uses USD cents in the ledger and local marketplace amounts in event rows. That split is good, but conversion, fee rounding, and negative adjustment rules must be deterministic and tested; otherwise two correct-looking local conversions can produce different cent totals.

### Public CS2 bot-set design

The plaintext evidence in this repository shows a different but complementary model:

1. **Unknown marketplace writes are not retried blindly.** The README workflow says reconciliation preserves ambiguous or in-flight state, writes are bounded and verified, and ambiguous observations are deferred. Its reliability table says an unknown order or listing outcome remains uncertain and duplicate submission is refused. See [README lines 136-143](../../README.md#L136-L143) and [lines 322-331](../../README.md#L322-L331).
2. **Related bots use purchase/write barriers in principle.** The public README describes dry-run defaults, a purchase lock, unclean-recovery reconciliation, exclusive resource locking, atomic file writes, verification grace periods, and mass-delist guards. See [README lines 186-214](../../README.md#L186-L214) and [lines 270-294](../../README.md#L270-L294). The encrypted implementations cannot be independently verified here.
3. **Runtime evidence is layered.** Durable runtime state, structured terminal artifacts, and human-readable logs are distinct evidence classes; a process launch or one log line is not successful-work proof. See [README lines 333-341](../../README.md#L333-L341).
4. **The public receipt contract is already idempotent.** `bid-sync-receipt/1` consumers key receipts by `(run_id, attempt)`. Exact canonical duplicates are idempotent, conflicting duplicates fail closed, unknown versions fail closed, malformed types and unsafe integers are rejected, and artifact identity is bound to the same run and attempt. See [BID_SYNC_RECEIPTS lines 141-155](../BID_SYNC_RECEIPTS.md#L141-L155), [contract.py lines 364-410](../../src/bid_sync_receipts/contract.py#L364-L410), and [test_bid_sync_receipts.py lines 75-107](../../tests/test_bid_sync_receipts.py#L75-L107).
5. **Receipts are metadata evidence, not a money ledger.** The receipt carries counts, timestamps, artifact paths, byte sizes, and digests; it deliberately excludes item names, prices, thresholds, account IDs, marketplace order IDs, trade IDs, credentials, and strategy text. It validates evidence compatibility, not profit, cash movement, or trade settlement. See [BID_SYNC_RECEIPTS lines 3-14](../BID_SYNC_RECEIPTS.md#L3-L14).
6. **Some evidence objects are immutable while others are mutable snapshots.** The order-book capture is one immutable gzip JSONL object per run/attempt, while `active_bid_prices.json` and `.csv` are mutable exported snapshots committed beside it. A digest proves which bytes a receipt named, but a fixed mutable path can later name different bytes. Consumers need the digest or an immutable archive, not just the path. See [BID_SYNC_RECEIPTS lines 21-37](../BID_SYNC_RECEIPTS.md#L21-L37).
7. **A plaintext operation-intent contract now exists, but it is not yet a durable money ledger.** `OperationLedger.begin` returns the existing record for an exact operation-ID/payload retry and raises on conflicting reuse; `record_response` classifies timeouts and 5xx responses as ambiguous; `can_submit` returns false after ambiguity; and `reconcile` can later confirm the operation. See [operations.py lines 42-112](../../src/market_contracts/operations.py#L42-L112) and the synthetic timeout test at [test_market_contracts.py lines 85-105](../../tests/test_market_contracts.py#L85-L105). The implementation log states that these contracts are not integrated into the protected monitor write path. The object is an in-memory/serializable contract, not proof of atomic persistence, database concurrency handling, money-entry insertions, compensating corrections, or a complete crash/recovery matrix. Two integration hazards need explicit design before use: `provider_state="absent"` currently becomes `FAILED`, which is safe only when the provider proves non-existence rather than merely omitting evidence, and `expected_direction` validation currently runs only for dry-run records. See [operations.py lines 68-69](../../src/market_contracts/operations.py#L68-L69) and [lines 102-110](../../src/market_contracts/operations.py#L102-L110).

## Comparison with an append-only integer-cent ledger

| Dimension | Current public CS2 design | Append-only integer-cent ledger model |
| --- | --- | --- |
| Primary purpose | Preserve runtime state, avoid duplicate marketplace writes, and prove runs through anonymous receipts | Produce an auditable money-movement history independent of current runtime state |
| Write model | Atomic file replacement, checkpointed mutable snapshots, immutable per-run capture objects, bounded marketplace mutations | Insert-only rows; corrections are signed compensating entries |
| Idempotency identity | Receipt `(run_id, attempt)`; an unintegrated plaintext `OperationLedger` contract models operation IDs and payload fingerprints, while the protected runtime implementation remains unreadable here | Durable operation key generated before the first mutating request, scoped by marketplace, account, operation type, and stable external/natural identity |
| Duplicate handling | Exact receipt duplicate ignored; conflicting receipt payload rejected | Exact same key and payload returns/reuses the original entry; same key with different payload is a conflict requiring fail-closed review |
| Amount representation | Public receipt schema deliberately excludes prices; README mentions cents in user-facing evidence but no public money ledger schema exists | Signed integer cents in a fixed currency; no floats for money; nonzero entries; conversion and fee rounding explicit |
| State versus evidence | Durable state is a current projection and run artifacts are evidence | Current state is rebuildable from ledger plus event projections; ledger rows are not overwritten when state is corrected |
| Failure recovery | Ambiguous outcomes remain uncertain and duplicate submissions are refused | In-flight intent is persisted before dispatch; post-crash reconciliation either confirms, proves non-completion, or leaves the operation blocked |
| Public verifiability | Strong for receipt schema because plaintext fixtures and validator exist; weak for encrypted runtime behavior | Strong if schema, migration, redacted fixtures, and offline validator are plaintext; private raw evidence remains off-publication |

The models solve different problems. The receipt contract should not be replaced by a ledger. A ledger would add financial settlement truth beneath the existing runtime/evidence layer, while receipts continue to prove run/artifact compatibility without exposing strategy or account data.

## Design note for a future ledger boundary

This section is a design direction only, not an implementation instruction for this repository.

### Logical records

A future ledger boundary can use three distinct record families:

1. **Operation intent**: durable local record created and fsynced/committed before the first mutating marketplace request. It carries the idempotency key, canonical payload hash, marketplace, account pseudonym or internal account ID, operation type, subject identity, quote amount in integer cents, creation time, and redacted evidence pointer.
2. **Ledger entry**: insert-only money fact. Suggested public fields are `ledger_entry_id`, `idempotency_key`, `entry_type`, signed `amount_cents`, `currency`, `occurred_at`, `recorded_at`, `operation_intent_id`, optional external transaction ID, payload hash, and a redacted evidence digest. Private raw evidence belongs outside public artifacts.
3. **Operational event/state projection**: mutable or append-only non-money observations used for scheduling and dashboards. These must not overwrite ledger facts. If a projection is corrected, the correction either happens in the projection or through a compensating ledger entry when money value changes.

### Key and payload rules

- Generate one idempotency key per logical operation, not per HTTP attempt.
- Persist the key and payload hash before dispatch. If that write fails, do not send the request.
- Scope keys explicitly, for example `<schema-version>:<marketplace>:<account-scope>:<operation-type>:<stable-subject-id>`. Do not rely on an unscoped external ID.
- Never reuse a key for a different operation payload. Exact replay returns the original result. Changed amount, subject, account, marketplace, or operation type under the same key is a conflict and blocks automation.
- Treat malformed, missing, reused, or marketplace-reassigned external IDs as ambiguity. Do not silently mint a second money operation.
- Store enough canonical payload hash data to distinguish exact retry from conflicting retry without publishing sensitive strategy or item data.

### Atomicity rules

- A marketplace API call cannot participate in a local database transaction, so the safe order is: persist intent, dispatch once, record response or ambiguity, reconcile, then insert the money fact. Every crash point must have a defined recovery state.
- If the marketplace itself accepts an idempotency key, send the same key on retries. If it does not, local keys only prevent local duplicates; positive marketplace-specific evidence is still required before releasing an ambiguous operation.
- Insert ledger entries through a database unique constraint with conflict classification, not a bare read-then-insert. A concurrent exact duplicate should resolve to the original row; a conflicting duplicate should write a conflict record or raise a classified conflict that blocks the operation family.
- Where possible, transition operation state and insert the ledger row in one local transaction. Where an external verification read is required first, use an outbox-style pending ledger intent so a crash cannot erase the need to reconcile.
- Reversals, trade cancellations, partial fills, fees, and corrections are new signed entries. Never update or delete the original entry.

### Amount rules

- Store integer cents, not floating-point dollars.
- Use a fixed ledger currency or an explicit currency field. Do not mix local marketplace units in the same column.
- Define conversion direction, rounding mode, fee ordering, and maximum representable amount before implementation.
- Keep zero out of the ledger except if a future schema deliberately introduces zero-value informational entries; Skinshift's nonzero rule is simpler for money facts.
- Reconcile ledger sums independently from current balances. A mismatch is evidence of missing evidence or marketplace adjustment, not license to rewrite history.

## Migration risks

1. **Encrypted implementation gap.** Most current runtime behavior in this repository is not publicly readable. The plaintext market-contract package is not integrated into the protected write path, so a migration designed only from public files could miss existing barriers, state shapes, reconciliation order, or operational conventions. Owner-side decrypted review is a prerequisite.
2. **Historical evidence is incomplete.** Git checkpoints, logs, current state files, receipts, and PnL records are not equivalent to a complete money ledger. Backfilled entries must be typed as imports or adjustments and must not be presented as authoritative original facts unless independently verified.
3. **Duplicate and sibling identity.** Same-name items, relisted items, manually traded items, multiple accounts, and repeated external IDs can make name- or time-based matching unsafe. Migration must key by exact contract/listing/trade identity where available and leave ambiguous rows out.
4. **Clock skew and paging.** A missing ledger row at one instant is not proof that no purchase or sale happened. Backfill and reconciliation must use coverage windows, contiguous pagination, and server timestamps.
5. **Rounding drift.** Historical decimal dollar values, local marketplace currencies, fee-inclusive prices, and fee-exclusive proceeds may not round to the same integer cents. A migration needs deterministic conversion rules and a discrepancy report.
6. **Constraint failures.** Existing history may contain zero amounts, duplicate external IDs, missing account scope, or negative values in unexpected positions. These must quarantine into a review table rather than weaken the target constraints.
7. **Race during cutover.** Old file-based barriers and new database intents can disagree. Cutover needs a quiescent window or a compatibility gate that blocks new writes while unresolved in-flight operations are imported.
8. **Partial backfill double count.** Re-running a backfill must be idempotent. Deterministic import keys and payload hashes are required; `ON CONFLICT DO NOTHING` alone is insufficient unless conflict means exact duplicate.
9. **Mutable snapshot confusion.** A digest referenced by a receipt remains valid evidence for old bytes even when a fixed path is overwritten, but naive consumers may fetch current bytes. Migration must not treat current mutable snapshots as historical ledger inputs.
10. **Privacy and strategy leakage.** Raw marketplace evidence can contain item, price, account, or strategy data. Public fixtures and schema tests must use synthetic values; raw evidence retention needs an owner-approved private location.
11. **Storage architecture mismatch.** This repository is currently file/Git-centric in public evidence, while Skinshift uses Postgres. Introducing a database changes backup, locking, deployment, corruption recovery, and observability requirements.
12. **Multi-service ownership.** Buy-order monitoring, auto buying, listing, trade acceptance, and PnL reporting can all observe overlapping events. Without one owner for ledger writes, two services could mint different keys for the same economic event.

## Failure cases to design for

1. Timeout or connection failure after a mutating request may have reached the marketplace.
2. Process kill, power loss, disk-full failure, or failed rename after dispatch but before outcome persistence.
3. Process kill after external success but before local ledger commit.
4. Ledger commit success followed by failure to update the operational projection.
5. Two workers or two retries racing the same logical operation.
6. Exact retry with the same key and payload.
7. Same key with changed price, item, account, marketplace, or operation type.
8. Marketplace reuse, reset, or reassignment of an external ID.
9. Manual or out-of-band account activity interleaved with bot activity.
10. Marketplace response says success but later verification cannot see the object.
11. Marketplace response is absent or malformed but the external ledger later shows the debit/credit.
12. Incomplete pagination or clock skew makes absence of evidence unreliable.
13. Trade reversal, sale cancellation, refund, partial fill, or fee correction after the original entry.
14. Corrupt, unknown-version, duplicate-key, or conflicting receipt/evidence input.
15. Redis or other volatile scheduler state loss while durable ledger state survives.
16. Restoring an old backup or rolling back a Git checkpoint that lacks newer barriers or ledger entries.
17. A mutable operational event is corrected while the money fact remains immutable.
18. Currency conversion differs between purchase cost, sale proceeds, fee, and external accounting export.

In every case the safe terminal state is either exact-confirmed, proven-not-sent/proven-not-completed, or still-ambiguous/blocked. Absence of evidence alone must not become permission to retry a money-moving operation.

## Offline test cases for any future implementation

Existing executable coverage already tests the public receipt stream: exact duplicates, conflicting duplicates, unknown schema versions, malformed and deeply nested JSON, duplicate object keys, missing/null/wrong types, integer boundaries, unicode/control characters, out-of-order ingestion, artifact path/run mismatch, and closed-schema extra fields. `tests/test_market_contracts.py` adds one synthetic operation-timeout reconciliation path, plus fee, identity, budget, snapshot, and read-only adapter contract checks. In a normal decrypted development checkout the receipt module command is:

```bash
python -X utf8 -m unittest tests.test_bid_sync_receipts -v
```

In a locked public checkout, `tests/__init__.py` is ciphertext, so module-package discovery is not a meaningful plaintext validation path.

Those tests do **not** test a money ledger, durable atomic operation persistence, database concurrency, or the complete crash/recovery matrix. A future implementation or hardening of the existing plaintext contract should add offline tests with synthetic data only:

| Test case | Required result |
| --- | --- |
| Persist intent before first dispatch | Request is not sent when intent persistence fails |
| Crash before dispatch | Restart sees intent as not sent or requires proof before retry |
| Crash after dispatch before response | Operation remains in-flight and cannot automatically retry |
| Exact retry same key/payload | Original result is returned; no second ledger row |
| Same key changed amount or subject | Conflict is recorded/raised and automation blocks |
| Concurrent duplicate inserts | Exactly one row exists; loser resolves exact/conflicting duplicate without an unclassified crash |
| External success, local commit failure | Reconciliation later inserts one ledger row or remains manual-review blocked |
| Ledger commit, projection failure | Projection rebuild reproduces the same state from durable facts |
| Missing external evidence | Operation stays blocked; absence is not treated as not completed |
| Marketplace ID reuse | Key scoping or payload hash detects conflict; no silent overwrite |
| Reversal after confirmed sale/purchase | Compensating signed entry; original row unchanged |
| Fee rounding boundary | Documented rounding mode and exact cent totals hold at one-cent, negative-adjustment, and maximum-integer boundary values |
| Float-like input | Rejected; no binary floating-point money math |
| Zero amount | Rejected under a nonzero ledger rule |
| Unknown currency or mixed units | Rejected before insert |
| Historical import rerun | Same rows, no duplicates, stable counts and sums |
| Conflicting historical import | Quarantined for review, not silently ignored |
| Corrupt primary state with valid backup | Backup recovery preserves barriers; no unguarded empty state |
| Restored stale backup | Newer ledger/intent evidence blocks automatic retry |
| Unknown receipt schema | Fail closed without inspecting unknown fields |
| Redaction fixture | No item names, prices, account identifiers, strategy text, tokens, cookies, or credentials appear in public artifacts |

Tests should run against temporary directories and an ephemeral database, with fake clocks and mocked marketplace responses. They must not sign in, scan live marketplaces, place bids, buy, sell, list, accept trades, or move money.

## Migration experiment, if the owner approves one later

A safe next research step would be an offline prototype only:

1. Define a synthetic ledger schema and redacted fixture set in plaintext.
2. Generate fake historical operations covering exact duplicate, conflicting duplicate, crash windows, reversal, rounding, and incomplete evidence.
3. Run the migration twice and prove identical counts, sums, digests, and quarantine output.
4. Run concurrent insertion tests and prove one row per logical operation.
5. Publish only synthetic schemas, counts, hashes, and failure matrix results.

That experiment requires no live marketplace and no decrypted production data. Mapping real encrypted state is a separate owner-approved task.

## Recommendation

Do not migrate runtime behavior from this note. Adopt the comparison as a design constraint for future work: keep the existing anonymous receipt contract for evidence compatibility, keep ambiguous writes fail-closed, and require any future money ledger to be append-only, integer-cent, payload-conflict-aware, and keyed before the first mutating request. Skinshift demonstrates a strong database enforcement pattern, but its check-then-insert and silent-conflict importer shapes should be improved rather than copied verbatim.

## Owner questions

1. Should a future ledger be file/Git-based to match current public architecture, or is a relational database such as Postgres acceptable as a required service?
2. Which services would own ledger writes: buy-order monitor, auto buyers, auto listers, trade acceptor, PnL reporting, or a separate reconciliation service?
3. Which marketplaces provide stable external transaction/listing/trade IDs, and which accept client-supplied idempotency keys?
4. Should raw marketplace evidence stay encrypted/private with only redacted digests in public artifacts?
5. Should historical activity be backfilled, started from a ledger epoch with a signed opening balance, or excluded from the first ledger?
6. What exact rounding and currency-conversion policy should govern purchase cost, sale proceeds, marketplace fees, reversals, and adjustments?
7. Should ambiguous marketplace writes remain manually resolved forever, or should any positive marketplace evidence ever release them automatically?
