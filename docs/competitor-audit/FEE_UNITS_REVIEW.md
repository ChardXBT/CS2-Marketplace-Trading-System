# Fee and units review

Research date: 2026-12-02; rechecked against the current default branch and public static source on 2026-12-11. Scope: read-only public research plus plaintext repository code/docs. This document is provider-neutral, contains no live prices, target prices, caps, credentials, authenticated responses, or account data, and does not authorize any live trading behavior.

## Repository evidence boundary

`AGENTS.md`, the runtime monitor modules, listing configuration, and most tests in this checkout are git-crypt ciphertext (they start with the `GITCRYPT` blob header). They were not decrypted or inspected. At the original research date, the readable plaintext surfaces reviewed were the root `README.md`, plaintext GitHub workflows, `docs/BID_SYNC_RECEIPTS.md`, `src/bid_sync_receipts/contract.py`, `tools/bid_sync_receipt_contract.py`, `tests/test_bid_sync_receipts.py`, `tests/test_python_version_docs.py`, and anonymous bid-sync fixtures.

The 2026-12-11 recheck includes the plaintext `src/market_contracts/` package and `tests/test_market_contracts.py` now present on the default branch. `src/market_contracts/money.py` implements integer minor-unit money, rational fee components, binary-search inversion with forward verification, and conservative confidence pricing. That implementation was included in the gap review below. Its presence does **not** prove that the encrypted runtime monitor uses it or that any live write path is integrated with it.

Findings from the plaintext review:

- At the original research time, no plaintext production fee calculation or cross-provider money normalization implementation was available to audit. That is now historical scope, not a current-default-branch claim.
- The current plaintext market-contract package implements part of this contract, but runtime integration remains encrypted and unaudited in this checkout.
- The README says a separate CSFloat auto-buyer reports purchase price in cents and a separate Skins.com lister uses decimal precision arithmetic. Those are documentation claims about other services, not verifiable implementation evidence in this repository.
- The public bid-sync receipt contract intentionally excludes item prices and thresholds from receipts. Its integer checks are metadata safety checks, not a money contract.
- Because the default `.gitattributes` rule encrypts new files, this exact file is explicitly marked plaintext so the public research remains reviewable. It must remain strategy-free.

## Public evidence reviewed

Primary sources:

