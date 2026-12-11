"""Offline synthetic connector state-machine matrix.

Every identifier in these tests is fixture-backed and synthetic. The harness uses
only temporary directories, fake connectors, and a fake UTC clock; it never reads
runtime state or contacts a marketplace.
"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import connector_state_machine_harness as harness


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "connector_state_machine"
BASE_TIME = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)


def load_fixture(name):
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def make_clock():
    return harness.FakeClock(BASE_TIME)


def make_row(state="LISTED", **overrides):
    identity = load_fixture("identity_cases.json")["base_identity"]
    values = {
        "key": identity["key"],
        "marketplace": identity["marketplace"],
        "account_id": identity["account_id"],
        "item_id": identity["item_id"],
        "state": state,
        "external_listing_id": identity["external_listing_id"],
        "trade_offer_id": identity["trade_offer_id"],
        "payload_hash": identity["payload_hash"],
        "price_cents": identity["price_cents"],
        "needs_attention": False,
        "attention_reason": None,
        "created_at": harness.format_utc(BASE_TIME),
        "updated_at": harness.format_utc(BASE_TIME),
        "state_entered_at": harness.format_utc(BASE_TIME),
        "evidence": [],
    }
    values.update(overrides)
    return harness.SaleAttempt.from_dict(values)


def make_executor(tmpdir, outcome="success"):
    fixture = load_fixture("connector_outcomes.json")
    intent = copy.deepcopy(fixture["create_intent"])
    intent["outcome"] = outcome
    clock = make_clock()
    intent_store = harness.IntentStore(Path(tmpdir) / "intents")
    state_store = harness.JsonSaleAttemptStore(Path(tmpdir) / "attempts")
    connector = harness.FakeConnector()
    executor = harness.WriteAheadExecutor(intent_store, state_store, connector, clock)
    return executor, intent, connector, intent_store, state_store, clock


class ConnectorStateMachineMatrixTests(unittest.TestCase):
    def test_closed_vocabulary_load_valid_and_unknown_fails_closed(self):
        fixture = load_fixture("states.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            store = harness.JsonSaleAttemptStore(Path(tmpdir) / "attempts")
            rows = {}
            for index, state in enumerate(fixture["valid_states"]):
                rows[f"synthetic-attempt-{index}"] = make_row(
                    state=state,
                    key=f"synthetic-attempt-{index}",
                    external_listing_id=f"synthetic-external-listing-{index}",
                    trade_offer_id=f"synthetic-trade-offer-{index}",
                )
            store.save(rows)
            self.assertEqual(len(store.load()), len(fixture["valid_states"]))

            unknown_row = make_row(key="synthetic-attempt-unknown").to_dict()
            unknown_row["state"] = fixture["unknown_state"]
            payload = {key: row.to_dict() for key, row in rows.items()}
            payload["synthetic-attempt-unknown"] = unknown_row
            store.path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(harness.UnknownStateError):
                store.load()

    def test_exhaustive_transition_table_has_explicit_result_for_every_triple(self):
        states = load_fixture("states.json")
        classifications = {"Advanced", "Recovered", "Ignored", "Conflict"}
        triples = [
            (current, candidate, source)
            for current in states["valid_states"]
            for candidate in states["valid_states"]
            for source in states["sources"]
        ]
        self.assertEqual(
            len(triples),
            len(states["valid_states"]) * len(states["valid_states"]) * len(states["sources"]),
        )
        for current, candidate, source in triples:
            with self.subTest(current=current, candidate=candidate, source=source):
                decision = harness.classify_transition(current, candidate, source)
                self.assertIn(decision.classification, classifications)
                self.assertIsInstance(decision.accepted, bool)
                self.assertIsInstance(decision.attention, bool)
                self.assertTrue(decision.reason)
                if decision.classification in {"Advanced", "Recovered"}:
                    self.assertTrue(decision.accepted)
                else:
                    self.assertFalse(decision.accepted)

    def test_marketplace_cannot_claim_local_send(self):
        case = next(
            item for item in load_fixture("transition_cases.json")["required_cases"]
            if item["name"] == "marketplace_cannot_claim_local_send"
        )
        row = make_row(state=case["current"])
        result = harness.apply_transition(row, case["candidate"], case["source"], make_clock())
        self.assertEqual(result.decision.classification, case["expected_classification"])
        self.assertEqual(result.row.state, case["expected_state"])
        self.assertFalse(result.decision.accepted)

    def test_own_send_can_mark_sent_once_with_causal_timestamp(self):
        case = next(
            item for item in load_fixture("transition_cases.json")["required_cases"]
            if item["name"] == "own_send_can_mark_sent"
        )
        clock = make_clock()
        row = make_row(state=case["current"])
        result = harness.apply_transition(row, case["candidate"], case["source"], clock)
        self.assertEqual(result.decision.classification, case["expected_classification"])
        self.assertEqual(result.row.state, case["expected_state"])
        self.assertEqual(result.row.state_entered_at, harness.format_utc(BASE_TIME))
        self.assertEqual(result.row.evidence[-1]["source"], case["source"])

        repeated = harness.apply_transition(result.row, case["candidate"], case["source"], clock)
        self.assertEqual(repeated.decision.classification, "Ignored")
        self.assertEqual(len(repeated.row.evidence), len(result.row.evidence))

    def test_backward_observation_is_ignored(self):
        case = next(
            item for item in load_fixture("transition_cases.json")["required_cases"]
            if item["name"] == "backward_observation"
        )
        row = make_row(state=case["current"])
        result = harness.apply_transition(row, case["candidate"], case["source"], make_clock())
        self.assertEqual(result.decision.classification, case["expected_classification"])
        self.assertEqual(result.row.state, case["expected_state"])
        self.assertEqual(result.row.updated_at, row.updated_at)

    def test_missed_step_recovery_to_sold_is_recovered(self):
        case = next(
            item for item in load_fixture("transition_cases.json")["required_cases"]
            if item["name"] == "missed_step_recovery"
        )
        row = make_row(state=case["current"])
        result = harness.apply_transition(row, case["candidate"], case["source"], make_clock())
        self.assertEqual(result.decision.classification, case["expected_classification"])
        self.assertEqual(result.row.state, case["expected_state"])
        self.assertEqual(result.row.state_entered_at, harness.format_utc(BASE_TIME))

    def test_terminal_immutability_for_every_terminal_state(self):
        fixture = load_fixture("states.json")
        for terminal in fixture["terminal_states"]:
            for candidate in fixture["valid_states"]:
                if candidate == terminal:
                    continue
                with self.subTest(terminal=terminal, candidate=candidate):
                    row = make_row(state=terminal)
                    result = harness.apply_transition(row, candidate, "Reconciliation", make_clock())
                    self.assertEqual(result.decision.classification, "Conflict")
                    self.assertEqual(result.row.state, terminal)
                    self.assertTrue(result.row.needs_attention)

    def test_identity_conflict_retains_original_and_blocks_automation(self):
        fixture = load_fixture("identity_cases.json")
        row = make_row(state="LISTED")
        reconciled = harness.reconcile_identity(row, fixture["conflicting_identity"])
        for field in ("marketplace", "account_id", "item_id", "external_listing_id", "trade_offer_id", "payload_hash"):
            self.assertEqual(getattr(reconciled, field), fixture["base_identity"][field])
        self.assertTrue(reconciled.needs_attention)
        self.assertTrue(harness.automation_blocked(reconciled))

    def test_external_id_reuse_under_wrong_account_or_payload_conflicts(self):
        fixture = load_fixture("identity_cases.json")
        row = make_row(state="LISTED")
        for field in ("account_id", "payload_hash"):
            observation = copy.deepcopy(fixture["base_identity"])
            observation[field] = fixture["conflicting_identity"][field]
            with self.subTest(field=field):
                reconciled = harness.reconcile_identity(row, observation)
                self.assertEqual(getattr(reconciled, field), fixture["base_identity"][field])
                self.assertTrue(reconciled.needs_attention)
                self.assertTrue(harness.automation_blocked(reconciled))

    def test_fill_once_trade_offer_correlation_conflict(self):
        fixture = load_fixture("identity_cases.json")
        row = make_row(state="ITEM_SENT", trade_offer_id=None)
        first = harness.reconcile_identity(row, {"trade_offer_id": fixture["base_identity"]["trade_offer_id"]})
        self.assertEqual(first.trade_offer_id, fixture["base_identity"]["trade_offer_id"])
        self.assertFalse(first.needs_attention)
        conflict = harness.reconcile_identity(first, {"trade_offer_id": fixture["conflicting_identity"]["trade_offer_id"]})
        self.assertEqual(conflict.trade_offer_id, fixture["base_identity"]["trade_offer_id"])
        self.assertTrue(conflict.needs_attention)
        self.assertTrue(harness.automation_blocked(conflict))

    def test_pre_write_intent_persistence_failure_receives_zero_mutating_calls(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, intent_store, _, _ = make_executor(tmpdir)
            intent_store.fail_next_write = True
            result = executor.execute(intent)
            self.assertEqual(result.status, "intent_persist_failed")
            self.assertEqual(connector.mutation_count, 0)

    def test_crash_before_dispatch_classified_not_dispatched(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, intent_store, _, _ = make_executor(tmpdir)
            with self.assertRaises(harness.SimulatedCrash):
                executor.execute(intent, crash_at="before_dispatch")
            saved = intent_store.get(intent["key"])
            self.assertEqual(saved["status"], "RECORDED")
            diagnosis = executor.diagnose_intent(intent["key"], complete_snapshot=False)
            self.assertEqual(diagnosis, "not_dispatched_requires_proof")
            retry = executor.execute(intent)
            self.assertEqual(retry.status, "retry_requires_proof")
            self.assertEqual(connector.mutation_count, 0)

    def test_crash_after_dispatch_before_response_stays_ambiguous_without_duplicate_retry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, intent_store, _, _ = make_executor(tmpdir, "drop_response_after_accept")
            with self.assertRaises(harness.SimulatedCrash):
                executor.execute(intent, crash_at="after_dispatch_before_response")
            self.assertEqual(intent_store.get(intent["key"])["status"], "DISPATCHED")
            self.assertEqual(connector.mutation_count, 1)
            diagnosis = executor.diagnose_intent(intent["key"], complete_snapshot=True)
            self.assertEqual(diagnosis, "ambiguous_not_confirmed")
            retry = executor.execute(intent)
            self.assertEqual(retry.status, "manual_recovery_required")
            self.assertEqual(connector.mutation_count, 1)

    def test_crash_after_response_before_state_commit_recovers_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, intent_store, state_store, _ = make_executor(tmpdir)
            with self.assertRaises(harness.SimulatedCrash):
                executor.execute(intent, crash_at="after_response_before_state_commit")
            self.assertEqual(intent_store.get(intent["key"])["status"], "RESPONSE_RECEIVED")
            recovered = executor.recover_response_received(intent["key"])
            self.assertEqual(recovered.state, "LISTED")
            self.assertEqual(connector.mutation_count, 1)
            again = executor.recover_response_received(intent["key"])
            self.assertEqual(again.key, recovered.key)
            self.assertEqual(len(state_store.load()), 1)
            self.assertEqual(connector.mutation_count, 1)

    def test_post_success_persistence_failure_retry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, _, state_store, _ = make_executor(tmpdir)
            state_store.fail_next_write = True
            with self.assertRaises(harness.StorageWriteError):
                executor.execute(intent)
            recovered = executor.recover_response_received(intent["key"])
            self.assertEqual(recovered.state, "LISTED")
            duplicate = executor.execute(intent)
            self.assertEqual(duplicate.status, "duplicate_exact")
            self.assertEqual(connector.mutation_count, 1)
            self.assertEqual(len(state_store.load()), 1)

    def test_timeout_then_object_appears_reconciles_without_second_mutation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, _, state_store, _ = make_executor(tmpdir, "timeout_after_accept")
            result = executor.execute(intent)
            self.assertEqual(result.status, "ambiguous")
            recovered = executor.reconcile_dispatched_intent(intent["key"])
            self.assertEqual(recovered.state, "LISTED")
            self.assertEqual(connector.mutation_count, 1)
            self.assertEqual(len(state_store.load()), 1)

    def test_timeout_then_object_absent_does_not_prove_non_delivery(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, _, state_store, _ = make_executor(tmpdir, "timeout_no_accept")
            result = executor.execute(intent)
            self.assertEqual(result.status, "ambiguous")
            diagnosis = executor.diagnose_intent(intent["key"], complete_snapshot=True)
            self.assertEqual(diagnosis, "ambiguous_not_confirmed")
            self.assertEqual(state_store.load(), {})
            self.assertEqual(connector.mutation_count, 1)

    def test_partial_batch_reconciles_one_and_leaves_two_unresolved(self):
        fixture = load_fixture("connector_outcomes.json")["batch"]
        with tempfile.TemporaryDirectory() as tmpdir:
            state_store = harness.JsonSaleAttemptStore(Path(tmpdir) / "attempts")
            connector = harness.FakeConnector()
            result = harness.execute_partial_batch_fixture(
                connector,
                state_store,
                make_clock(),
                fixture["key"],
                fixture["items"],
                fixture["succeeded_before_transport_error"],
            )
            self.assertEqual(result.reconciled_items, fixture["succeeded_before_transport_error"])
            self.assertEqual(result.unresolved_items, fixture["items"][1:])
            self.assertFalse(result.blind_retry_permitted)
            self.assertEqual(connector.batch_mutation_count, 1)
            self.assertEqual(len(state_store.load()), 1)

    def test_duplicate_retry_same_payload_one_write_one_result(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, _, state_store, _ = make_executor(tmpdir)
            first = executor.execute(intent)
            second = executor.execute(copy.deepcopy(intent))
            self.assertEqual(first.status, "completed")
            self.assertEqual(second.status, "duplicate_exact")
            self.assertEqual(connector.mutation_count, 1)
            self.assertEqual(len(state_store.load()), 1)

    def test_same_key_changed_price_conflicts_and_blocks(self):
        fixture = load_fixture("connector_outcomes.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, intent_store, _, _ = make_executor(tmpdir)
            executor.execute(intent)
            changed = copy.deepcopy(intent)
            changed["price_cents"] = fixture["changed_price_cents"]
            changed["payload"]["price_cents"] = fixture["changed_price_cents"]
            conflict = executor.execute(changed)
            self.assertEqual(conflict.status, "conflict")
            self.assertEqual(intent_store.get(intent["key"])["conflict"], "payload_hash_mismatch")
            self.assertEqual(connector.mutation_count, 1)

    def test_complete_absence_cancellation_with_evidence_metadata(self):
        snapshot = load_fixture("snapshots.json")["complete_absent"]
        row = make_row(state="LISTED", external_listing_id="synthetic-absent-listing")
        reconciled = harness.reconcile_absence({"synthetic-row": row}, snapshot, make_clock())
        result = reconciled.rows["synthetic-row"]
        self.assertEqual(result.state, "CANCELLED")
        self.assertEqual(result.evidence[-1]["snapshot_complete"], True)
        self.assertEqual(result.evidence[-1]["source"], "Reconciliation")

    def test_incomplete_absence_preservation(self):
        snapshot = load_fixture("snapshots.json")["incomplete_absent"]
        row = make_row(state="LISTED", external_listing_id="synthetic-absent-listing")
        reconciled = harness.reconcile_absence({"synthetic-row": row}, snapshot, make_clock())
        self.assertEqual(reconciled.rows["synthetic-row"].state, "LISTED")
        self.assertEqual(reconciled.preserved_uncertain, ["synthetic-row"])

    def test_inflight_absence_protection(self):
        snapshot = load_fixture("snapshots.json")["complete_absent"]
        states = load_fixture("states.json")["protected_states"]
        rows = {}
        for state in states:
            key = f"synthetic-inflight-{state.lower().replace('_', '-')}"
            rows[key] = make_row(key=key, state=state, external_listing_id=f"synthetic-{state.lower()}")
        rows["synthetic-attention-row"] = make_row(
            key="synthetic-attention-row", state="LISTED", needs_attention=True
        )
        reconciled = harness.reconcile_absence(rows, snapshot, make_clock())
        for key, row in rows.items():
            self.assertEqual(reconciled.rows[key].state, row.state)
        self.assertEqual(sorted(reconciled.protected), sorted(rows))

    def test_manual_out_of_band_sale_recovery(self):
        event = load_fixture("history_events.json")["manual_out_of_band_sale"]
        result = harness.ingest_history({}, [event], make_clock())
        self.assertEqual(result.created_count, 1)
        row = next(iter(result.rows.values()))
        self.assertEqual(row.state, "SOLD")
        self.assertEqual(row.evidence[-1]["source"], "History")
        self.assertEqual(row.evidence[-1]["causality"], "external_history")
        self.assertNotIn("ITEM_SENT", json.dumps(row.to_dict()))

    def test_duplicate_history_replay_idempotent(self):
        event = load_fixture("history_events.json")["manual_out_of_band_sale"]
        reordered = dict(reversed(list(event.items())))
        result = harness.ingest_history({}, [event, reordered], make_clock())
        self.assertEqual(result.created_count, 1)
        self.assertEqual(result.duplicate_count, 1)
        self.assertEqual(result.money_fact_count, 1)
        self.assertEqual(len(result.rows), 1)
        replay = harness.ingest_history(result.rows, [copy.deepcopy(event)], make_clock())
        self.assertEqual(replay.created_count, 0)
        self.assertEqual(replay.duplicate_count, 1)
        self.assertEqual(replay.money_fact_count, 1)
        self.assertEqual(len(replay.rows), 1)

    def test_conflicting_history_replay_quarantines(self):
        fixture = load_fixture("history_events.json")
        result = harness.ingest_history(
            {}, [fixture["manual_out_of_band_sale"], fixture["conflicting_sale"]], make_clock()
        )
        self.assertEqual(result.conflict_count, 1)
        self.assertEqual(len(result.rows), 1)
        row = next(iter(result.rows.values()))
        self.assertEqual(row.item_id, fixture["manual_out_of_band_sale"]["item_id"])
        self.assertEqual(result.quarantined[0]["external_trade_id"], fixture["conflicting_sale"]["external_trade_id"])

    def test_rate_limit_outcome_blocks_retry_window(self):
        fixture = load_fixture("connector_outcomes.json")["rate_limit"]
        with tempfile.TemporaryDirectory() as tmpdir:
            executor, intent, connector, _, _, clock = make_executor(tmpdir, "rate_limited")
            result = executor.execute(intent)
            self.assertEqual(result.status, "rate_limited")
            self.assertEqual(result.retry_after_seconds, fixture["retry_after_seconds"])
            self.assertEqual(connector.mutation_count, 1)
            clock.advance(fixture["probe_before_seconds"])
            blocked = executor.execute(intent)
            self.assertEqual(blocked.status, "rate_limit_blocked")
            restarted = harness.WriteAheadExecutor(
                executor.intent_store, executor.state_store, connector, clock
            )
            restarted_blocked = restarted.execute(intent)
            self.assertEqual(restarted_blocked.status, "rate_limit_blocked")
            self.assertEqual(connector.mutation_count, 1)

    def test_malformed_response_is_ambiguous_no_success_write(self):
        for outcome in ("malformed_after_accept", "non_json_after_accept"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmpdir:
                executor, intent, connector, intent_store, state_store, _ = make_executor(tmpdir, outcome)
                result = executor.execute(intent)
                self.assertEqual(result.status, "ambiguous")
                self.assertEqual(intent_store.get(intent["key"])["status"], "AMBIGUOUS")
                self.assertEqual(state_store.load(), {})
                self.assertEqual(connector.mutation_count, 1)

    def test_snapshot_clock_skew_coverage_prevents_false_absence(self):
        fixture = load_fixture("snapshots.json")
        row = make_row(
            state="LISTED",
            external_listing_id="synthetic-absent-listing",
            updated_at=fixture["row_updated_after_skewed_coverage"],
        )
        reconciled = harness.reconcile_absence({"synthetic-row": row}, fixture["clock_skewed"], make_clock())
        self.assertEqual(reconciled.rows["synthetic-row"].state, "LISTED")
        self.assertEqual(reconciled.preserved_uncertain, ["synthetic-row"])
        self.assertIn("coverage", reconciled.reasons["synthetic-row"])

    def test_redaction_fixture_omits_sensitive_values(self):
        fixture = load_fixture("redaction_evidence.json")
        redacted = harness.redact_evidence(fixture["raw_evidence"])
        encoded = json.dumps(redacted, sort_keys=True)
        for literal in fixture["sensitive_literals"]:
            self.assertNotIn(literal, encoded)
        self.assertEqual(redacted["nested"]["safe_operation"], "create_listing")
        self.assertTrue(redacted["nested"]["synthetic_fixture"])
        self.assertTrue(redacted["api_key"].startswith("redacted-sha256:"))


    def test_redaction_digests_sensitive_nested_containers(self):
        fixture = load_fixture("redaction_evidence.json")
        redacted = harness.redact_evidence(fixture["raw_evidence"])
        container = redacted["nested_container"]["session"]
        self.assertIsInstance(container, str)
        self.assertTrue(container.startswith("redacted-sha256:"))
        encoded = json.dumps(redacted, sort_keys=True)
        self.assertNotIn("SYNTHETIC_SESSION_NESTED_VALUE_DO_NOT_USE", encoded)
        self.assertNotIn("safe_operation", container)

    def test_reversed_snapshot_coverage_interval_preserves_absence(self):
        row = make_row(state="LISTED", external_listing_id="synthetic-absent-listing")
        snapshot = copy.deepcopy(load_fixture("snapshots.json")["complete_absent"])
        snapshot["coverage_started_at"], snapshot["coverage_completed_at"] = (
            snapshot["coverage_completed_at"],
            snapshot["coverage_started_at"],
        )
        reconciled = harness.reconcile_absence({"synthetic-row": row}, snapshot, make_clock())
        self.assertEqual(reconciled.rows["synthetic-row"].state, "LISTED")
        self.assertEqual(reconciled.cancelled, [])
        self.assertEqual(reconciled.preserved_uncertain, ["synthetic-row"])

    def test_malformed_identity_observation_types_fail_closed(self):
        row = make_row(state="ITEM_SENT", trade_offer_id=None)
        malformed_observations = [
            {"trade_offer_id": 123},
            {"external_listing_id": ["synthetic-external-listing-002"]},
            {"payload_hash": {"value": "synthetic-payload-hash-002"}},
        ]
        for observation in malformed_observations:
            with self.subTest(observation=observation):
                with self.assertRaises(harness.ValidationError):
                    harness.reconcile_identity(row, observation)

    def test_unknown_intent_operation_fails_closed(self):
        intent = copy.deepcopy(load_fixture("connector_outcomes.json")["create_intent"])
        intent["operation"] = "delete_listing_without_fixture_support"
        with self.assertRaises(harness.ValidationError):
            harness.validate_intent(intent)

    def test_fake_clock_rejects_nonfinite_advance_values(self):
        clock = make_clock()
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(harness.ValidationError):
                    clock.advance(value)


    def test_snapshot_observed_ids_must_be_list_of_non_empty_strings(self):
        row = make_row(state="LISTED", external_listing_id="synthetic-absent-listing")
        for malformed in (
            "synthetic-absent-listing",
            [None],
            [123],
            ["synthetic-observed-listing", ""],
        ):
            snapshot = copy.deepcopy(load_fixture("snapshots.json")["complete_absent"])
            snapshot["observed_external_listing_ids"] = malformed
            with self.subTest(malformed=malformed):
                with self.assertRaises(harness.ValidationError):
                    harness.reconcile_absence({"synthetic-row": row}, snapshot, make_clock())

    def test_history_events_validate_types_and_synthetic_identity_before_rows(self):
        valid = load_fixture("history_events.json")["manual_out_of_band_sale"]
        malformed_events = []
        for field, value in (
            ("history_id", 7),
            ("external_trade_id", 99),
            ("marketplace", ""),
            ("account_id", "real-account-looking-value"),
            ("item_id", None),
            ("amount_cents", "1000"),
            ("amount_cents", 2**53),
        ):
            event = copy.deepcopy(valid)
            event[field] = value
            malformed_events.append((field, event))
        for field, event in malformed_events:
            with self.subTest(field=field):
                with self.assertRaises(harness.ValidationError):
                    harness.ingest_history({}, [event], make_clock())

    def test_fake_clock_rejects_huge_advance_values(self):
        clock = make_clock()
        for value in (10**20, 1e20):
            with self.subTest(value=value):
                with self.assertRaises(harness.ValidationError):
                    clock.advance(value)

    def test_empty_snapshot_and_history_inputs_are_noop_not_cancellations(self):
        row = make_row(state="LISTED")
        empty_snapshot = {
            "complete": True,
            "coverage_started_at": None,
            "coverage_completed_at": None,
            "observed_external_listing_ids": load_fixture("edge_values.json")["empty_list"],
        }
        reconciled = harness.reconcile_absence({"synthetic-row": row}, empty_snapshot, make_clock())
        self.assertEqual(reconciled.rows["synthetic-row"].state, "LISTED")
        history = harness.ingest_history({}, [], make_clock())
        self.assertEqual(history.rows, {})
        self.assertEqual(history.money_fact_count, 0)

    def test_null_and_unknown_identity_values_fail_closed(self):
        values = make_row().to_dict()
        for field in ("key", "marketplace", "account_id", "item_id", "state"):
            broken = copy.deepcopy(values)
            broken[field] = load_fixture("edge_values.json")["null_value"]
            with self.subTest(field=field):
                with self.assertRaises(harness.ValidationError):
                    harness.SaleAttempt.from_dict(broken)

    def test_persisted_timestamps_must_be_utc_when_present(self):
        values = make_row().to_dict()
        for field in ("created_at", "updated_at", "state_entered_at"):
            broken = copy.deepcopy(values)
            broken[field] = "2026-01-02T00:00:00+01:00"
            with self.subTest(field=field):
                with self.assertRaises(harness.ValidationError):
                    harness.SaleAttempt.from_dict(broken)

    def test_non_synthetic_and_json_unsafe_intent_values_fail_closed(self):
        fixture = load_fixture("connector_outcomes.json")
        for field in ("key", "marketplace", "account_id", "item_id"):
            intent = copy.deepcopy(fixture["create_intent"])
            intent[field] = "fixture-value-without-synthetic-prefix"
            with self.subTest(field=field):
                with self.assertRaises(harness.ValidationError):
                    harness.validate_intent(intent)
        unsafe = copy.deepcopy(fixture["create_intent"])
        unsafe["price_cents"] = 2**53
        with self.assertRaises(harness.ValidationError):
            harness.validate_intent(unsafe)

    def test_zero_negative_huge_and_unicode_payloads_have_stable_distinct_hashes(self):
        fixture = load_fixture("edge_values.json")
        hashes = {
            harness.payload_hash({"price_cents": value, "synthetic_fixture": True})
            for value in fixture["price_values"]
        }
        self.assertEqual(len(hashes), len(fixture["price_values"]))
        unicode_hash = harness.payload_hash({"text": fixture["unicode_text"]})
        self.assertEqual(unicode_hash, harness.payload_hash({"text": fixture["unicode_text"]}))
        self.assertNotIn(unicode_hash, hashes)

    def test_unicode_identity_roundtrip_and_redaction(self):
        fixture = load_fixture("identity_cases.json")["unicode_identity"]
        row = make_row(**fixture)
        encoded = json.dumps(row.to_dict(), ensure_ascii=False, sort_keys=True)
        self.assertIn("皮肤", encoded)
        decoded = harness.SaleAttempt.from_dict(json.loads(encoded))
        self.assertEqual(decoded.item_id, fixture["item_id"])
        redacted = json.dumps(harness.redact_evidence(row.to_dict()), ensure_ascii=False, sort_keys=True)
        self.assertNotIn(fixture["account_id"], redacted)
        self.assertNotIn(fixture["item_id"], redacted)

    def test_duplicate_json_keys_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = harness.JsonSaleAttemptStore(Path(tmpdir) / "attempts")
            row = make_row()
            payload = json.dumps({"row": row.to_dict()})
            duplicate_key_payload = payload.replace('"key"', '"key"', 1)
            duplicate_key_payload = duplicate_key_payload.replace(
                '"key": "synthetic-attempt-001"',
                '"key": "synthetic-attempt-001", "key": "synthetic-attempt-001-copy"',
                1,
            )
            store.path.parent.mkdir(parents=True, exist_ok=True)
            store.path.write_text(duplicate_key_payload, encoding="utf-8")
            with self.assertRaises(harness.DuplicateKeyError):
                store.load()

    def test_out_of_order_history_replay_still_detects_conflict(self):
        fixture = load_fixture("history_events.json")
        forward = harness.ingest_history(
            {}, [fixture["manual_out_of_band_sale"], fixture["conflicting_sale"]], make_clock()
        )
        reverse = harness.ingest_history(
            {}, [fixture["conflicting_sale"], fixture["manual_out_of_band_sale"]], make_clock()
        )
        self.assertEqual(forward.conflict_count, 1)
        self.assertEqual(reverse.conflict_count, 1)
        self.assertEqual(len(forward.rows), 1)
        self.assertEqual(len(reverse.rows), 1)

    def test_concurrent_transition_updates_are_serialized_and_single_winner(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = harness.JsonSaleAttemptStore(Path(tmpdir) / "attempts")
            row = make_row(state="LISTED")
            store.save({row.key: row})

            def advance_once(index):
                clock = harness.FakeClock(BASE_TIME + timedelta(seconds=index))
                return store.update_row(
                    row.key,
                    lambda current: harness.apply_transition(current, "ITEM_SENT", "AccountAction", clock),
                ).decision.classification

            with ThreadPoolExecutor(max_workers=8) as pool:
                classifications = list(pool.map(advance_once, range(8)))
            self.assertEqual(classifications.count("Advanced"), 1)
            self.assertEqual(classifications.count("Ignored"), 7)
            self.assertEqual(store.load()[row.key].state, "ITEM_SENT")

    def test_fake_clock_requires_utc_and_rejects_negative_or_naive_time(self):
        with self.assertRaises(harness.ValidationError):
            harness.FakeClock(datetime(2026, 1, 2, 0, 0, 0))
        non_utc = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone(timedelta(hours=1)))
        with self.assertRaises(harness.ValidationError):
            harness.FakeClock(non_utc)
        clock = make_clock()
        clock.advance(0)
        with self.assertRaises(harness.ValidationError):
            clock.advance(-1)
        self.assertEqual(harness.parse_utc("2026-01-02T00:00:00Z"), BASE_TIME)
        with self.assertRaises(harness.ValidationError):
            harness.parse_utc("2026-01-02T00:00:00+01:00")

    def test_fixture_identity_fields_are_explicitly_synthetic(self):
        identity_keys = {
            "key",
            "marketplace",
            "account_id",
            "item_id",
            "external_listing_id",
            "external_trade_id",
            "trade_offer_id",
            "payload_hash",
            "history_id",
        }

        def walk(value, path):
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = f"{path}.{key}"
                    if key in identity_keys and isinstance(child, str):
                        self.assertTrue(
                            child.startswith("synthetic"),
                            f"{child_path} must use an explicit synthetic identifier",
                        )
                    walk(child, child_path)
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    walk(child, f"{path}[{index}]")

        for fixture_path in sorted(FIXTURE_DIR.glob("*.json")):
            walk(json.loads(fixture_path.read_text(encoding="utf-8")), fixture_path.name)

    def test_fixture_backed_offline_command_summary_is_deterministic(self):
        script = Path(__file__).parent / "connector_state_machine_harness.py"
        command = [sys.executable, "-X", "utf8", str(script), str(FIXTURE_DIR)]
        first = subprocess.run(command, check=True, capture_output=True, text=True)
        second = subprocess.run(command, check=True, capture_output=True, text=True)
        self.assertEqual(first.stdout, second.stdout)
        summary = json.loads(first.stdout)
        self.assertEqual(summary["result"], "ok")
        states = load_fixture("states.json")
        self.assertEqual(summary["fixture_files"], len(list(FIXTURE_DIR.glob("*.json"))))
        self.assertEqual(
            summary["transition_triples"],
            len(states["valid_states"]) * len(states["valid_states"]) * len(states["sources"]),
        )
        self.assertEqual(summary["valid_states"], len(states["valid_states"]))
        self.assertEqual(summary["required_cases"], len(load_fixture("transition_cases.json")["required_cases"]))
        self.assertTrue(summary["redaction_verified"])
        self.assertEqual(sum(summary["classification_counts"].values()), summary["transition_triples"])


if __name__ == "__main__":
    unittest.main()
