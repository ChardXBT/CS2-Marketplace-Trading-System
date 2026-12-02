# Upgrade backlog — CS2-Marketplace-Trading-System

## P0

1. **Intent reconciliation.** Add a durable operation id, request fingerprint, provider response class, and reconciliation deadline to every external write. On timeout or 5xx, reconcile before retrying. Use the existing state-machine and receipt conventions in this repository.
2. **Provider budget contract.** Record remaining quota, Retry-After, cache TTL, and circuit state per provider and account. Stop on a provider block. Do not rotate identities to evade a limit.
3. **Evidence gate.** Require current item identity, account identity, fee calculation, and expected direction before a live mutation. Keep dry-run and live modes mutually exclusive.

## P1

4. **Canonical item model.** Add app id, market hash name, asset id, variant/style, attributes, float/paint data where applicable, tradability, and source timestamp.
5. **Confidence pricing.** Combine fee-adjusted prices, liquidity, age, and comparable count. Reject thin or stale comps.
6. **Contract snapshots.** Store sanitized provider response shapes and selector/route checks. Alert on drift before enabling writes.

## P2

7. **Read-only Rust, TF2, and Dota adapters.** Start with public inventory and price snapshots. Keep trade actions manual until the provider authorizes automation.
8. **Operations view.** Expose no-op, rate-limited, ambiguous, human-required, and stale-source states with correlation ids and retention-safe logs.

## Tests

- Unit-test fee rounding, liquidity floors, cursor/frontier termination, cache TTLs, and cooldown persistence.
- Replay sanitized 429, Retry-After, 5xx, timeout, duplicate, and changed-item fixtures.
- Verify that missing identity, stale pricing, CAPTCHA, session expiry, and provider terms blocks stop before mutation.