| Source | Evidence used here |
| --- | --- |
| Valve's public [`economy_common.js`](https://community.fastly.steamstatic.com/public/javascript/economy_common.js), captured 2026-12-02 (HTTP 200, 7,676 bytes, SHA-256 `34dc3c7105886e81679ec7d32b75b2536ead2cb2b21c64021f9c6f254e9be360`) | In that dated capture, `ToValidMarketPrice`, `CalculateSingleFee`, `GetPurchasePrice`, `GetListingPriceFromTotal`, and `GetItemPriceFromTotal` defined the browser-side fee rounding and inversion shape. The CDN object is unversioned: a 2026-12-11 recheck returned 5,031 bytes with SHA-256 `673a5f3f68037982140bb83d6298a97c04858d33065464a51fee127eeb950f43`, containing `ToValidMarketPrice`, `CalculateFee`, `GetTotalWithFees`, and `GetItemPriceFromTotal` but not the cap-bearing `CalculateSingleFee`/`GetListingPriceFromTotal` pair. Treat both as dated captures, not proof of current behavior. The captures use fallback rates `0.10` and `0.05`; treat actual rates as versioned wallet/fee inputs, not universal constants. |
| [Skinport Items API](https://docs.skinport.com/items) | REST examples use decimal numeric price fields such as `26.01` with an explicit currency code. |
| [Skinport live sale feed](https://docs.skinport.com/websocket/sale-feed) | The documentation explicitly says feed prices are cents and gives `salePrice: 7903` as `79.03 EUR`. |
| [CSFloat API reference](https://docs.csfloat.com/) | Listing examples use integer prices, and `min_price`/`max_price` query parameters are documented as cents. |

Secondary public analyses used as leads, not as sole authority:

- [CS2 Skin Prices: Steam Market fee calculator](https://cs2skinprices.com/trading/steam-market-fee-calculator) describes Valve's independent per-component rounding, exact inversion, cheap-item minimums, and unreachable buyer prices.
- [wati.dev: Steam Market Fee Calculator](https://wati.dev/steam-market-fee-calculator/) independently explains why dividing by `1.15` or multiplying by `0.85`/`0.87` is not exact.
- [StrikePot: skin prices in cents, decimals and feeds](https://strikepot.com/blog/skin-price-data-units-cents) describes the hundredfold unit error when decimal REST fields and integer feed fields are compared raw.
- [CS2Cap core concepts](https://cs2cap.com/docs/core-concepts) is another public example of a minor-unit contract: integer smallest currency units, with explicit warnings not to treat them as major units.

## Provider-neutral money contract

Use this contract for any new cross-provider comparison, analytics record, fixture, or fee implementation. It is a documentation contract, not a live pricing policy.

### Canonical money value

Every monetary value must normalize to:

```text
minor_amount: integer
currency: ISO 4217 alphabetic code
minor_unit_exponent: integer
```

For USD and EUR, `minor_unit_exponent` is normally `2`, so `7903` means `79.03`. The exponent is part of the contract because not every currency uses two decimal places.

Required provenance beside the canonical value:

```text
provider_interface: versioned interface or fixture identifier
field_name: exact source field
raw_value: exact input token or integer before normalization
raw_unit: major_units | minor_units | other documented unit
price_type: ask | bid | completed_sale | reference | payout_estimate | other documented type
observed_at: source timestamp or ingestion timestamp
quantity_basis: per_item | total | unknown
```

Rules:

1. Never infer the unit from the provider name alone. The unit belongs to the interface and field.
2. Parse decimal major units as decimal text or exact decimal numbers, never through binary floating point. Reject fractional minor units instead of silently rounding them.
3. Reject missing, mixed, or mismatched currencies. Do not compare or subtract values across currencies without an explicit, separately recorded FX policy.
4. Never rescale by heuristic magnitude. A large integer can be a valid high price, an identifier, a quantity, or minor units; only documented field metadata may select the scale.
5. Preserve the raw value and applied scale so a bad conversion can be replayed and audited.
6. Do not treat equal normalized amounts as equivalent observations unless price type, identity, quantity basis, and observation time also match.
7. Keep internal arithmetic in integer minor units. Convert to decimal display strings only at the presentation boundary.
8. If a JSON wire contract can cross JavaScript or other IEEE-754 consumers, keep money integers within the contract's safe range or encode them as decimal strings. The existing bid-sync receipt limit of `2^53 - 1` is a useful metadata precedent but is not itself a money policy.

### Fee schedule contract

A fee schedule must be versioned and explicit:

```text
fee_schedule_version
effective_at / source_retrieved_at
currency and minor_unit_exponent
price_increment_minor
market_minimum_minor
components[]:
  component_id
  rate_numerator / rate_denominator
  calculation_base
  rounding_mode
  minimum_minor
  maximum_minor or null
  application_order
buyer_total_formula
inversion_rule
```

Required behavior:

1. Each fee component declares what base it applies to, its rounding mode, its minimum, its optional cap, and its ordering.
2. Forward calculation returns the buyer total and a complete integer-minor fee breakdown.
3. Inverse calculation returns a candidate seller/net amount plus a forward-verification result. It must never be treated as exact until the forward calculation is rerun.
4. If no exact inverse exists, the result must be explicitly `unreachable` or otherwise non-exact; do not silently use a nearby value.
5. Rates are inputs to a versioned schedule. Do not hard-code one provider's current rate as a universal marketplace constant.
6. Implement percentage math with integer rational arithmetic where possible, for example `(base * rate_numerator) // rate_denominator` for floor rounding. This avoids binary floating-point drift while preserving the documented rounding mode.
7. Never estimate net payout as `buyer_total * 0.87`, `buyer_total / 1.15`, or any other single complementary percentage when minimums, per-component rounding, increments, or caps apply.

## Valve/Steam Community Market rounding model

The dated 2026-12-02 public Valve browser capture used integer minor units and these core operations. Names are paraphrased into pseudocode; check the source before implementing because the CDN file is unversioned and did change by the 2026-12-11 recheck.

```text
valid_price(n):
    if n <= market_minimum: return market_minimum
    if n <= increment: return increment
    if increment > 1: round n to the nearest increment
    return n

single_fee(base, rate, cap):
    raw = floor(base * rate)
    fee = valid_price(raw)
    if cap > 0: return min(cap, fee)
    return fee

forward_total(base):
    normalized_base = valid_price(base)
    return normalized_base
         + single_fee(base, publisher_rate, publisher_cap)
         + single_fee(base, platform_rate, platform_cap)
```

The use of the original `base` inside both fee calls mirrors the dated public capture; new implementation fixtures should use already-valid integer inputs so the distinction cannot hide a normalization bug. For the common two-decimal USD interpretation discussed in public CS2 analyses, the platform rate is 5%, the publisher/game rate is 10%, both minimums are one cent, and the increment is one cent. Under that schedule, for valid integer `net_cents`:

```text
steam_fee = max(1, floor(net_cents * 5/100))
game_fee = max(1, floor(net_cents * 10/100))
buyer_total = net_cents + steam_fee + game_fee
```

### Browser-loop inversion shape

Valve's dated inverse path is not just `floor(total / 1.15)`. The generalized cap-bearing shape in that capture is:

```text
initial_guess = floor(buyer_total / (1 + publisher_rate + platform_rate))
max_base = buyer_total - 2 * market_minimum
base = valid_price(min(initial_guess, max_base))

platform_fee = single_fee(base, platform_rate, platform_cap)
platform_capped = platform_cap > 0 and platform_fee >= platform_cap
publisher_fee = single_fee(base, publisher_rate, publisher_cap)
publisher_capped = publisher_cap > 0 and publisher_fee >= publisher_cap

if platform_capped != publisher_capped:
    if platform_capped:
        base = floor((buyer_total - platform_fee) / (1 + publisher_rate))
        publisher_fee = single_fee(base, publisher_rate, publisher_cap)
        publisher_capped = publisher_cap > 0 and publisher_fee >= publisher_cap
    if publisher_capped:
        base = floor((buyer_total - publisher_fee) / (1 + platform_rate))
        platform_fee = single_fee(base, platform_rate, platform_cap)
        platform_capped = platform_cap > 0 and platform_fee >= platform_cap

if platform_capped and publisher_capped:
    base = buyer_total - (platform_fee + publisher_fee)

repeat up to 3 times:
    calculated = forward_total(base)
    if calculated == buyer_total: return base exactly
    if calculated < buyer_total: base += increment
    otherwise:
        base -= increment
        stop

return max(market_minimum, base) as a candidate requiring forward verification
```

When neither fee has a positive cap, the cap branch is inactive and the shape reduces to: initial division guess, clamp to `buyer_total - 2 * market_minimum`, valid-price normalization, at most three forward-checked increment steps, then return the candidate. Since no public cap values were needed for this review, fixtures should cover the branch structure generically rather than inventing provider cap amounts.

Critical requirement: after inversion, always rerun `forward_total(candidate)`. If it differs from the desired buyer total, the candidate is non-exact. That alone does **not** prove the desired total is unreachable: the three-step browser loop can miss a reachable total, especially when the increment is greater than one minor unit or cap branches assign an unnormalized base. Named synthetic example: with increment `40`, buyer total `120` is reachable from base `40`, yet the browser loop returns candidate `80`, whose forward total is `160`. Cap branches can also produce a noncanonical candidate that forward-verifies even though no canonical valid base does; for example, synthetic increment `2`, total `42`, publisher cap `1`, and no platform cap returns candidate `39`, whose forward total is `42`. An independent exhaustive/proof-bound search is required before labeling a total unreachable in those generalized cases. The one-cent, no-cap examples below were checked by forward enumeration as well as inversion.

### Independently recomputed Valve-style examples

All examples are synthetic integer cents under the two-component schedule above. They are not market prices or configured caps.

Forward examples:

| Net to seller (cents) | Steam/platform fee | Game/publisher fee | Buyer total | Notes |
| ---: | ---: | ---: | ---: | --- |
| 1 | 1 | 1 | 3 | both minimums bind |
| 8 | 1 | 1 | 10 | raw percentage fees round below one cent |
| 22 | 1 | 2 | 25 | components round independently |
| 87 | 4 | 8 | 99 | floor rounding leaves total below 100 |
| 100 | 5 | 10 | 115 | exact no-rounding case |
| 870 | 43 | 87 | 1000 | floor of 43.5 is 43 |
| 8697 | 434 | 869 | 10000 | exact inversion target example |

Inverse examples:

| Desired buyer total | Inversion candidate | Forward verification | Classification |
| ---: | ---: | ---: | --- |
| 3 | 1 | 3 | exact |
| 21 | 19 | 21 | exact |
| 22 | 19 | 21 | unreachable; do not silently accept |
| 23 | 20 | 23 | exact |
| 100 | 88 | 100 | exact |
| 115 | 100 | 115 | exact |
| 1000 | 870 | 1000 | exact |
| 1998 | 1739 | 1998 | exact |
| 1999 | 1739 | 1998 | unreachable |
| 2000 | 1739 | 1998 | unreachable |
| 2001 | 1740 | 2001 | exact |
| 10000 | 8697 | 10000 | exact |

Independent recomputation with the same forward rules found 37 unreachable cent values in the inclusive `$0.03`-`$3.00` buyer-total domain, starting at 22, 33, 44, and 45 cents. In the inclusive `$0.03`-`$50.00` domain, 649 of 4,998 cent values are unreachable; in `$0.03`-`$100.00`, 1,301 of 9,998 are unreachable. These are arithmetic properties of the synthetic schedule, not live market observations.

## Skinport unit mismatch example

The public Skinport documentation itself demonstrates why provider-name-based normalization is unsafe:

| Input | Documented representation | Canonical minor units |
| --- | --- | ---: |
| synthetic REST-shaped decimal value `79.03` with currency `EUR` | major units | 7903 |
| documented sale-feed example `salePrice: 7903` with currency `EUR` | minor units | 7903 |
| incorrect raw comparison `7903 / 79.03` | mixed units | false 100x difference |

This is a representation exercise only; it does not claim the two public examples describe the same real item or event. A correct normalizer must also keep the price type separate: current ask, completed sale, suggested/reference price, and payout estimate are not interchangeable.

## Fixture checklist

Before relying on any implementation or consumer of fee-adjusted cross-provider prices, add offline fixtures for these cases. Fixtures must use synthetic item names and amounts, not live targets, account data, configured caps, or private market observations. Checked items are covered by the plaintext `tests/test_market_contracts.py` suite in this revision; unchecked items remain gaps or owner decisions.

### Money normalization fixtures

- [x] Decimal major-unit input `"79.03"` with exponent 2 normalizes to integer `7903`.
- [x] Integer minor-unit input `7903` with exponent 2 remains `7903` without a second division.
- [x] Decimal input `"0.001"` with exponent 2 is rejected as fractional minor units rather than silently rounded.
- [x] Missing, malformed, lowercase, or non-ASCII currency, null, boolean, NaN, infinity, negative amounts where invalid, binary floats, and non-numeric strings fail closed. Cross-currency comparison remains impossible unless explicit FX/provenance support is added.
- [x] A zero-decimal currency exponent and a three-decimal currency exponent are represented explicitly rather than assuming every currency uses cents.
- [x] A large valid price-like integer is not rescaled by magnitude heuristics.
- [x] JSON boundary behavior is explicit: either safe-integer limits are enforced or decimal-string encoding is required.
- [x] Raw value, field name, interface version, unit, currency, price type, quantity basis, and timestamp survive normalization for replay.

### Fee forward-calculation fixtures

- [x] Both one-minor-unit minimums bind at net 1, producing total 3 in the Valve-style example.
- [x] Independent floor rounding is visible at net 22, 87, and 870.
- [x] An exact no-rounding case at net 100 produces total 115.
- [x] Optional fee caps are tested for platform-only, publisher-only, both-capped, and uncapped configurations without inventing real provider cap values.
- [x] Increment rounding is tested for a synthetic increment greater than one minor unit.
- [x] A zero or disabled fee component is distinct from a minimum-fee component.
- [x] Every result includes a full integer-minor breakdown rather than only a net total.

### Inverse-calculation fixtures

- [x] Exact targets 3, 21, 23, 100, 115, 1000, 1998, 2001, and 10000 verify forward after inversion under the synthetic Valve-style schedule.
- [x] Unreachable targets 22, 1999, and 2000 are reported as non-exact after forward verification.
- [ ] Candidate selection for an unreachable target is explicit owner policy: lower attainable value, higher attainable value, or rejection/human review.
- [x] Inversion never uses only `total / 1.15`, `total * 0.87`, or another complementary-percentage shortcut.
- [x] Cap-binding inversion has a forward-verification fixture. Generalized browser-loop cap-branch behavior remains a research fixture gap, not runtime policy.
- [x] The minimum and increment must be positive integers. A buyer total below the minimum is non-exact. No upper price limit is defined.

### Cross-provider comparison fixtures

- [x] Skinport-style REST decimal `79.03` and feed integer `7903` normalize to the same amount only because their documented units differ.
- [x] A raw 100x mismatch is detected as a unit/provenance failure, not interpreted as a profitable spread.
- [x] Equal amounts with different price types (`ask` versus completed sale versus reference) are not treated as interchangeable.
- [x] Per-item and total-quantity amounts are not compared without quantity normalization.
- [x] Comparisons reject stale or future observations.
- [x] Values in different currencies remain incomparable unless an explicit FX conversion fixture and rounding rule exist.
- [x] CSFloat-style integer-cent examples are parsed as minor units and never re-divided by 100.

## Offline implementation for issues #159, #160 and #161

\`MoneyObservation\` retains the exact source field, version, item identity, unit, amount and timestamp. Its JSON representation uses decimal strings for the raw value and canonical minor amount. Replay recomputes the canonical amount. A source must supply its documented unit. A contradiction between raw and canonical amounts, or a unit change for the same versioned field, fails validation. A ratio alone cannot establish a unit error. The comparison checks currency, exponent, identity, price type, quantity basis and freshness. It performs no FX or quantity conversion.

\`FeeSchedule\` uses the market minimum and larger integer multiples of the increment as canonical bases. It rejects noncanonical forward inputs. Each fee is floored independently, respects its explicit minimum, and remains zero when that result is zero. Positive fees use the market minimum and nearest increment with half steps rounded up. Caps apply last. Forward totals strictly increase as the base increases because each fee is nondecreasing. This permits an independent binary search over canonical bases with a final forward check. The synthetic increment of 40 and total of 120 resolve to base 40. The search avoids the browser loop described above.

\`confidence_price\` accepts either a schedule or the existing single rational fee. It rejects a fractional median or an unreachable total and returns no net amount. With a 10% fee, base 909 gives 999 and base 910 gives 1001. A total of 1000 therefore has no inverse. The old estimate of 900 would produce only 990. A total of 1100 resolves exactly to 1000. No nearby total is selected for payment.

These fixtures exercise the public contract only. They do not connect to a marketplace or change runtime prices, caps, accounts or automation.

## Owner decisions needed

1. Integer minor units plus currency/exponent are already the canonical representation in the plaintext market-contract package. Should the owner make that representation mandatory for every new cross-provider pricing consumer, including encrypted runtime integrations?
2. When a buyer-visible total is unreachable after exact inversion, should the policy choose the lower attainable total, the higher attainable total, or reject and require human review? This must not be decided ad hoc inside pricing code.
3. Should provider fee schedules be static versioned configuration, fetched versioned metadata, or manually confirmed operator input with an effective date?
4. Which currencies and minor-unit exponents are in scope for the first implementation: only USD/EUR-style two-decimal currencies, or the full provider-supported currency list?
5. Some Valve-style examples are now public plaintext fixtures. Should remaining provenance, increment, cap-branch, and provider-interface fixtures also be public, or should they remain private until reviewed?
6. Is the exact-file plaintext exception for `docs/competitor-audit/FEE_UNITS_REVIEW.md` acceptable, or should the owner instead define a broader public `docs/competitor-audit/` plaintext policy?

## Non-goals and safety boundaries

This review did not sign in, place or accept trades, list or delist items, change prices or caps, run live bots, bypass anti-bot controls, inspect secrets/cookies/browser profiles, or use authenticated marketplace data. It does not validate current provider behavior beyond the cited public documentation and static public code. Any implementation must remain dry-run/fixture-only until the owner answers the policy questions above and reviews exact fixtures.
