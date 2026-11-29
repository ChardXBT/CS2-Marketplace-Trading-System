import copy
import csv
import json
import unittest
from pathlib import Path

from tools.collector_candidate_review import build_review, load_fixture, write_csv

FIXTURE = Path(__file__).parent / "fixtures/collector_candidate_review_v1.json"


def fixture():
    return load_fixture(FIXTURE)


class CollectorCandidateReviewTests(unittest.TestCase):
    def test_review_rows_have_exact_identity_and_watch_only_status(self):
        out = build_review(fixture())
        self.assertEqual(len(out["rows"]), 5)
        self.assertTrue(all(row["mode"] == "watch-only" for row in out["rows"]))
        self.assertTrue(all(row["exact_candidate_identity"] for row in out["rows"]))
        self.assertTrue(all(row["live_order_action"] == "none" for row in out["rows"]))

    def test_missing_tracked_bid_inputs_leave_empty_cells_and_dependencies(self):
        out = build_review(fixture())
        self.assertEqual(out["coverage"]["tracked_bid_system"], "unavailable-gitcrypt")
        for row in out["rows"]:
            self.assertEqual(row["tracked_bid_match"], "")
            self.assertTrue(any("redacted active bid export" in dep for dep in row["evidence_dependencies"]))

    def test_fee_settlement_concentration_and_no_go_gates(self):
        out = build_review(fixture())
        row = out["rows"][0]
        self.assertEqual(row["fee_assumptions"]["steam_percent"], 15)
        self.assertEqual(row["settlement_assumption"], "no-instant-settlement-assumed")
        self.assertIn("max_candidate_share_percent", row["concentration_gate"])
        self.assertIn("missing-comps", row["no_go_gates"])
        self.assertIn("identity-ambiguous", row["no_go_gates"])

    def test_partial_actionability_is_explicit(self):
        out = build_review(fixture())
        states = {row["candidate"]: row["partial_actionability"] for row in out["rows"]}
        self.assertEqual(states["katowice-2015-holo-foil-spreads"], "measure-comps-only")
        self.assertEqual(states["miami-tier6-four-identical"], "watch-only-insufficient-comps")
        self.assertEqual(states["gold-standalone-market"], "no-go")

    def test_csv_contains_blank_missing_cells_not_invented_values(self):
        out = build_review(fixture())
        path = Path("/tmp/collector-review-test.csv")
        write_csv(path, out)
        rows = list(csv.DictReader(path.open()))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["tracked_bid_match"], "")
        self.assertEqual(rows[0]["completed_comp_count"], "0")
        self.assertIn("evidence_dependencies", rows[0])

    def test_rejects_wrong_schema_duplicate_keys_and_bad_candidate(self):
        data = fixture()
        with self.assertRaisesRegex(ValueError, "schema"):
            build_review({**data, "schema": "wrong"})
        bad = copy.deepcopy(data)
        del bad["candidates"][0]["exact_candidate_identity"]
        with self.assertRaisesRegex(ValueError, "exact_candidate_identity"):
            build_review(bad)
        bad2 = copy.deepcopy(data)
        bad2["candidates"][0]["fee_assumptions"]["steam_percent"] = -1
        with self.assertRaisesRegex(ValueError, "fee"):
            build_review(bad2)


if __name__ == "__main__":
    unittest.main()
