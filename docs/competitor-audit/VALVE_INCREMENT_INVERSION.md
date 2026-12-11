# Valve-style increment inversion review

Research date: 2026-12-03. Scope: offline arithmetic and Valve's public static `economy_common.js` text only. This document uses synthetic integer minor units; it contains no live prices, target prices, caps, credentials, authenticated responses, account data, or trading instructions.

## Evidence boundary

The public source evaluated for this review was:

```text
https://community.fastly.steamstatic.com/public/javascript/economy_common.js
size: 7,676 bytes
SHA-256: 34dc3c7105886e81679ec7d32b75b2536ead2cb2b21c64021f9c6f254e9be360
```

The reviewed public functions were `ToValidMarketPrice`, `CalculateSingleFee`, `GetPurchasePrice`, and `GetListingPriceFromTotal`. The synthetic schedule used market minimum `1`, publisher rate `1/10`, platform rate `1/20`, and integer buyer totals from `3` through `10,000` inclusive. Increments `2` through `101` were enumerated exhaustively; oversized edge increments `200`, `500`, `1000`, `5000`, and `10000` were also checked.

Positive fee-cap values in this document are synthetic fixtures only. They were chosen to exercise cap branches and increment alignment; they are not inferred, claimed, or implied real provider cap values.

This is a companion fixture document to the fee/units review. It does not edit runtime pricing, marketplace code, caps, account data, workflows, or live bot behavior.

## Method

For a positive integer price, the public normalization shape is:

```text
if price <= market_minimum: return market_minimum
if price <= increment: return increment
if increment > 1: round price to the nearest increment, with exact halves upward
otherwise: return price
```

With market minimum `1`, the canonical positive valid prices are therefore `1` and positive multiples of the increment. Forward reachability was independently enumerated over those canonical bases. A buyer total is **canonically reachable** when at least one canonical base produces it exactly.

The separate arbitrary-positive-input model enumerates every positive integer `base_amt` from `1` through `10,000`, including integers that are not valid normalized market prices for the increment. A buyer total is **arbitrary-positive reachable** when at least one input in that bounded positive integer domain produces it exactly. Enumeration is ascending, so the recorded representative base is the lowest positive input producing a total when several inputs collide. This model answers a reachability question only; it does not make noncanonical inputs valid market prices or propose runtime use of them.

An inversion result is **forward-verified exact** when rerunning the forward calculation on the returned candidate produces the requested total, even if that candidate is not a canonical valid market price. That distinction matters only in capped branches: the public branch recalculation can assign an unnormalized integer base, after which the three-step increment loop preserves that noncanonical alignment. `GetPurchasePrice` normalizes the base component but calculates fees from the original `base_amt` argument, so a noncanonical candidate can forward-verify to a total that no canonical valid base produces.

The exact-rational model uses integer arithmetic for fee floors, nearest-increment normalization, initial division, cap-branch redivision, and forward reachability. The JavaScript-shaped comparison uses IEEE-754 doubles for the public initial division, fee multiplication, cap-branch redivision, and forward-reachability shape. The direct public-code probe VM-evaluates the fetched `economy_common.js`; its instrumented loop is checked against the actual public `GetListingPriceFromTotal` candidate for every enumerated inversion case, while its forward reachability uses the actual public `GetPurchasePrice` directly.

## Synthetic cap states

Nine cap states were enumerated for every increment. `I` means the synthetic increment being tested.

| Scenario | Publisher cap | Platform cap | Purpose |
| --- | ---: | ---: | --- |
| `uncapped-control` | 0 | 0 | no positive cap, control branch |
| `publisher-cap-1` | 1 | 0 | publisher-only capped branch at the market-floor boundary |
| `platform-cap-1` | 0 | 1 | platform-only capped branch at the market-floor boundary |
| `both-caps-1` | 1 | 1 | both-capped branch at the market-floor boundary |
| `publisher-cap-increment` | `I` | 0 | publisher transition at an increment-aligned cap |
| `platform-cap-increment` | 0 | `I` | platform transition at an increment-aligned cap |
| `both-caps-increment` | `I` | `I` | both fees transition at aligned caps |
| `publisher-cap-i-platform-cap-i-plus-1` | `I` | `I+1` | mixed aligned/unaligned caps |
| `publisher-cap-i-plus-1-platform-cap-i` | `I+1` | `I` | mixed unaligned/aligned caps |

