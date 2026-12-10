from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "tools" / "bid_decision_replay_model.py"


def load_model():
    spec = importlib.util.spec_from_file_location("bid_decision_replay_model", MODEL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class BidDecisionReplayModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = load_model()

    def scenario(self, **overrides):
        base = dict(
            eligibility="eligible_tournament_sticker",
            feed="fresh",
            price_replay="same",
            connector="success",
            callback="none",
            cooldown="inactive",
        )
        base.update(overrides)
        return self.model.Scenario(**base)

    def test_fresh_eligible_success_replays_one_intent_and_same_receipt(self):
        result = self.model.evaluate(self.scenario())
        self.assertEqual(result["outcome"], "confirmed")
        self.assertEqual(result["intent_count"], 1)
        self.assertEqual(result["replay_intent_count"], 0)
        self.assertTrue(result["receipt"])
        self.assertTrue(result["ledger_restart_roundtrip"])
        self.assertEqual(result["receipt"], result["replay_receipt"])
        self.assertFalse(result["conflict"])

    def test_timeout_blocks_immediate_retry_then_positive_reconcile_once(self):
        result = self.model.evaluate(self.scenario(connector="timeout"))
        self.assertEqual(result["outcome"], "confirmed")
        self.assertEqual(result["intent_count"], 1)
        self.assertTrue(result["ambiguous_before_reconcile"])
        self.assertTrue(result["immediate_retry_blocked"])
        self.assertEqual(result["receipt"], result["replay_receipt"])

    def test_stale_and_contradictory_feeds_are_held_without_intent(self):
        for feed in ("stale", "contradictory"):
            with self.subTest(feed=feed):
                result = self.model.evaluate(self.scenario(feed=feed))
                self.assertEqual(result["outcome"], "held")
                self.assertEqual(result["intent_count"], 0)
                self.assertIsNone(result["receipt"])

    def test_ineligible_tournament_and_damaged_souvenir_are_rejected_without_intent(self):
        for eligibility in ("non_tournament_sticker", "damaged_souvenir", "ordinary_item"):
            with self.subTest(eligibility=eligibility):
                result = self.model.evaluate(self.scenario(eligibility=eligibility))
                self.assertEqual(result["outcome"], "rejected" if eligibility != "ordinary_item" else "held")
                self.assertEqual(result["intent_count"], 0)
                self.assertIsNone(result["receipt"])

    def test_active_cooldown_blocks_new_intent(self):
        result = self.model.evaluate(self.scenario(cooldown="active"))
        self.assertEqual(result["outcome"], "held")
        self.assertEqual(result["hold_reason"], "cooldown_active")
        self.assertEqual(result["intent_count"], 0)

    def test_price_mutation_on_replay_conflicts_without_second_intent_or_receipt_mutation(self):
        for movement in ("increased", "decreased"):
            with self.subTest(movement=movement):
                result = self.model.evaluate(self.scenario(price_replay=movement))
                self.assertEqual(result["intent_count"], 1)
                self.assertEqual(result["replay_intent_count"], 0)
                self.assertTrue(result["conflict"])
                self.assertEqual(result["receipt"], result["receipt_after_replay_attempt"])
                self.assertNotEqual(result["receipt"], result["mutated_replay_receipt"])

    def test_exact_duplicate_callback_is_idempotent_and_conflicting_callback_is_held(self):
        exact = self.model.evaluate(self.scenario(callback="exact_duplicate"))
        self.assertEqual(exact["intent_count"], 1)
        self.assertEqual(exact["receipt"], exact["replay_receipt"])
        self.assertFalse(exact["conflict"])

        conflicting = self.model.evaluate(self.scenario(callback="conflicting_duplicate"))
        self.assertEqual(conflicting["intent_count"], 1)
        self.assertTrue(conflicting["conflict"])
        self.assertEqual(conflicting["receipt"], conflicting["receipt_after_replay_attempt"])

    def test_invalid_dimension_values_fail_closed_before_evaluation(self):
        for field, value in (
            ("eligibility", ""),
            ("feed", None),
            ("price_replay", "snowman-☃"),
            ("connector", "partial"),
            ("callback", "duplicate"),
            ("cooldown", "unknown"),
        ):
            with self.subTest(field=field, value=value):
                values = dict(
                    eligibility="eligible_tournament_sticker",
                    feed="fresh",
                    price_replay="same",
                    connector="success",
                    callback="none",
                    cooldown="inactive",
                )
                values[field] = value
                with self.assertRaises(ValueError):
                    self.model.Scenario(**values)

    def test_concurrent_identical_evaluations_are_deterministic(self):
        scenario = self.scenario(connector="timeout", callback="exact_duplicate")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.model.evaluate, [scenario] * 8))
        self.assertEqual(len(results), 8)
        self.assertEqual(len({json.dumps(result, sort_keys=True) for result in results}), 1)
        self.assertTrue(all(result["intent_count"] == 1 for result in results))

    def test_restart_integrity_instrumentation_detects_broken_ledgers(self):
        model = self.model

        class ReplayableLedger(model.OperationLedger):
            def can_submit(self, operation_id):
                return True

        class LossyRestartLedger(model.OperationLedger):
            def to_dict(self):
                payload = super().to_dict()
                payload[model.OPERATION_ID]["provider_operation_id"] = None
                return payload

        class UnconfirmedReconcileLedger(model.OperationLedger):
            def reconcile(self, operation_id, *, provider_state, provider_operation_id=None):
                record = super().reconcile(
                    operation_id,
                    provider_state="unknown",
                    provider_operation_id=provider_operation_id,
                )
                record.state = model.OperationState.AMBIGUOUS
                return record

        original = model.OperationLedger
        try:
            model.OperationLedger = ReplayableLedger
            replayable = model.evaluate(self.scenario())
            self.assertTrue(replayable["replay_submit_allowed"])

            model.OperationLedger = LossyRestartLedger
            lossy = model.evaluate(self.scenario())
            self.assertFalse(lossy["restart_receipt_matches"])

            model.OperationLedger = UnconfirmedReconcileLedger
            unconfirmed = model.evaluate(self.scenario(connector="timeout"))
            self.assertFalse(unconfirmed["positive_reconciliation_confirmed"])
        finally:
            model.OperationLedger = original

    def test_exhaustive_bounded_model_properties(self):
        summary = self.model.check_all()
        self.assertEqual(summary["result"], "ok")
        self.assertEqual(summary["scenario_count"], 432)
        self.assertEqual(summary["violations"], [])
        self.assertGreater(summary["accepted_scenarios"], 0)
        self.assertGreater(summary["held_or_rejected_scenarios"], 0)
        self.assertEqual(summary["max_intents_per_decision"], 1)

    def test_normal_offline_entry_point_is_deterministic(self):
        command = [sys.executable, str(MODEL_PATH), "--json"]
        first = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=20)
        second = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=20)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        payload = json.loads(first.stdout)
        self.assertEqual(payload["result"], "ok")
        self.assertEqual(payload["network"], "none")
        self.assertFalse(payload["live_trading_touched"])


if __name__ == "__main__":
    unittest.main()
