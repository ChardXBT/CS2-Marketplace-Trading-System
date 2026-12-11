"""Fail-closed validation drills for the durable offline fake connector.

These tests use temporary directories, synthetic fixture identifiers, and separate
Python processes where process durability or an abandoned write matters. They do
not use runtime state, credentials, network access, or a marketplace.
"""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

import connector_state_machine_harness as harness
from test_connector_state_machine_multiprocess import (
    process_context,
    load_fixture,
    read_process_result,
    run_processes,
    write_process_result,
)


def make_intent(**overrides):
    intent = copy.deepcopy(load_fixture("connector_outcomes.json")["create_intent"])
    intent.update(overrides)
    return intent


def valid_listing(external_id="synthetic-external-write-1"):
    return {
        "external_listing_id": external_id,
        "marketplace": "synthetic-marketplace",
        "account_id": "synthetic-account-001",
        "item_id": "synthetic-item-001",
        "price_cents": 1000,
        "payload": {"item_id": "synthetic-item-001", "synthetic_fixture": True},
    }


def write_state(connector, state):
    connector.path.parent.mkdir(parents=True, exist_ok=True)
    connector.path.write_text(state, encoding="utf-8")


def write_state_json(connector, state):
    write_state(connector, json.dumps(state, sort_keys=True) + "\n")


def state_bytes(connector):
    return connector.path.read_bytes() if connector.path.exists() else None