Cap `0` follows the public uncapped fee path. Negative caps were regression-tested as the same uncapped path but were not part of the systematic positive-cap matrix. Across 105 increments, 9 scenarios, and 9,998 buyer totals per scenario, the capped-branch enumeration covered 9,448,110 cases.

## No-cap control results

Exact integer/rational enumeration, selected uncapped increments. Each row covers the same 9,998 buyer totals (`3`-`10,000` inclusive):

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

Aggregate uncapped exact-rational results:

| Increment set | Cases | Reachable | Unreachable | Inverse exact | Inverse non-exact | Reachable but inverse missed | Unreachable but inverse exact |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2-101 exhaustive | 999,800 | 36,559 | 963,241 | 36,497 | 963,303 | 62 | 0 |
| 2-101 plus oversized edges | 1,049,790 | 36,633 | 1,013,157 | 36,568 | 1,013,222 | 65 | 0 |

For uncapped increments `2` through `39`, every reachable total in the bounded domain was found and forward-verified by the inversion loop. For each uncapped increment `40` through `101`, exactly one reachable total in the bounded domain was missed. The oversized checks repeat the same miss at increments `200`, `500`, and `1000`; increments `5000` and `10000` have their corresponding triple-increment total outside the bounded buyer-total domain.

## Cap-branch exact-rational results

Across all 9,448,110 synthetic cap-state cases:

| Metric | Count |
| --- | ---: |
| Cases | 9,448,110 |
| Canonically reachable totals | 361,029 |
| Canonically unreachable totals | 9,087,081 |
| Inverse forward-verified exact | 369,797 |
| Inverse forward-verified non-exact | 9,078,313 |
| Canonically reachable but inverse missed | 760 |
| Canonically unreachable but inverse exact | 9,528 |
| Canonically unreachable but inverse exact and arbitrary-positive reachable | 9,528 |
| Canonically unreachable but inverse exact and not arbitrary-positive reachable | 0 |
| Forward-verified exact candidates with noncanonical alignment | 137,914 |
| Exact terminations | 363,308 |
| Overshoot breaks | 9,084,802 |
| Loop exhaustions | 0 |
| Maximum upward correction steps | 2 |

Initial cap-branch distribution in the exact-rational model:

| Initial branch | Cases |
| --- | ---: |
| Uncapped | 1,054,849 |
| Publisher-only capped | 2,324,281 |
| Platform-only capped | 2,226,250 |
| Both capped | 3,842,730 |

Increment `40` illustrates why all four branch states need fixtures. Across its nine scenarios (89,982 cases), canonical reachable totals summed to `2,143`; inverse forward-verified exact results summed to `2,210`; `74` inverse-exact results were canonically unreachable; and `7` canonically reachable totals were missed. Initial branch counts were `10,003` uncapped, `21,348` publisher-only, `20,658` platform-only, and `37,973` both-capped.

## Canonical versus arbitrary-positive-input reachability

The two forward-input models were enumerated separately for the same 105 increments, 9 synthetic cap states per increment, and 9,998 buyer totals per state. Counts below are scenario/total case counts, not distinct buyer totals: the same integer total can appear under many increments and cap states. The arbitrary-positive input side evaluated 9,450,000 positive integer `base_amt` inputs in the exact-rational model, the same number in the Python JavaScript-shaped comparison, and the same number in the direct public JavaScript forward path. Exact rational arithmetic, the JavaScript-shaped model, and the direct public forward path produced identical reachability classifications in this bounded domain.

| Reachability classification across 9,448,110 cases | Count |
| --- | ---: |
| Canonically reachable | 361,029 |
| Arbitrary-positive reachable | 377,906 |
| Reachable through both models | 361,029 |
| Canonical-only reachable | 0 |
| Arbitrary-positive-only reachable | 16,877 |
| Unreachable through either model | 9,070,204 |

Canonical-only reachability is expected to be zero because every canonical valid price is also a positive integer input. The nonzero arbitrary-positive-only count is the important separation: those totals are not attainable from a valid normalized market price in the synthetic model, but they are attainable when the raw `base_amt` argument is allowed to be any positive integer. Totals in the unreachable-either-way class remain unattainable even after that relaxation.

