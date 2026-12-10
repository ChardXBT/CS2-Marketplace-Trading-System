# Finite bid-decision replay model

This document records an offline-only finite model for issue #76. The model is
`tools/bid_decision_replay_model.py`; its regression tests are
`tests/test_bid_decision_replay_model.py`.

The model uses generated symbolic labels only. It has no network connector,
live account, marketplace data, credential, production state, target price or
trading strategy. Price movement is represented only as the tokens `P0`,
`P-up` and `P-down`; no numeric price is used.

## Baseline and overlap check

Starting default-branch commit: `de3aa8a76ba5bc0d394bcc2f12ffd24d2ba07996`
(`master`). Runtime: Python 3.11.18 on Linux.

Readable baseline evidence on that commit:

- `docs/competitor-audit/MARKET_CONTRACTS.md` requires one `OperationLedger`
  record per external intent and says an ambiguous operation is not eligible
  for duplicate submission.
- `src/market_contracts/operations.py` returns the existing record for an
  exact same-fingerprint `begin`, raises when the same operation id is reused
  with a different request fingerprint, marks timeout/server ambiguity as
  `AMBIGUOUS`, makes `can_submit` false after ambiguity, serializes records
  through `to_dict`/`from_dict`, and reconciles positive evidence exactly once
  into `CONFIRMED`.
- `tests/test_market_contracts.py` has a timeout/ambiguity test, but it does
  not compose feed freshness, tournament-sticker eligibility, damaged-souvenir
  rejection, symbolic price-change replay, duplicate callbacks or cooldown.
- `docs/BID_SYNC_RECEIPTS.md` and `tests/test_bid_sync_receipts.py` cover
  exact and conflicting duplicate receipt ingestion for workflow metadata,
  not bid-order intent creation.
- Open draft PR #87 covers an offline synthetic ledger/idempotency prototype;
  PR #92 extends that failure matrix. Open draft PR #90 covers a generic
  connector state machine, including retries, timeouts, duplicates, conflicts
  and evidence redaction. Open draft PR #40 covers a disabled souvenir
  rejection-receipt cooldown consumer and remains owner-held. Those branches
  are related evidence, but their public descriptions do not cover the exact
  composed decision boundary checked here. This PR does not use or modify any
  of those branches.

Baseline commands before editing:

- `PYTHONPATH=. python3 -X utf8 tests/test_bid_sync_receipts.py` with system
  Python 3.10.12: 40 tests passed.
- `python3 -X utf8 tests/test_python_version_docs.py` with Python 3.10.12:
  5 tests passed.
- `PYTHONPATH=. python3 -X utf8 tests/test_market_contracts.py` with Python
  3.10.12: import error because `enum.StrEnum` requires Python 3.11.
- `python3 -X utf8 -m unittest discover -s tests -p 'test_*.py'` with Python
  3.10.12: 77 tests discovered, 32 errors; the 31 git-crypt ciphertext/null-byte
  import errors are pre-existing, plus the `StrEnum` import error.
- `PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_bid_sync_receipts.py`:
  40 tests passed.
- `/home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_python_version_docs.py`:
  5 tests passed.
- `PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_market_contracts.py`:
  7 tests passed.
- `/home/ubuntu/.local/bin/python3.11 -X utf8 -m unittest discover -s tests -p 'test_*.py'`:
  83 tests discovered, 31 errors. The errors are pre-existing git-crypt
  ciphertext/null-byte imports in the locked public checkout; the 52 readable
  test entries pass.

Failing-test-first evidence: before the implementation existed,
`PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_bid_decision_replay_model.py`
exited 1 with `FileNotFoundError` for `tools/bid_decision_replay_model.py` and
ran 0 tests.

## State space and bounds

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

Normal offline entry point:

```bash
/home/ubuntu/.local/bin/python3.11 -X utf8 tools/bid_decision_replay_model.py --json
```

Observed deterministic summary: `result=ok`, `scenario_count=432`,
`accepted_scenarios=18`, `held_or_rejected_scenarios=414`,
`max_intents_per_decision=1`, `violations=[]`, `network=none`, and
`live_trading_touched=false`.

Final validation on the working tree:

- `PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_bid_decision_replay_model.py`:
  12 tests passed.
- `PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_bid_sync_receipts.py`:
  40 tests passed.
- `/home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_python_version_docs.py`:
  5 tests passed.
- `PYTHONPATH=. /home/ubuntu/.local/bin/python3.11 -X utf8 tests/test_market_contracts.py`:
  7 tests passed.
- `/home/ubuntu/.local/bin/python3.11 -X utf8 -m unittest discover -s tests -p 'test_*.py'`:
  95 tests discovered, 31 errors, 0 assertion failures. The 31 errors are the
  same pre-existing git-crypt ciphertext/null-byte imports as baseline; the
  64 readable test entries pass.

## Counterexample and limits

No violating scenario exists inside the finite state space above.

There is an important ordinary correctness boundary outside that state space:
if an implementation mints two distinct decision identities for the same item
while an earlier decision is still unresolved, this per-decision model cannot
prevent one intent under each identity. That would be a cross-decision
duplicate. This model therefore does not prove fleet-wide, cross-decision,
multi-process or real-marketplace uniqueness. A production claim would need an
additional invariant binding item identity to at most one active decision or
order intent.

The encrypted runtime implementation is unavailable in this locked public
checkout, so no implementation guarantee is inferred. The finite model
exercises the readable `OperationLedger` primitive and a synthetic decision
wrapper only. It does not prove that the production monitor uses that
primitive everywhere, nor does it cover real connector behavior, real
accounts, money movement, marketplace state, deployment state, numeric prices,
or owner policy decisions.
