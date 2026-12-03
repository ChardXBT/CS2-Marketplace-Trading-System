"""Offline ordering tie-break tests for the synthetic ledger fixture importer.

All rows use generated identities and amounts only. The tests exercise the
plaintext synthetic ledger prototype; they never contact a marketplace or use
account data.
"""

import copy
import itertools
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

try:
    from src.synthetic_ledger import ledger
except ModuleNotFoundError as exc:
    if exc.name != "src.synthetic_ledger":
        raise
    ledger = None


NOW = "2026-01-02T03:04:05Z"
TIE_TIMESTAMP = "2026-01-02T03:04:05Z"
FIXTURE_SCHEMA_VERSION = "synthetic-ledger-fixture/1"


def canonical_payload_text(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@unittest.skipIf(ledger is None, "requires the synthetic ledger implementation from PR #92")
class SyntheticLedgerOrderingTieTests(unittest.TestCase):
    def payload(self, amount_cents, evidence_digest):
        return {
            "marketplace": "synthetic-market",
            "account_scope": "synthetic-account",
            "operation_type": "purchase_cost",
            "subject_id": "synthetic-subject-ordering-0001",
            "amount_cents": amount_cents,
            "currency": "USD",
            "evidence_digest": evidence_digest,
        }

    def conflicting_payloads(self):
        lower = self.payload(-1250, "a" * 64)
        higher = self.payload(-1251, "b" * 64)
        ordered = sorted((lower, higher), key=canonical_payload_text)
        self.assertEqual(ordered[0]["amount_cents"], -1250)
        self.assertEqual(ordered[1]["amount_cents"], -1251)
        return ordered[0], ordered[1]

    def row(self, payload):
        row = copy.deepcopy(payload)
        row["occurred_at"] = TIE_TIMESTAMP
        return row

    def fixture(self, operations):
        return {
            "schema_version": FIXTURE_SCHEMA_VERSION,
            "description": "generated offline same-timestamp ordering tie rows",
            "operations": operations,
        }

    def import_rows(self, operations, label):
        with tempfile.TemporaryDirectory() as temp_dir:
            conn = ledger.connect(Path(temp_dir) / f"{label}.sqlite3")
            try:
                ledger.apply_migrations(conn, NOW)
                summary = ledger.import_fixture(conn, self.fixture(copy.deepcopy(operations)), NOW)
                intent = conn.execute("SELECT * FROM operation_intent").fetchone()
                entry = conn.execute("SELECT * FROM ledger_entry").fetchone()
                conflict = conn.execute("SELECT * FROM idempotency_conflict").fetchone()
                return {
                    "summary": summary,
                    "digest": ledger.ledger_state_digest(conn),
                    "intent": dict(intent) if intent is not None else None,
                    "entry": dict(entry) if entry is not None else None,
                    "conflict": dict(conflict) if conflict is not None else None,
                }
            finally:
                conn.close()

    def assert_single_winner_conflict(self, outcome, winner, conflicting):
        self.assertEqual(outcome["intent"]["amount_cents"], winner["amount_cents"])
        self.assertEqual(outcome["intent"]["evidence_digest"], winner["evidence_digest"])
        self.assertEqual(outcome["entry"]["amount_cents"], winner["amount_cents"])
        self.assertEqual(outcome["entry"]["evidence_digest"], winner["evidence_digest"])
        self.assertEqual(outcome["conflict"]["existing_payload_hash"], outcome["intent"]["payload_hash"])
        self.assertNotEqual(outcome["conflict"]["attempted_payload_hash"], outcome["intent"]["payload_hash"])
        expected_attempted_hash = sha256(canonical_payload_text(conflicting).encode("utf-8")).hexdigest()
        self.assertEqual(outcome["conflict"]["attempted_payload_hash"], expected_attempted_hash)
        self.assertEqual(outcome["summary"]["conflict_count"], 1)
        self.assertEqual(outcome["summary"]["operation_intent_count"], 1)
        self.assertEqual(outcome["summary"]["ledger_entry_count"], 1)

    def test_same_timestamp_conflicting_rows_have_same_winner_in_reversed_input_order(self):
        winner, conflicting = self.conflicting_payloads()
        forward_rows = [self.row(winner), self.row(conflicting)]
        reversed_rows = list(reversed(forward_rows))

        forward = self.import_rows(forward_rows, "forward")
        reversed_outcome = self.import_rows(reversed_rows, "reversed")

        self.assert_single_winner_conflict(forward, winner, conflicting)
        self.assert_single_winner_conflict(reversed_outcome, winner, conflicting)
        self.assertEqual(forward["summary"], reversed_outcome["summary"])
        self.assertEqual(forward["digest"], reversed_outcome["digest"])
        self.assertEqual(forward["intent"], reversed_outcome["intent"])
        self.assertEqual(forward["entry"], reversed_outcome["entry"])
        self.assertEqual(forward["conflict"], reversed_outcome["conflict"])
        self.assertEqual(forward["summary"]["operation_rows_seen"], 2)
        self.assertEqual(forward["summary"]["created_count"], 1)
        self.assertEqual(forward["summary"]["exact_duplicate_count"], 0)

    def test_same_timestamp_exact_duplicate_ties_are_stable_across_input_orders(self):
        winner, conflicting = self.conflicting_payloads()
        tied_rows = {
            "winner": self.row(winner),
            "conflicting": self.row(conflicting),
        }
        orderings = sorted(set(itertools.permutations(("winner", "winner", "conflicting", "conflicting"), 4)))
        self.assertEqual(len(orderings), 6)

        outcomes = []
        for index, ordering in enumerate(orderings):
            rows = [copy.deepcopy(tied_rows[name]) for name in ordering]
            outcome = self.import_rows(rows, f"permutation-{index}")
            outcomes.append(outcome)
            self.assert_single_winner_conflict(outcome, winner, conflicting)
            self.assertEqual(outcome["summary"]["operation_rows_seen"], 4)
            self.assertEqual(outcome["summary"]["created_count"], 1)
            self.assertEqual(outcome["summary"]["exact_duplicate_count"], 1)

        first = outcomes[0]
        for outcome in outcomes[1:]:
            self.assertEqual(outcome["summary"], first["summary"])
            self.assertEqual(outcome["digest"], first["digest"])
            self.assertEqual(outcome["intent"], first["intent"])
            self.assertEqual(outcome["entry"], first["entry"])
            self.assertEqual(outcome["conflict"], first["conflict"])


if __name__ == "__main__":
    unittest.main()
