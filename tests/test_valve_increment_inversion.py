"""Offline fixtures for Valve-style no-cap inversion with price increments."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = REPO_ROOT / "tools" / "valve_increment_inversion.py"
NODE_PATH = TOOL_PATH.with_name("valve_public_increment_probe.js")
exhaustive = unittest.skipUnless(os.environ.get("VALVE_EXHAUSTIVE") == "1", "opt-in full sweep")


class ValveIncrementInversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(REPO_ROOT))
        cls.addClassCleanup(sys.path.remove, str(REPO_ROOT))
        from tools import valve_increment_inversion
        cls.tool = valve_increment_inversion

    def test_cli_uses_a_small_default_domain(self):
        run = subprocess.run([sys.executable, str(TOOL_PATH)], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["domain"]["buyer_total_minor_units"], [3, 200])
        self.assertEqual(report["cap_branch_exact"]["cases"], 5346)
        self.assertEqual(report["positive_base_reachability_exact"]["cases"], 5346)

    def test_parallel_counts_reconcile_with_reference_including_noncanonical_bases(self):
        result = self.tool.analyze_cap_scenarios([2, 11], hi=450, workers=1)
        self.assertEqual(result["exact"], self.tool.summarize_cap_scenarios_exact([2, 11], hi=450))
        self.assertEqual(result["comparison"], self.tool.compare_cap_scenarios_with_exact([2, 11], hi=450))

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_node_refuses_unpinned_bytes_and_requires_explicit_sweep(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.txt"
            path.write_bytes(b"")
            for args, expected in (([str(path)], "--exhaustive"), (["--exhaustive", str(path)], "SHA-256")):
                run = subprocess.run(["node", str(NODE_PATH), *args], capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(expected, run.stderr)
                self.assertEqual(run.stdout, "")

    def test_parallel_uncapped_analysis_matches_serial_order_and_counts(self):
        serial = self.tool.analyze_uncapped_increments((3, 2), lo=3, hi=200, workers=1)
        parallel = self.tool.analyze_uncapped_increments((3, 2), lo=3, hi=200, workers=2)
        self.assertEqual(parallel, serial)
        self.assertEqual(list(serial["exact"]["per_increment"]), [3, 2])
        self.assertEqual(serial["exact"]["cases"], 2 * (200 - 3 + 1))
        self.assertEqual(serial["comparison"]["cases"], 2 * (200 - 3 + 1))

    def test_parallel_cap_analysis_matches_serial_order_and_counts(self):
        serial = self.tool.analyze_cap_scenarios((3, 2), lo=3, hi=200, workers=1)
        parallel = self.tool.analyze_cap_scenarios((3, 2), lo=3, hi=200, workers=2)
        self.assertEqual(parallel, serial)
        self.assertEqual(serial["exact"]["scenarios_per_increment"], 9)
        self.assertEqual(serial["exact"]["cases"], 2 * 9 * (200 - 3 + 1))
        self.assertEqual(serial["comparison"]["cases"], 2 * 9 * (200 - 3 + 1))
        self.assertEqual(
            list(serial["exact"]["per_scenario"])[:4],
            [
                "3:uncapped-control",
                "3:publisher-cap-1",
                "3:platform-cap-1",
                "3:both-caps-1",
            ],
        )

    def test_parallel_analysis_empty_input_and_zero_workers_edges(self):
        empty_uncapped = self.tool.analyze_uncapped_increments((), workers=1)
        empty_caps = self.tool.analyze_cap_scenarios((), workers=1)
        self.assertEqual(empty_uncapped["exact"]["cases"], 0)
        self.assertEqual(empty_uncapped["exact"]["per_increment"], {})
        self.assertEqual(empty_uncapped["comparison"]["cases"], 0)
        self.assertEqual(empty_caps["exact"]["cases"], 0)
        self.assertEqual(empty_caps["exact"]["per_scenario"], {})
        self.assertEqual(empty_caps["comparison"]["cases"], 0)
        with self.assertRaises(ValueError):
            self.tool.analyze_uncapped_increments((2,), workers=0)



    def test_price_normalization_edges_include_floor_tie_and_nearest_increment(self):
        valid = self.tool.to_valid_market_price_exact
        self.assertEqual(valid(-5, 10), 1)
        self.assertEqual(valid(0, 10), 1)
        self.assertEqual(valid(1, 10), 1)
        self.assertEqual(valid(2, 10), 10)
        self.assertEqual(valid(10, 10), 10)
        self.assertEqual(valid(14, 10), 10)
        self.assertEqual(valid(15, 10), 20)
        self.assertEqual(valid(24, 10), 20)
        self.assertEqual(valid(25, 10), 30)

    def test_lowest_bounded_total_is_exact_at_market_floor_even_for_huge_increment(self):
        for increment in (2, 100, 10000):
            with self.subTest(increment=increment):
                result = self.tool.inverse_exact(3, increment)
                self.assertEqual(result.candidate, 1)
                self.assertEqual(result.forward_total, 3)
                self.assertTrue(result.exact)

    def test_increment_40_total_120_is_reachable_but_inverse_misses_it(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(40, 40), 120)
        result = tool.inverse_exact(120, 40)
        self.assertEqual(result.initial_guess, 104)
        self.assertEqual(result.sequence, ((120, 200),))
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.correction_steps, 0)
        self.assertEqual(result.candidate, 80)
        self.assertEqual(result.forward_total, 160)
        self.assertFalse(result.exact)

    def test_increment_100_total_300_is_the_same_named_failure_shape(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(100, 100), 300)
        result = tool.inverse_exact(300, 100)
        self.assertEqual(result.initial_guess, 260)
        self.assertEqual(result.sequence, ((300, 500),))
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.candidate, 200)
        self.assertEqual(result.forward_total, 400)
        self.assertFalse(result.exact)

    def test_increment_39_boundary_has_no_reachable_inverse_failure_in_domain(self):
        summary = self.tool.evaluate_increment_exact(39)
        self.assertEqual(summary["forward_reachable"], 224)
        self.assertEqual(summary["inverse_verify_exact"], 224)
        self.assertEqual(summary["reachable_but_inverse_failed"], 0)
        self.assertEqual(summary["termination"]["loop_exhaustion"], 0)

    def test_increment_40_boundary_has_exactly_one_reachable_inverse_failure(self):
        summary = self.tool.evaluate_increment_exact(40)
        self.assertEqual(summary["forward_reachable"], 218)
        self.assertEqual(summary["inverse_verify_exact"], 217)
        self.assertEqual(summary["reachable_but_inverse_failed"], 1)
        self.assertEqual(summary["termination"]["loop_exhaustion"], 0)
        self.assertEqual(summary["first_reachable_failure"]["total"], 120)

    def test_overshot_break_can_still_forward_verify_exactly(self):
        tool = self.tool
        result = tool.inverse_exact(82, 2)
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.sequence, ((72, 84),))
        self.assertEqual(result.candidate, 70)
        self.assertEqual(result.forward_total, 82)
        self.assertTrue(result.exact)

    @exhaustive
    def test_exact_systematic_increment_enumeration_counts(self):
        summary = self.tool.summarize_exact(range(2, 102))
        self.assertEqual(summary["cases"], 999800)
        self.assertEqual(summary["forward_reachable"], 36559)
        self.assertEqual(summary["forward_unreachable"], 963241)
        self.assertEqual(summary["inverse_verify_exact"], 36497)
        self.assertEqual(summary["inverse_verify_failed"], 963303)
        self.assertEqual(summary["reachable_but_inverse_failed"], 62)
        self.assertEqual(summary["unreachable_but_inverse_exact"], 0)
        self.assertEqual(
            summary["termination"],
            {"exact": 33480, "overshot_break": 966320, "loop_exhaustion": 0},
        )
        self.assertEqual(summary["max_correction_steps"], 2)

    def test_oversize_increment_edge_examples(self):
        tool = self.tool
        for increment, total, candidate, forward in (
            (200, 600, 400, 800),
            (500, 1500, 1000, 2000),
            (1000, 3000, 2000, 4000),
        ):
            with self.subTest(increment=increment):
                self.assertEqual(tool.purchase_price_exact(increment, increment), total)
                result = tool.inverse_exact(total, increment)
                self.assertEqual(result.candidate, candidate)
                self.assertEqual(result.forward_total, forward)
                self.assertEqual(result.termination, "overshot_break")
                self.assertFalse(result.exact)

    def test_huge_increment_only_floor_total_is_exact_in_bounded_domain(self):
        summary = self.tool.evaluate_increment_exact(10000)
        self.assertEqual(summary["forward_reachable"], 1)
        self.assertEqual(summary["inverse_verify_exact"], 1)
        self.assertEqual(summary["max_correction_steps"], 0)
        self.assertEqual(summary["termination"]["loop_exhaustion"], 0)

    @exhaustive
    def test_javascript_shaped_float_comparison_preserves_exactness_outcomes(self):
        comparison = self.tool.compare_javascript_shaped_with_exact(range(2, 102))
        self.assertEqual(comparison["cases"], 999800)
        self.assertEqual(comparison["initial_guess_differences"], 43400)
        self.assertEqual(comparison["step_or_termination_differences"], 1499)
        self.assertEqual(comparison["candidate_differences"], 93)
        self.assertEqual(comparison["exactness_outcome_differences"], 0)
        self.assertEqual(comparison["same_base_forward_differences"], 0)

    def test_javascript_shaped_named_candidate_difference_is_non_exact_both_ways(self):
        tool = self.tool
        js_result = tool.inverse_javascript_shaped(69, 7)
        exact_result = tool.inverse_exact(69, 7)
        self.assertEqual(js_result.initial_guess, 59)
        self.assertEqual(exact_result.initial_guess, 60)
        self.assertEqual(js_result.candidate, 49)
        self.assertEqual(exact_result.candidate, 56)
        self.assertFalse(js_result.exact)
        self.assertFalse(exact_result.exact)

    def test_platform_only_cap_branch_has_named_reachable_miss(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(20, 10, publisher_cap=0, platform_cap=1), 31)
        result = tool.inverse_exact(31, 10, publisher_cap=0, platform_cap=1)
        self.assertEqual(result.initial_branch, "platform_only")
        self.assertEqual(result.sequence, ((27, 41),))
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.candidate, 17)
        self.assertEqual(result.forward_total, 22)
        self.assertFalse(result.exact)

    def test_publisher_only_cap_branch_has_named_reachable_miss(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(40, 10, publisher_cap=1, platform_cap=0), 51)
        result = tool.inverse_exact(51, 10, publisher_cap=1, platform_cap=0)
        self.assertEqual(result.initial_branch, "publisher_only")
        self.assertEqual(result.sequence, ((47, 61),))
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.candidate, 37)
        self.assertEqual(result.forward_total, 42)
        self.assertFalse(result.exact)

    def test_both_capped_branch_has_named_exact_example(self):
        result = self.tool.inverse_exact(32, 10, publisher_cap=1, platform_cap=1)
        self.assertEqual(result.initial_branch, "both_capped")
        self.assertEqual(result.sequence, ((30, 32),))
        self.assertEqual(result.termination, "exact")
        self.assertEqual(result.candidate, 30)
        self.assertEqual(result.forward_total, 32)
        self.assertTrue(result.exact)

    def test_cap_branch_can_forward_verify_at_noncanonical_base(self):
        tool = self.tool
        reachable = tool.forward_reachability_exact(2, publisher_cap=1, platform_cap=0)
        arbitrary_reachable = tool.forward_reachability_arbitrary_exact(
            2, publisher_cap=1, platform_cap=0
        )
        self.assertNotIn(42, reachable)
        self.assertEqual(arbitrary_reachable[42], 39)
        result = tool.inverse_exact(42, 2, publisher_cap=1, platform_cap=0)
        self.assertEqual(result.initial_branch, "publisher_only")
        self.assertEqual(result.candidate, 39)
        self.assertNotEqual(result.candidate % 2, 0)
        self.assertEqual(result.sequence, ((39, 42),))
        self.assertEqual(result.forward_total, 42)
        self.assertTrue(result.exact)

    def test_arbitrary_positive_base_domain_is_distinct_from_canonical_valid_prices(self):
        tool = self.tool
        self.assertEqual(list(tool.arbitrary_positive_base_values(12)), list(range(1, 13)))
        self.assertEqual(list(tool.canonical_base_values(10, 40)), [1, 10, 20, 30, 40])

    def test_arbitrary_reachability_keeps_lowest_positive_base_for_duplicate_total(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(3, 2), 6)
        self.assertEqual(tool.purchase_price_exact(4, 2), 6)
        self.assertEqual(tool.forward_reachability_arbitrary_exact(2)[6], 3)

    def test_uncapped_total_22_is_reachable_only_through_noncanonical_input(self):
        tool = self.tool
        canonical = tool.forward_reachability_exact(2)
        arbitrary = tool.forward_reachability_arbitrary_exact(2)
        self.assertNotIn(22, canonical)
        self.assertEqual(arbitrary[22], 19)
        self.assertEqual(tool.purchase_price_exact(19, 2), 22)
        result = tool.inverse_exact(22, 2)
        self.assertEqual(result.candidate, 18)
        self.assertEqual(result.forward_total, 20)
        self.assertFalse(result.exact)

    def test_uncapped_total_5_is_unreachable_through_either_input_model(self):
        tool = self.tool
        canonical = tool.forward_reachability_exact(2)
        arbitrary = tool.forward_reachability_arbitrary_exact(2)
        self.assertNotIn(5, canonical)
        self.assertNotIn(5, arbitrary)
        self.assertFalse(tool.inverse_exact(5, 2).exact)

    def test_increment_40_reachability_models_have_exact_bounded_counts(self):
        comparison = self.tool.compare_reachability_models_exact(40)
        self.assertEqual(comparison["cases"], 9998)
        self.assertEqual(comparison["canonical_reachable"], 218)
        self.assertEqual(comparison["arbitrary_reachable"], 251)
        self.assertEqual(comparison["canonical_and_arbitrary_reachable"], 218)
        self.assertEqual(comparison["canonical_only_reachable"], 0)
        self.assertEqual(comparison["arbitrary_only_reachable"], 33)
        self.assertEqual(comparison["unreachable_either_way"], 9747)
        self.assertEqual(
            comparison["first_arbitrary_only"],
            {"total": 42, "arbitrary_base": 2, "arbitrary_base_forward_total": 42},
        )
        self.assertEqual(comparison["first_unreachable_either_way"], {"total": 4})

    def test_increment_40_cap_scenario_reachability_model_counts(self):
        summary = self.tool.summarize_reachability_models_cap_scenarios_exact((40,))
        self.assertEqual(summary["cases"], 89982)
        self.assertEqual(summary["scenarios_per_increment"], 9)
        self.assertEqual(summary["canonical_reachable"], 2143)
        self.assertEqual(summary["arbitrary_reachable"], 2256)
        self.assertEqual(summary["canonical_and_arbitrary_reachable"], 2143)
        self.assertEqual(summary["canonical_only_reachable"], 0)
        self.assertEqual(summary["arbitrary_only_reachable"], 113)
        self.assertEqual(summary["unreachable_either_way"], 87726)

    def test_increment_40_javascript_and_exact_arbitrary_reachability_match(self):
        comparison = self.tool.compare_reachability_models_javascript_shaped_with_exact((40,))
        self.assertEqual(comparison["cases"], 89982)
        self.assertEqual(comparison["same_base_forward_differences"], 0)
        self.assertEqual(comparison["canonical_reachability_differences"], 0)
        self.assertEqual(comparison["arbitrary_reachability_differences"], 0)
        self.assertEqual(comparison["classification_differences"], 0)
        self.assertIsNone(comparison["first_classification_difference"])

    def test_mixed_increment_plus_one_caps_have_named_reachable_miss(self):
        tool = self.tool
        self.assertEqual(tool.purchase_price_exact(30, 2, publisher_cap=3, platform_cap=2), 34)
        result = tool.inverse_exact(34, 2, publisher_cap=3, platform_cap=2)
        self.assertEqual(result.initial_branch, "publisher_only")
        self.assertEqual(result.sequence, ((29, 33), (31, 36)))
        self.assertEqual(result.termination, "overshot_break")
        self.assertEqual(result.correction_steps, 1)
        self.assertEqual(result.candidate, 29)
        self.assertEqual(result.forward_total, 33)
        self.assertFalse(result.exact)

    def test_javascript_float_division_changes_exactness_in_platform_cap_branch(self):
        tool = self.tool
        exact_result = tool.inverse_exact(419, 11, publisher_cap=0, platform_cap=1)
        js_result = tool.inverse_javascript_shaped(419, 11, publisher_cap=0, platform_cap=1)
        self.assertEqual(exact_result.candidate, 380)
        self.assertEqual(exact_result.forward_total, 419)
        self.assertTrue(exact_result.exact)
        self.assertEqual(js_result.candidate, 379)
        self.assertEqual(js_result.forward_total, 408)
        self.assertFalse(js_result.exact)

    def test_both_caps_can_recalculate_through_negative_base_before_exact_hit(self):
        result = self.tool.inverse_exact(42, 40, publisher_cap=40, platform_cap=40)
        self.assertEqual(result.initial_branch, "both_capped")
        self.assertEqual(result.sequence, ((-38, 3), (2, 42)))
        self.assertEqual(result.termination, "exact")
        self.assertEqual(result.correction_steps, 1)
        self.assertEqual(result.candidate, 2)
        self.assertEqual(result.forward_total, 42)
        self.assertTrue(result.exact)

    def test_zero_and_negative_caps_follow_the_uncapped_fee_path(self):
        tool = self.tool
        uncapped = tool.inverse_exact(120, 40)
        zero_caps = tool.inverse_exact(120, 40, publisher_cap=0, platform_cap=0)
        negative_caps = tool.inverse_exact(120, 40, publisher_cap=-1, platform_cap=-10)
        for capped in (zero_caps, negative_caps):
            self.assertEqual(capped.initial_guess, uncapped.initial_guess)
            self.assertEqual(capped.sequence, uncapped.sequence)
            self.assertEqual(capped.candidate, uncapped.candidate)
            self.assertEqual(capped.forward_total, uncapped.forward_total)
            self.assertEqual(capped.termination, uncapped.termination)
            self.assertEqual(capped.initial_branch, "uncapped")

    def test_increment_40_cap_scenario_enumeration_covers_all_branch_states(self):
        summary = self.tool.summarize_cap_scenarios_exact((40,))
        self.assertEqual(summary["cases"], 89982)
        self.assertEqual(summary["forward_reachable"], 2143)
        self.assertEqual(summary["inverse_verify_exact"], 2210)
        self.assertEqual(summary["unreachable_but_inverse_exact"], 74)
        self.assertEqual(summary["unreachable_but_inverse_exact_arbitrary_reachable"], 74)
        self.assertEqual(summary["unreachable_but_inverse_exact_not_arbitrary_reachable"], 0)
        self.assertEqual(summary["reachable_but_inverse_failed"], 7)
        self.assertEqual(
            summary["initial_branches"],
            {
                "uncapped": 10003,
                "publisher_only": 21348,
                "platform_only": 20658,
                "both_capped": 37973,
            },
        )
        self.assertEqual(summary["termination"]["loop_exhaustion"], 0)


if __name__ == "__main__":
    unittest.main()