def abandon_durable_write_worker(root):
    connector = harness.DurableFakeConnector(Path(root) / "connector")
    connector.process_lock.acquire()
    temporary = connector.path.with_name(connector.path.name + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text('{"mutation_count":', encoding="utf-8")
    os._exit(0)


def probe_durable_state_worker(root):
    result_path = Path(root) / "probe-result.json"
    try:
        connector = harness.DurableFakeConnector(Path(root) / "connector")
        write_process_result(result_path, {"mutation_count": connector.total_mutation_count()})
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(result_path, {"error": type(exc).__name__, "message": str(exc)})


class DurableFakeConnectorHardeningTests(unittest.TestCase):
    def test_counter_cannot_reuse_or_precede_an_existing_listing_id(self):
        for suffix in ("1", "3"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmpdir:
                connector = harness.DurableFakeConnector(Path(tmpdir))
                key = "synthetic-external-write-" + suffix
                write_state_json(connector, {
                    "mutation_count": 1, "next_listing": 1, "remote_listings": {key: valid_listing(key)}
                })
                before = state_bytes(connector)
                with self.assertRaises(harness.ValidationError):
                    connector.create_listing(make_intent(), "success")
                self.assertEqual(state_bytes(connector), before)
                self.assertEqual(connector.mutation_count, 0)

    def test_redaction_masks_sensitive_containers_before_nested_values(self):
        evidence = {"token": {"value": "opaque"}, "session": [{"nested": "opaque"}], "safe": "public"}
        result = harness.redact_evidence(evidence)
        self.assertNotIn("opaque", json.dumps(result))
        self.assertEqual(result["safe"], "public")

    def test_durable_connector_rejects_corrupt_json_without_mutating_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            write_state(connector, '{"mutation_count":')
            before = state_bytes(connector)

            with self.assertRaises(json.JSONDecodeError):
                connector.total_mutation_count()
            with self.assertRaises(json.JSONDecodeError):
                connector.create_listing(make_intent(), "success")

            self.assertEqual(state_bytes(connector), before)
            self.assertEqual(connector.mutation_count, 0)
            self.assertEqual(connector.remote_listings, {})

    def test_durable_connector_rejects_non_object_state_without_mutating_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            write_state(connector, "[]\n")
            before = state_bytes(connector)

            with self.assertRaises(harness.ValidationError):
                connector.total_mutation_count()
            with self.assertRaises(harness.ValidationError):
                connector.create_listing(make_intent(), "success")

            self.assertEqual(state_bytes(connector), before)
            self.assertEqual(connector.mutation_count, 0)

    def test_durable_connector_rejects_negative_boolean_and_non_integer_counters(self):
        counter_cases = [
            {"mutation_count": -1, "next_listing": 1},
            {"mutation_count": 0, "next_listing": 0},
            {"mutation_count": True, "next_listing": 1},
            {"mutation_count": 0, "next_listing": True},
            {"mutation_count": "0", "next_listing": 1},
            {"mutation_count": 0, "next_listing": 1.5},
            {"mutation_count": harness.MAX_JSON_SAFE_INTEGER + 1, "next_listing": 1},
            {"mutation_count": 0, "next_listing": harness.MAX_JSON_SAFE_INTEGER + 1},
        ]
        for counters in counter_cases:
            with self.subTest(counters=counters), tempfile.TemporaryDirectory() as tmpdir:
                connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
                state = {"mutation_count": 0, "next_listing": 1, "remote_listings": {}}
                state.update(counters)
                write_state_json(connector, state)
                before = state_bytes(connector)

                with self.assertRaises(harness.ValidationError):
                    connector.total_mutation_count()
                self.assertEqual(state_bytes(connector), before)

    def test_durable_connector_rejects_malformed_listing_rows(self):
        valid = valid_listing()
        row_cases = []
        for field in ("external_listing_id", "marketplace", "account_id", "item_id", "price_cents", "payload"):
            missing = copy.deepcopy(valid)
            missing.pop(field)
            row_cases.append(("missing-" + field, missing))
        wrong_types = copy.deepcopy(valid)
        wrong_types["marketplace"] = None
        row_cases.append(("null-marketplace", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["price_cents"] = True
        row_cases.append(("boolean-price", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["price_cents"] = -1
        row_cases.append(("negative-price", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["price_cents"] = 0
        row_cases.append(("zero-price", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["price_cents"] = harness.MAX_JSON_SAFE_INTEGER + 1
        row_cases.append(("huge-price", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["payload"] = []
        row_cases.append(("non-object-payload", wrong_types))
        wrong_types = copy.deepcopy(valid)
        wrong_types["unexpected"] = "synthetic-extra-field"
        row_cases.append(("unexpected-field", wrong_types))
        row_cases.append(("non-object-row", []))

        for name, row in row_cases:
            with self.subTest(row_case=name), tempfile.TemporaryDirectory() as tmpdir:
                connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
                write_state_json(
                    connector,
                    {"mutation_count": 0, "next_listing": 2, "remote_listings": {valid["external_listing_id"]: row}},
                )

                with self.assertRaises(harness.ValidationError):
                    connector.total_mutation_count()

    def test_durable_connector_rejects_missing_and_unknown_state_fields(self):
        state_cases = [
            ("missing-mutation_count", {"next_listing": 1, "remote_listings": {}}),
            ("missing-next_listing", {"mutation_count": 0, "remote_listings": {}}),
            ("missing-remote_listings", {"mutation_count": 0, "next_listing": 1}),
            (
                "unknown-field",
                {"mutation_count": 0, "next_listing": 1, "remote_listings": {}, "synthetic_extra": True},
            ),
        ]
        for name, state in state_cases:
            with self.subTest(state_case=name), tempfile.TemporaryDirectory() as tmpdir:
                connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
                write_state_json(connector, state)

                with self.assertRaises(harness.ValidationError):
                    connector.total_mutation_count()

    def test_durable_connector_accepts_valid_unicode_listing_row(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            row = valid_listing("synthetic-external-write-ünicode-1")
            row["marketplace"] = "synthetic-marketplace-ünicode"
            row["item_id"] = "synthetic-item-ünicode"
            write_state_json(
                connector,
                {"mutation_count": 0, "next_listing": 2, "remote_listings": {row["external_listing_id"]: row}},
            )

            self.assertEqual(connector.total_mutation_count(), 0)

    def test_durable_connector_rejects_listing_key_mismatch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            write_state_json(
                connector,
                {
                    "mutation_count": 0,
                    "next_listing": 2,
                    "remote_listings": {"synthetic-store-key": valid_listing("synthetic-row-id")},
                },
            )

            with self.assertRaises(harness.ValidationError):
                connector.find_listing_for_intent(make_intent())

    def test_durable_connector_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            write_state(
                connector,
                '{"mutation_count":0,"mutation_count":1,"next_listing":1,"remote_listings":{}}\n',
            )
            before = state_bytes(connector)

            with self.assertRaises(harness.DuplicateKeyError):
                connector.total_mutation_count()
            self.assertEqual(state_bytes(connector), before)

    def test_durable_connector_create_batch_fails_closed_without_partial_mutation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            fixture = load_fixture("connector_outcomes.json")["batch"]

            with self.assertRaises(harness.ValidationError):
                connector.create_batch(fixture["items"], fixture["succeeded_before_transport_error"])

            self.assertFalse(connector.path.exists())
            self.assertEqual(connector.batch_mutation_count, 0)
            self.assertEqual(connector.mutation_count, 0)
            self.assertEqual(connector.remote_listings, {})
            self.assertEqual(connector.total_mutation_count(), 0)

    def test_durable_connector_never_writes_malformed_listing_row(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            connector = harness.DurableFakeConnector(Path(tmpdir) / "connector")
            intent = make_intent(price_cents=-1)

            with self.assertRaises(harness.ValidationError):
                connector.create_listing(intent, "success")

            state = harness.json_loads_fail_closed(connector.path.read_text(encoding="utf-8"))
            self.assertEqual(state["remote_listings"], {})
            self.assertEqual(state["mutation_count"], 1)

    def test_multiprocess_abandoned_partial_temporary_write_does_not_corrupt_durable_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ctx = process_context()
            process = ctx.Process(target=abandon_durable_write_worker, args=(str(root),))
            run_processes(self, [process])
            self.assertEqual(process.exitcode, 0)

            connector = harness.DurableFakeConnector(root / "connector")
            temporary = connector.path.with_name(connector.path.name + ".tmp")
            self.assertEqual(temporary.read_text(encoding="utf-8"), '{"mutation_count":')
            response = connector.create_listing(make_intent(), "success")

            self.assertIsInstance(response["external_listing_id"], str)
            self.assertFalse(temporary.exists(), "abandoned durable temporary write was not replaced atomically")
            self.assertEqual(connector.total_mutation_count(), 1)
            self.assertIsNotNone(connector.find_listing_for_intent(make_intent()))

    def test_multiprocess_probe_fail_closed_after_corrupt_state_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            connector = harness.DurableFakeConnector(root / "connector")
            write_state(connector, '{"mutation_count":0,"next_listing":1,"remote_listings":[]}\n')

            ctx = process_context()
            process = ctx.Process(target=probe_durable_state_worker, args=(str(root),))
            run_processes(self, [process])
            self.assertEqual(process.exitcode, 0)
            result = read_process_result(root / "probe-result.json")
            self.assertEqual(result["error"], "ValidationError")
            self.assertNotIn("mutation_count", result)


if __name__ == "__main__":
    unittest.main()