This also resolves the inversion ambiguity from the cap-branch fixtures: all `9,528` canonically unreachable but inverse-forward-verified exact cases were arbitrary-positive reachable, and `0` remained unreachable under the arbitrary-positive-input model. They are therefore unattainable only when canonical valid-market-price alignment is required; they are not unattainable by every positive integer input. The remaining `7,349` arbitrary-positive-only cases did not forward-verify exactly through the three-step inversion loop.

Selected uncapped rows:

| Increment | Canonically reachable | Arbitrary-positive reachable | Arbitrary-positive-only | Unreachable either way | First arbitrary-positive-only example |
| ---: | ---: | ---: | ---: | ---: | --- |
| 2 | 4,349 | 5,001 | 652 | 4,997 | total `22` from raw base `19` |
| 40 | 218 | 251 | 33 | 9,747 | total `42` from raw base `2` |
| 1000 | 9 | 11 | 2 | 9,987 | total `1,002` from raw base `2` |

Increment `40` across all nine cap states had `2,143` canonical reachable cases, `2,256` arbitrary-positive reachable cases, `113` arbitrary-positive-only cases, zero canonical-only cases, and `87,726` cases unreachable either way.

## Direct public JavaScript probe

The direct VM-evaluated public-code probe covered the same 9,448,110 cases. The instrumented candidate differed from the actual public `GetListingPriceFromTotal` result in `0` cases.

| Metric | Count |
| --- | ---: |
| Cases | 9,448,110 |
| Forward-verified exact | 369,617 |
| Forward-verified non-exact | 9,078,493 |
| Exact terminations | 363,148 |
| Overshoot breaks | 9,084,962 |
| Loop exhaustions | 0 |
| Maximum upward correction steps | 2 |
| Forward-verified exact candidates with noncanonical alignment | 142,004 |

The same direct public forward path independently reproduced the exact-rational positive-base reachability table exactly: `361,029` canonically reachable cases, `377,906` arbitrary-positive reachable cases, `361,029` reachable through both models, `0` canonical-only, `16,877` arbitrary-positive-only, and `9,070,204` unreachable either way. Its first arbitrary-positive-only example was uncapped increment `2`, total `22`, raw base `19`; its first unreachable-either-way example was uncapped increment `2`, total `5`.

Initial branch distribution in the direct public JavaScript path was `1,054,860` uncapped, `2,324,279` publisher-only, `2,226,254` platform-only, and `3,842,717` both-capped. Upward correction-step counts were `5,096,284` zero-step, `4,324,697` one-step, and `27,129` two-step cases.

## Named termination examples

`correction steps` below counts only upward increment corrections. The overshoot branch subtracts one increment and stops without recounting that subtraction as an upward correction.

| Increment | Cap state (publisher/platform) | Buyer total | Public-shape path | Returned candidate | Forward verification | Classification |
| ---: | --- | ---: | --- | ---: | ---: | --- |
| 2 | 0/0 | 22 | initial guess `19`; normalized base `20` calculates `23`; overshoot branch returns `18`; noncanonical positive input `19` forward-verifies to `22` | 18 | 20 | arbitrary-positive reachable only; inversion misses it |
| 2 | 0/0 | 5 | initial guess `4`; normalized base `4` calculates `6`; overshoot branch returns `2` | 2 | 4 | unreachable through canonical and arbitrary-positive inputs |
| 2 | 0/0 | 82 | initial guess `71`; normalized base `72` calculates `84`; overshoot branch returns `70` | 70 | 82 | exact only after forward verification |
| 40 | 0/0 | 120 | initial guess `104`; normalized base `120` calculates `200`; overshoot branch returns `80` | 80 | 160 | canonically reachable total missed |
| 10 | 1/0 | 51 | publisher-only branch recalculates to `47`; forward total `61`; overshoot branch returns `37` | 37 | 42 | canonically reachable total missed |
| 10 | 0/1 | 31 | platform-only branch recalculates to `27`; forward total `41`; overshoot branch returns `17` | 17 | 22 | canonically reachable total missed |
| 10 | 1/1 | 32 | both-capped branch assigns base `30`; forward total `32` | 30 | 32 | exact termination |
| 2 | 1/0 | 42 | publisher-only branch assigns noncanonical base `39`; forward total `42` | 39 | 42 | exact inversion candidate outside canonical alignment; arbitrary-positive reachable only |
| 2 | 3/2 | 34 | mixed-cap path calculates `33` at `29`, corrects upward, then calculates `36` at `31`; overshoot returns `29` | 29 | 33 | canonically reachable total missed |
| 39 | 39/39 | 79 | both-capped path starts at floor candidate `1` calculating `3`, corrects to `40` calculating `117`, then returns floor | 1 | 3 | canonically reachable total missed |
| 40 | 40/40 | 42 | both-capped recalculation starts at `-38` calculating `3`, corrects to `2` calculating `42` | 2 | 42 | exact after negative intermediate base |
| 11 | 0/1 | 419 | exact rational path returns `380` forward-verifying to `419`; JavaScript-shaped path returns `379` forward-verifying to `408` | 379 | 408 | floating-division exactness difference |

