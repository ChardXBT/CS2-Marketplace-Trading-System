# Valve-style increment inversion review

Research date: 2026-12-03. Scope: offline arithmetic and Valve's public static `economy_common.js` text only. This document uses synthetic integer minor units; it contains no live prices, target prices, caps, credentials, authenticated responses, account data, or trading instructions.

## Evidence boundary

The public source evaluated for this review was:

```text
https://community.fastly.steamstatic.com/public/javascript/economy_common.js
size: 7,676 bytes
SHA-256: 34dc3c7105886e81679ec7d32b75b2536ead2cb2b21c64021f9c6f254e9be360
```

The reviewed public functions were `ToValidMarketPrice`, `CalculateSingleFee`, `GetPurchasePrice`, and `GetListingPriceFromTotal`. The synthetic no-cap schedule used market minimum `1`, publisher rate `1/10`, platform rate `1/20`, and integer buyer totals from `3` through `10,000` inclusive. Increments `2` through `101` were enumerated exhaustively; oversized edge increments `200`, `500`, `1000`, `5000`, and `10000` were also checked.

This is a companion fixture document to the fee/units review. It does not edit runtime pricing, marketplace code, caps, account data, workflows, or live bot behavior.

## Method

For a positive integer price, the public normalization shape is:

```text
if price <= market_minimum: return market_minimum
if price <= increment: return increment
if increment > 1: round price to the nearest increment, with exact halves upward
otherwise: return price
```

With market minimum `1`, the canonical positive valid prices are therefore `1` and positive multiples of the increment. Forward reachability was independently enumerated over those canonical bases. A buyer total is **reachable** when at least one canonical base produces it exactly. An inversion result is **exact** only when rerunning the forward calculation on the returned candidate produces the requested total.

The exact-rational model uses integer arithmetic for fee floors, nearest-increment normalization, and the inverse initial division. The JavaScript-shaped comparison uses IEEE-754 doubles for the public initial division and fee multiplication shape. The direct public-code probe VM-evaluates the fetched `economy_common.js`; its instrumented loop is checked against the actual public `GetListingPriceFromTotal` candidate for every enumerated case.

## Reachability and inverse verification

Exact integer/rational enumeration, selected increments. Each row covers the same 9,998 buyer totals (`3`-`10,000` inclusive):

| Increment minor units | Reachable totals | Unreachable totals | Inverse forward-verified exact | Reachable but inverse missed | Exact terminations | Overshoot breaks | Loop exhaustions | Max upward correction steps |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 4,349 | 5,649 | 4,349 | 0 | 3,917 | 6,081 | 0 | 1 |
| 3 | 2,899 | 7,099 | 2,899 | 0 | 2,899 | 7,099 | 0 | 2 |
| 4 | 2,175 | 7,823 | 2,175 | 0 | 1,959 | 8,039 | 0 | 1 |
| 5 | 1,740 | 8,258 | 1,740 | 0 | 1,739 | 8,259 | 0 | 2 |
| 10 | 870 | 9,128 | 870 | 0 | 776 | 9,222 | 0 | 1 |
| 20 | 435 | 9,563 | 435 | 0 | 384 | 9,614 | 0 | 1 |
| 39 | 224 | 9,774 | 224 | 0 | 204 | 9,794 | 0 | 2 |
| 40 | 218 | 9,780 | 217 | 1 | 187 | 9,811 | 0 | 1 |
| 50 | 175 | 9,823 | 174 | 1 | 150 | 9,848 | 0 | 2 |
| 100 | 88 | 9,910 | 87 | 1 | 71 | 9,927 | 0 | 2 |
| 101 | 87 | 9,911 | 86 | 1 | 74 | 9,924 | 0 | 2 |
| 200 | 45 | 9,953 | 44 | 1 | 32 | 9,966 | 0 | 2 |
| 500 | 18 | 9,980 | 17 | 1 | 7 | 9,991 | 0 | 1 |
| 1000 | 9 | 9,989 | 8 | 1 | 1 | 9,997 | 0 | 0 |
| 5000 | 1 | 9,997 | 1 | 0 | 1 | 9,997 | 0 | 0 |
| 10000 | 1 | 9,997 | 1 | 0 | 1 | 9,997 | 0 | 0 |

Aggregate exact-rational results:

| Increment set | Cases | Reachable | Unreachable | Inverse exact | Inverse non-exact | Reachable but inverse missed | Unreachable but inverse exact |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2-101 exhaustive | 999,800 | 36,559 | 963,241 | 36,497 | 963,303 | 62 | 0 |
| 2-101 plus oversized edges | 1,049,790 | 36,633 | 1,013,157 | 36,568 | 1,013,222 | 65 | 0 |

For increments `2` through `39`, every reachable total in the bounded domain was found and forward-verified by the inversion loop. For each increment `40` through `101`, exactly one reachable total in the bounded domain was missed. The oversized checks repeat the same miss at increments `200`, `500`, and `1000`; increments `5000` and `10000` have their corresponding triple-increment total outside the bounded buyer-total domain.

## Named termination examples

`correction steps` below counts only upward increment corrections. The overshoot branch subtracts one increment and stops without recounting that subtraction as an upward correction.

