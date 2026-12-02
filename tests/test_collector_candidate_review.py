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
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["tracked_bid_match"], "")
        self.assertEqual(rows[0]["completed_comp_count"], "0")
        self.assertIn("evidence_dependencies", rows[0])
        self.assertNotIn("null", rows[0]["fee_assumptions"])
        self.assertIn('\"csfloat_percent\": \"\"', rows[0]["fee_assumptions"])
        self.assertNotIn("null", rows[0]["concentration_gate"])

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


class CollectorCandidateReviewHardeningTests(unittest.TestCase):
    def test_comp_counts_are_exact_not_aggregate_or_incomplete_examples(self):
        out = build_review(fixture())
        self.assertTrue(all(row["completed_comp_count"] == 0 for row in out["rows"]))
        gold = next(row for row in out["rows"] if row["candidate"] == "katowice-2015-gold-souvenir-exact-sets")
        paper = next(row for row in out["rows"] if row["candidate"] == "katowice-2015-paper-premium-outliers")
        self.assertEqual(gold["evidence_counts"]["historical_applied_example_count"], 13)
        self.assertIn("pattern", gold["evidence_counts"]["exactness_gap"])
        self.assertEqual(paper["evidence_counts"]["aggregate_katowice2015_non_souvenir_sale_count"], 20)
        self.assertIn("exact sticker composition", paper["evidence_counts"]["exactness_gap"])

    def test_exact_identity_has_no_placeholder_and_caps_are_blank_owner_inputs(self):
        out = build_review(fixture())
        first = out["rows"][0]
        self.assertNotIn("<16 verified", first["exact_candidate_identity"])
        self.assertIn("Sticker | 3DMAX (Holo) | Katowice 2015", first["exact_candidate_identity"])
        self.assertIn("Sticker | ESL One (Foil) | Katowice 2015", first["exact_candidate_identity"])
        for row in out["rows"]:
            gate = row["concentration_gate"]
            self.assertIsNone(gate["max_candidate_share_percent"])
            self.assertIsNone(gate["max_event_share_percent"])
            self.assertEqual(gate["status"], "owner-input-required")
            self.assertIn("owner-approved", gate["evidence_dependency"])

    def test_rejects_nan_fee_negative_count_duplicate_and_placeholder(self):
        data = fixture()
        bad = copy.deepcopy(data); bad["candidates"][0]["fee_assumptions"]["steam_percent"] = float("nan")
        with self.assertRaisesRegex(ValueError, "fee"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][0]["completed_comp_count"] = -1
        with self.assertRaisesRegex(ValueError, "completed_comp_count"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"].append(copy.deepcopy(bad["candidates"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate candidate"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][0]["exact_candidate_identity"] = "Sticker | <team> | Katowice 2015"
        with self.assertRaisesRegex(ValueError, "placeholder"):
            build_review(bad)

    def test_rejects_bad_timestamps_states_counts_and_blank_cap_without_dependency(self):
        data = fixture()
        bad = copy.deepcopy(data); bad["generated_at"] = "2026-11-29T00:55:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][0]["partial_actionability"] = "actionable"
        with self.assertRaisesRegex(ValueError, "partial_actionability"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][0]["concentration_gate"]["status"] = "assumed"
        with self.assertRaisesRegex(ValueError, "owner-input"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][0]["candidate"] = "   "
        with self.assertRaisesRegex(ValueError, "candidate"):
            build_review(bad)
        bad = copy.deepcopy(data); bad["candidates"][1]["evidence_counts"]["exactness_gap"] = ""
        with self.assertRaisesRegex(ValueError, "exactness gap"):
            build_review(bad)

    def test_huge_empty_and_nonobject_inputs_rejected_and_committed_outputs_fresh(self):
        huge = Path("/tmp/collector-huge.json")
        huge.write_text('{"schema":"' + "x" * 2_000_001 + '"}')
        with self.assertRaisesRegex(ValueError, "maximum"):
            load_fixture(huge)
        for content in ("", "not json", "[]"):
            path = Path("/tmp/collector-bad.json")
            path.write_text(content)
            with self.assertRaises(ValueError):
                load_fixture(path)
        root = Path(__file__).resolve().parents[1]
        committed = json.loads((root / "findings/2026-11-29-collector-candidate-review/collector-candidate-review.json").read_text())
        self.assertEqual(build_review(fixture()), committed)

if __name__ == "__main__":
    unittest.main()