No loop exhaustion occurred in the enumerated capped or uncapped domain, so there is no loop-exhaustion example to name. The first row is important even though it is exact: `overshot_break` is a loop-termination class, not a final exactness class. The final candidate must still be forward-verified.

## Reachable-total miss mechanisms

The uncapped increment-40 example generalizes one boundary mechanism. For synthetic increment `I >= 40` under the no-cap `10% + 5%` schedule:

1. At base `I`, both raw fee components are at least two minor units and below `I`, so each normalizes upward to `I`; the buyer total `3I` is reachable.
2. The inverse initial guess for `3I` is approximately `2.609I`, which nearest-increment normalization rounds to `3I`.
3. At base `3I`, both fee components again normalize to `I`, so forward verification calculates `5I`.
4. The inversion loop sees the overshoot, subtracts only one increment, stops, and returns `2I`.
5. Forward verification at `2I` calculates `4I`, not `3I`; the loop never considers the reachable base `I`.

Positive caps add a second mechanism: the one-capped branch recalculates `base` with an unnormalized floor division, and the both-capped branch assigns `total - (platform_fee + publisher_fee)` directly. Neither assignment passes through `ToValidMarketPrice` before the correction loop. Increment-stepping from those values can therefore skip a canonical reachable base, produce a noncanonical exact candidate, or start below the market floor. These are behavioral fixtures for the public browser-code shape, not proposed runtime pricing rules.

## JavaScript floating division versus exact rational inversion

For uncapped increments `2`-`101`, binary floating division changed some initial guesses, iteration paths, and a small number of returned non-exact candidates, but did not change any exact-versus-unreachable classification or same-base forward result:

| Comparison | Count |
| --- | ---: |
| Cases | 999,800 |
| Initial guess differences | 43,400 |
| Correction-step or termination-class differences | 1,499 |
| Returned candidate differences | 93 |
| Exact-versus-unreachable outcome differences | 0 |
| Same-base forward calculation differences | 0 |

Across the synthetic cap-state matrix, exactness outcomes did diverge:

| Comparison | Count |
| --- | ---: |
| Cases | 9,448,110 |
| Initial guess differences | 410,130 |
| Correction-step or termination-class differences | 9,808 |
| Returned candidate differences | 109,736 |
| Exact-versus-unreachable outcome differences | 184 |
| Same-base forward calculation differences | 0 |

The separate positive-base forward-reachability comparison did not find a floating/exact divergence in this bounded domain:

| Forward reachability comparison | Count |
| --- | ---: |
| Buyer-total classification cases | 9,448,110 |
| Arbitrary positive base input evaluations per arithmetic model | 9,450,000 |
| Same-base forward calculation differences | 0 |
| Canonical reachability differences | 0 |
| Arbitrary-positive reachability differences | 0 |
| Reachability classification differences | 0 |

Named example: increment `11`, total `419`, synthetic publisher cap `0`, synthetic platform cap `1`. Exact rational redivision produces candidate `380`, whose forward total is exactly `419`. JavaScript-shaped division produces candidate `379`, whose forward total is `408`; one upward correction reaches `390` with forward total `430`, then the overshoot branch returns `379`. This is a real exactness-outcome discrepancy in the bounded synthetic domain, not just a formatting difference. It affects inverse redivision outcomes; it did not change any same-base forward calculation or forward-reachability classification in the enumerated domain.

