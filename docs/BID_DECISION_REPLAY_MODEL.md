# Finite bid-decision replay model

The offline checker in `tools/bid_decision_replay_model.py` covers one decision
(#76) and two attempts for one item (#156). It uses the readable
`OperationLedger` primitive. All identifiers, timestamps and evidence are
synthetic. The price tokens are `P0`, `P-up` and `P-down`. There are no live
services, accounts, credentials, numeric prices or trading rules.

## Per-decision state space

The exhaustive finite state space is the Cartesian product of these labels:

| Dimension | Values |
| --- | --- |
| eligibility | `eligible_tournament_sticker`, `non_tournament_sticker`, `damaged_souvenir`, `ordinary_item` |
| feed observation | `fresh`, `stale`, `contradictory` |
| price replay | `same`, `increased`, `decreased` |
| connector result | `success`, `timeout` |
| callback | `none`, `exact_duplicate`, `conflicting_duplicate` |
| cooldown | `inactive`, `active` |

The product has 4 × 3 × 3 × 2 × 3 × 2 = 432 scenarios. Each scenario executes
at most seven model steps: evaluate evidence, begin the durable operation,
record connector outcome, reconcile positive evidence, round-trip the ledger
through serialization, replay input once, and classify one duplicate callback.
One decision key and one item identity are used per scenario. The checker is
finite and terminates; it is not a proof of unbounded production behavior.

## Assumptions

1. The operation id is the decision identity for one item and decision epoch.
2. Exact replay carries the same request fingerprint.
3. A changed symbolic price token on replay is contradictory evidence for the
   same decision identity and must fail closed rather than replacing the
   original request.
4. An immediate retry means another submission attempt before positive
   reconciliation evidence.
5. Positive reconciliation evidence is non-conflicting synthetic provider
   evidence.
6. Cooldown blocks creation of a new order intent. It does not erase or mutate
   an already recorded receipt.
7. Eligibility labels are abstract. The model does not encode real item
   taxonomy, target selection, numeric prices, caps or strategy.
8. Ledger serialization round-trip is the model's restart boundary.

## Checked properties

The checker verifies, for every one of the 432 scenarios:

1. One eligible decision produces at most one order intent.
2. Exact replay produces zero additional intents and the same receipt after a
   serialized ledger round-trip; the pre-restart and post-restart receipts must
   match, and the existing confirmed decision must not be submittable again.
3. Timeout marks the operation ambiguous and blocks immediate retry until
   positive reconciliation leaves the durable record in `CONFIRMED` state.
4. Stale or contradictory feed evidence is held with zero intents.
5. Damaged souvenirs and non-tournament-sticker ineligible inputs are rejected
   with zero intents.
6. Active cooldown blocks a new intent.
7. Increased or decreased symbolic price replay conflicts without a second
   intent and without mutating the original receipt.
8. Conflicting duplicate callbacks are held without receipt mutation.
9. Held or rejected scenarios never emit a receipt.

The callback guard applies the original confirmation and exact duplicates
through `reconcile`. It holds a different provider ID before the ledger can
overwrite the original ID. `callback_result` describes this separate event.
The original operation stays confirmed. A price conflict and a callback
conflict are checked independently.

## Two attempts for one item

The first attempt is eligible, fresh and outside cooldown. The next attempt
has the same item identity. The checker enumerates 432 combinations.

| Dimension | Values |
| --- | --- |
| First operation | planned, submitted, timed out (ambiguous), confirmed |
| Second ID | same ID, new ID in the same epoch, new ID in a new epoch |
| Restart before retry | no, JSON round-trip through the ledger |
| Price token | same, increased, decreased |
| Feed | fresh, stale, contradictory |
| Cooldown | inactive, active |

The guard checks the restored ledger before each admission. A confirmed order
can still be open. All four states therefore reserve the item. The checker
compares the complete ledger to its pre-restart snapshot after the second
attempt. It requires exactly the original record to remain. Eight exact
retries preserved that record. The other attempts produced 288 feed holds,
72 cooldown holds, 48 active-item holds and 16 price conflicts.

The minimal unguarded counterexample is two calls to `begin` with the same
item and request under distinct operation IDs. Both create records.
The guarded model reached a maximum of one intent for the same item.

## Verification

The model and tests start from PR #155 at
`a82c5152b6fc44c5de1569eaf435a5cbbd7ec6c8`. The readable contracts come
from master at `154766172a9a32b21f460457507c5b6a271c77ff`.
The following commands ran in PowerShell on Windows with CPython 3.12.15.

```powershell
py -V:Astral/CPython3.12.15 -B -X utf8 -m unittest discover -s tests -p "test_bid_decision_replay_model.py"
py -V:Astral/CPython3.12.15 -B -X utf8 tools/bid_decision_replay_model.py --json
```

Before implementation, discovery with `-p "test_*.py"` in the combined
connector and replay scratch checkout ran 86 tests. Four of the 13 failures
were replay assertions. The same-item summary was absent and three callback
cases lacked independent conflict results. After implementation all 14
replay tests passed. The original 432 cases produced 18 confirmations and
414 holds or rejections. The additional 432 cases are reported under
`cross_decision`. Neither set reported a violation. Any violation in either
set makes the command exit with a nonzero status.

## Limits

This result assumes serialized admission and a complete ledger. It covers
two attempts, one item, one optional restart and no release of a reserved
item. It does not prove concurrent admission, recovery from incomplete
storage or correctness of an encrypted runtime. No runtime code changed.
