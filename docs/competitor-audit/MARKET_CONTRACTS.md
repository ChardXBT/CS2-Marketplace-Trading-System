# Cross-market safety contracts

This package provides provider-neutral contracts for offline planning, read-only discovery, and guarded external operations.

## Safe flow

1. Normalize an item into `CanonicalItem`.
2. Normalize prices into `MinorMoney` or a `FeeSchedule` result.
3. Reject stale, thin, invalid, or illiquid comparisons with `confidence_price`.
4. Admit reads through `ProviderBudget`.
5. Create one `OperationLedger` record per external intent.
6. Reconcile an ambiguous or server-error result before any retry.
7. Capture `ContractSnapshot` shapes before enabling a provider write path.

The package is deliberately write-free for Rust, TF2, and Dota. Their adapters normalize public inventory-shaped data only. Provider blocks, CAPTCHA signals, session expiry, and rate limits must stop the operation.

## Invariants

- Identity includes game app id and variant-sensitive attributes.
- Money arithmetic uses integer minor units and explicit currency metadata.
- Fee inversion is exact only after a forward calculation matches the requested total.
- A provider budget is scoped to one account. It never rotates identity to evade a limit.
- An ambiguous operation is not eligible for duplicate submission.
- Contract snapshots store types and field shapes, not response values.