## Fixture requirements

Any offline inverse implementation or fixture consumer should encode these requirements explicitly:

1. Separate loop termination (`exact`, `overshot_break`, `loop_exhaustion`) from final forward-verification exactness.
2. Separate canonical valid-base reachability, arbitrary positive integer input reachability, and forward verification of a possibly noncanonical returned candidate.
3. Treat arbitrary positive integer input reachability as an arithmetic relaxation only, never as proof that a noncanonical input is a valid market price.
4. Include increment-boundary cases `39` and `40`; the first uncapped reachable-total miss appears at synthetic increment `40` in this schedule.
5. Include named uncapped reachable-miss cases `(increment, total) = (40,120)`, `(100,300)`, and `(1000,3000)`.
6. Include the exact-after-overshoot case `(increment, total) = (2,82)` so an overshoot termination is not automatically labeled unreachable.
7. Include arbitrary-positive-only `(increment,total) = (2,22)`, unreachable-either-way `(2,5)`, duplicate-positive-input `(2,6)` with lowest representative base `3`, and exact noncanonical inverse candidate `(increment,total,publisher cap,platform cap) = (2,42,1,0)`.
8. Include publisher-only, platform-only, both-capped, uncapped-control, increment-aligned, and increment-plus-one cap fixtures.
9. Include named capped examples `(increment,total,publisher cap,platform cap) = (10,51,1,0)`, `(10,31,0,1)`, `(10,32,1,1)`, `(2,42,1,0)`, `(2,34,3,2)`, `(39,79,39,39)`, `(40,42,40,40)`, and `(11,419,0,1)`.
10. Include huge-increment edge cases and totals at the lower bound `3`.
11. Never treat the returned candidate as exact without rerunning the forward calculation.
12. If exact inversion is required rather than browser-compatible inversion, use an explicit independent search or proof-bound implementation; do not silently inherit the three-step browser loop behavior.

## Owner decisions needed

1. Should runtime/policy code ever mimic the public browser inversion loop for increments greater than one, or should it require an independent exact search with forward verification?
2. When a desired buyer total is unreachable or missed by browser-compatible inversion, should policy reject it, choose a lower attainable total, choose a higher attainable total, or require human review?
3. Should a noncanonical candidate that forward-verifies be treated as acceptable browser-compatible behavior, or should valid market-price alignment be required before any runtime use?
4. Should these increment fixtures remain a separate public companion document or be folded into the broader fee/units review after that review lands?

## Reproduction

The default Python report covers increments 2 through 4, buyer totals 3 through 200 and nine synthetic cap scenarios. Named examples use their own fixed inputs. The default test suite skips two million-case sweeps.

```bash
python tools/valve_increment_inversion.py
python -X utf8 -m unittest discover -s tests -p 'test_valve_increment_inversion.py'
```

To reproduce the full historical domain, opt into the larger runs. Use an existing reviewed copy of the public file for the Node probe. The probes perform no downloads.

```bash
python tools/valve_increment_inversion.py --exhaustive
VALVE_EXHAUSTIVE=1 python -X utf8 -m unittest discover -s tests -p 'test_valve_increment_inversion.py'
node tools/valve_public_increment_probe.js --exhaustive /path/to/economy_common.js
```

The Python analysis shares each exact inverse between its summary and comparison. It merges worker results in enumeration order. Pass `--workers 1` for a serial run or `--workers 2` to compare parallel output. The Node probe distributes increments across worker threads. It prepares fee and wallet inputs once per scenario and compares every candidate against the pinned source.

The Node probe checks the SHA-256 digest of the original bytes in the main thread and again before evaluation. It rejects any mismatch. The digest identifies one reviewed file. The VM is not a security sandbox. Treat later file versions as separate review work.

The full-domain counts above come from the original draft reports. Integration checks covered the bounded Python run, deterministic worker merging, Node syntax and rejection of unpinned bytes. They did not evaluate external JavaScript or repeat the exhaustive runs.

## Non-goals and safety boundaries

This review did not sign in, inspect secrets, use live marketplace data, place or accept trades, list or delist items, move money, change prices or caps, run live bots, bypass anti-bot controls, or modify runtime marketplace code. All amounts and cap values are bounded synthetic integer minor units chosen to exercise arithmetic behavior.