| Increment | Buyer total | Public-shape path | Returned candidate | Forward verification | Classification |
| ---: | ---: | --- | ---: | ---: | --- |
| 2 | 82 | initial guess `71`; normalized base `72` calculates `84`; overshoot branch returns `70` | 70 | 82 | exact only after forward verification |
| 40 | 120 | initial guess `104`; normalized base `120` calculates `200`; overshoot branch returns `80` | 80 | 160 | reachable total missed |
| 100 | 300 | initial guess `260`; normalized base `300` calculates `500`; overshoot branch returns `200` | 200 | 400 | reachable total missed |
| 1000 | 3000 | initial guess `2608`; normalized base `3000` calculates `5000`; overshoot branch returns `2000` | 2000 | 4000 | reachable total missed |

The first row is important even though it is exact: `overshot_break` is a loop-termination class, not a final exactness class. The final candidate must still be forward-verified.

No loop exhaustion occurred in the enumerated domain. In the direct public JavaScript probe across all 1,049,790 cases, termination counts were `33,541` exact, `1,016,249` overshoot breaks, and `0` loop exhaustions. Upward correction-step counts were `585,138` zero-step, `459,770` one-step, and `4,882` two-step cases; the maximum was `2`. The instrumented candidate differed from the actual public `GetListingPriceFromTotal` result in `0` cases.

## Reachable-total miss mechanism

The increment-40 example generalizes the boundary mechanism. For synthetic increment `I >= 40` under the no-cap `10% + 5%` schedule:

1. At base `I`, both raw fee components are at least two minor units and below `I`, so each normalizes upward to `I`; the buyer total `3I` is reachable.
2. The inverse initial guess for `3I` is approximately `2.609I`, which nearest-increment normalization rounds to `3I`.
3. At base `3I`, both fee components again normalize to `I`, so forward verification calculates `5I`.
4. The inversion loop sees the overshoot, subtracts only one increment, stops, and returns `2I`.
5. Forward verification at `2I` calculates `4I`, not `3I`; the loop never considers the reachable base `I`.

This is an early overshoot-break miss, not loop exhaustion. It is a behavioral fixture for the public browser-code shape, not a proposed runtime pricing rule.

## JavaScript floating division versus exact rational inversion

The exact rational inverse initial guess is `floor(total * 20 / 23)`. The public JavaScript-shaped expression evaluates `total / (1.0 + 0.10 + 0.05)` in IEEE-754 doubles. The double sum is slightly above the exact `1.15`, so totals whose exact quotient is an integer can receive an initial guess one lower.

Across the exhaustive increment set `2`-`101` and buyer totals `3`-`10,000` (999,800 cases):

| Comparison | Count |
| --- | ---: |
| Initial guess differences | 43,400 |
| Correction-step or termination-class differences | 1,499 |
| Returned candidate differences | 93 |
| Exact-versus-unreachable outcome differences | 0 |
| Same-base forward calculation differences | 0 |

Named examples:

- Increment `3`, total `23`: JavaScript-shaped initial guess `19` versus exact-rational `20`; the JavaScript-shaped path takes one upward correction while the exact path takes zero. Both return the same non-exact candidate `18` with forward total `20`.
- Increment `7`, total `69`: JavaScript-shaped initial guess `59` and candidate `49` (forward `63`) versus exact-rational initial guess `60` and candidate `56` (forward `70`). Both are non-exact for total `69`, so the exactness outcome is unchanged.

Within this bounded domain, binary floating division changed some initial guesses, iteration paths, and a small number of returned non-exact candidates, but did not change any exact-versus-unreachable classification or any same-base forward result.

## Fixture requirements

Any offline inverse implementation or fixture consumer should encode these requirements explicitly:

1. Separate loop termination (`exact`, `overshot_break`, `loop_exhaustion`) from final forward-verification exactness.
2. Include increment-boundary cases `39` and `40`; the first reachable-total miss appears at synthetic increment `40` in this schedule.
3. Include named reachable-miss cases `(increment, total) = (40,120)`, `(100,300)`, and `(1000,3000)`.
4. Include the exact-after-overshoot case `(increment, total) = (2,82)` so an overshoot termination is not automatically labeled unreachable.
5. Include huge-increment edge cases and totals at the lower bound `3`.
6. Never treat the returned candidate as exact without rerunning the forward calculation.
7. If exact inversion is required rather than browser-compatible inversion, use an explicit independent search or proof-bound implementation; do not silently inherit the three-step browser loop behavior.

## Owner decisions needed

1. Should runtime/policy code ever mimic the public browser inversion loop for increments greater than one, or should it require an independent exact search with forward verification?
2. When a desired buyer total is unreachable or missed by browser-compatible inversion, should policy reject it, choose a lower attainable total, choose a higher attainable total, or require human review?
3. Should these increment fixtures remain a separate public companion document or be folded into the broader fee/units review after that review lands?

## Reproduction

Offline commands used for the repository-local evidence:

```bash
python tools/valve_increment_inversion.py
python -X utf8 -m unittest discover -s tests -p 'test_valve_increment_inversion.py'
curl -fsSL --compressed --max-time 30 -o /tmp/economy_common.js \
  https://community.fastly.steamstatic.com/public/javascript/economy_common.js
node tools/valve_public_increment_probe.js /tmp/economy_common.js
```

The Python probe performs independent exact rational forward reachability and inversion. The Node probe performs no network access; it evaluates only the already-fetched public static file with synthetic inputs.

## Non-goals and safety boundaries

This review did not sign in, inspect secrets, use live marketplace data, place or accept trades, list or delist items, move money, change prices or caps, run live bots, bypass anti-bot controls, or modify runtime marketplace code. All amounts are bounded synthetic integer minor units chosen to exercise arithmetic behavior.
