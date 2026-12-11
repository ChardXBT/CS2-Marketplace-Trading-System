"""Multi-process contention tests for the offline connector state-machine harness.

These tests use separate Python processes, temporary directories, fake connectors,
and synthetic fixture identifiers only. They never use threads as a substitute for
process contention, runtime state, credentials, network access, or a marketplace.
"""

import copy
import json
import multiprocessing
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import connector_state_machine_harness as harness


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "connector_state_machine"
BASE_TIME = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
PROCESS_JOIN_TIMEOUT_SECONDS = 10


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


def write_process_result(path, payload):
    Path(path).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def file_barrier(directory, expected_processes, timeout_seconds=5):
    directory = Path(directory)
    marker = directory / f"ready-{os.getpid()}"
    marker.write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + timeout_seconds
    while len(list(directory.glob("ready-*"))) < expected_processes:
        if time.monotonic() >= deadline:
            raise TimeoutError("timed out waiting for synthetic process barrier")
        time.sleep(0.005)


class SlowFakeConnector(harness.FakeConnector):
    """Fake connector with a delay that makes overlapping writer scheduling observable."""

    def create_listing(self, intent, outcome):
        time.sleep(0.15)
        return super().create_listing(intent, outcome)


class RaceInstrumentedIntentStore(harness.IntentStore):
    """Intent store with delayed writes so simultaneous processes expose lost-write races."""

    def _save(self, intents):
        time.sleep(0.05)
        return super()._save(intents)


class RaceInstrumentedSaleAttemptStore(harness.JsonSaleAttemptStore):
    """Row store with delayed writes so simultaneous processes expose lost-update races."""

    def save(self, rows):
        time.sleep(0.05)
        return super().save(rows)


def executor_worker(root, worker_index, intent, changed_price):
    result_path = Path(root) / f"executor-result-{worker_index}.json"
    try:
        file_barrier(Path(root) / "barrier", 2)
        local_intent = copy.deepcopy(intent)
        if changed_price:
            fixture = load_fixture("connector_outcomes.json")
            local_intent["price_cents"] = fixture["changed_price_cents"]
            local_intent["payload"]["price_cents"] = fixture["changed_price_cents"]

        intent_store = RaceInstrumentedIntentStore(Path(root) / "intents")
        state_store = RaceInstrumentedSaleAttemptStore(Path(root) / "attempts")
        connector = SlowFakeConnector()
        executor = harness.WriteAheadExecutor(intent_store, state_store, connector, make_clock())
        outcome = executor.execute(local_intent)
        stored = intent_store.get(local_intent["key"])
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "outcome": outcome.status,
                "reason": outcome.reason,
                "mutations": connector.mutation_count,
                "stored_status": stored.get("status") if stored else None,
                "conflict": stored.get("conflict") if stored else None,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(
            result_path,
            {"worker_index": worker_index, "error": type(exc).__name__, "message": str(exc)},
        )


def transition_worker(root, worker_index):
    result_path = Path(root) / f"transition-result-{worker_index}.json"
    try:
        file_barrier(Path(root) / "barrier", 2)
        store = harness.JsonSaleAttemptStore(Path(root) / "attempts")
        clock = make_clock()

        def slow_transition(row):
            time.sleep(0.15)
            return harness.apply_transition(row, "ITEM_SENT", "AccountAction", clock)

        result = store.update_row(load_fixture("identity_cases.json")["base_identity"]["key"], slow_transition)
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "classification": result.decision.classification,
                "accepted": result.decision.accepted,
                "state": result.row.state,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(
            result_path,
            {"worker_index": worker_index, "error": type(exc).__name__, "message": str(exc)},
        )


def wait_for_file(path, timeout_seconds=5):
    path = Path(path)
    deadline = time.monotonic() + timeout_seconds
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"timed out waiting for {path.name}")
        time.sleep(0.005)


def holding_write_worker(root):
    store = harness.JsonSaleAttemptStore(Path(root) / "attempts")
    with store.process_lock.locked():
        Path(root, "holder-ready").write_text("ready", encoding="utf-8")
        # Process startup time varies. Start the contention interval only
        # once the waiting process has reached the write boundary.
        wait_for_file(Path(root) / "waiter-ready")
        time.sleep(0.4)
        rows = store.load()
        holder_row = make_row(
            state="LISTED",
            key="synthetic-holder-row",
            item_id="synthetic-holder-item",
            external_listing_id="synthetic-holder-listing",
            trade_offer_id="synthetic-holder-offer",
        )
        rows[holder_row.key] = holder_row
        store.save(rows)


def waiting_write_worker(root):
    result_path = Path(root) / "waiting-write-result.json"
    try:
        wait_for_file(Path(root) / "holder-ready")
        started = time.monotonic()
        Path(root, "waiter-ready").write_text("ready", encoding="utf-8")
        store = harness.JsonSaleAttemptStore(Path(root) / "attempts")
        clock = make_clock()

        def timed_transition(row):
            time.sleep(0.1)
            return harness.apply_transition(row, "ITEM_SENT", "AccountAction", clock)

        result = store.update_row(load_fixture("identity_cases.json")["base_identity"]["key"], timed_transition)
        write_process_result(
            result_path,
            {
                "classification": result.decision.classification,
                "accepted": result.decision.accepted,
                "elapsed_seconds": time.monotonic() - started,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(result_path, {"error": type(exc).__name__, "message": str(exc)})


def abandoning_write_worker(root):
    store = harness.JsonSaleAttemptStore(Path(root) / "attempts")
    store.process_lock.acquire()
    temporary = store.path.with_name(store.path.name + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text('{"synthetic-partial-write":', encoding="utf-8")
    os._exit(0)


class CrashingPartialBatchRecoveryStore(harness.JsonSaleAttemptStore):
    """Store whose first synthetic batch-recovery save crashes inside reconciliation."""

    def save(self, rows):
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text('{"synthetic-partial-batch-write":', encoding="utf-8")
        os._exit(1)


def partial_batch_worker(root, worker_index, batch_key, items, succeeded_items):
    result_path = Path(root) / f"partial-batch-result-{worker_index}.json"
    try:
        file_barrier(Path(root) / "barrier", 2)
        store = RaceInstrumentedSaleAttemptStore(Path(root) / "attempts")
        result = harness.execute_partial_batch_fixture(
            harness.FakeConnector(),
            store,
            make_clock(),
            batch_key,
            items,
            succeeded_items,
        )
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "status": "ok",
                "batch_key": batch_key,
                "succeeded_items": list(succeeded_items),
                "reconciled_items": result.reconciled_items,
                "unresolved_items": result.unresolved_items,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "batch_key": batch_key,
                "succeeded_items": list(succeeded_items),
                "error": type(exc).__name__,
                "message": str(exc),
            },
        )


def crashing_partial_batch_worker(root, batch_key, items, succeeded_items):
    store = CrashingPartialBatchRecoveryStore(Path(root) / "attempts")
    harness.execute_partial_batch_fixture(
        harness.FakeConnector(),
        store,
        make_clock(),
        batch_key,
        items,
        succeeded_items,
    )
    Path(root, "crash-worker-unexpectedly-completed").write_text("completed", encoding="utf-8")


def restarted_partial_batch_worker(root, batch_key, items, succeeded_items):
    result_path = Path(root) / "partial-batch-restart-result.json"
    try:
        store = harness.JsonSaleAttemptStore(Path(root) / "attempts")
        result = harness.execute_partial_batch_fixture(
            harness.FakeConnector(),
            store,
            make_clock(),
            batch_key,
            items,
            succeeded_items,
        )
        write_process_result(
            result_path,
            {
                "status": "ok",
                "reconciled_items": result.reconciled_items,
                "unresolved_items": result.unresolved_items,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(result_path, {"error": type(exc).__name__, "message": str(exc)})


def process_context():
    try:
        return multiprocessing.get_context("fork")
    except ValueError:
        return multiprocessing.get_context("spawn")


def run_processes(test_case, processes):
    for process in processes:
        process.start()
    for process in processes:
        process.join(PROCESS_JOIN_TIMEOUT_SECONDS)
    for process in processes:
        if process.is_alive():
            process.terminate()
            process.join()
        test_case.assertFalse(process.is_alive(), "synthetic worker process did not finish")
    return processes


def read_process_result(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class ConnectorStateMachineMultiprocessTests(unittest.TestCase):
    def run_executor_pair(self, root, changed_flags, intents=None):
        ctx = process_context()
        fixture = load_fixture("connector_outcomes.json")
        intent = copy.deepcopy(fixture["create_intent"])
        if intents is None:
            intents = [intent, intent]
        processes = [
            ctx.Process(target=executor_worker, args=(str(root), index, intents[index], changed_flags[index]))
            for index in range(2)
        ]
        run_processes(self, processes)
        results = [read_process_result(Path(root) / f"executor-result-{index}.json") for index in range(2)]
        for result in results:
            self.assertNotIn("error", result, result)
        return results

    def run_partial_batch_pair(self, root, worker_specs):
        ctx = process_context()
        processes = [
            ctx.Process(
                target=partial_batch_worker,
                args=(str(root), index, spec["batch_key"], spec["items"], spec["succeeded_items"]),
            )
            for index, spec in enumerate(worker_specs)
        ]
        run_processes(self, processes)
        return [read_process_result(Path(root) / f"partial-batch-result-{index}.json") for index in range(2)]

    def test_multiprocess_exact_retry_dedupes_to_single_completed_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            results = self.run_executor_pair(root, [False, False])
            self.assertEqual(sorted(result["outcome"] for result in results), ["completed", "duplicate_exact"])
            self.assertEqual(sum(result["mutations"] for result in results), 1)

            intent_store = harness.IntentStore(root / "intents")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            key = load_fixture("connector_outcomes.json")["create_intent"]["key"]
            self.assertEqual(intent_store.get(key)["status"], "COMPLETED")
            self.assertEqual(len(state_store.load()), 1)

    def test_multiprocess_conflicting_retry_is_quarantined_without_second_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            results = self.run_executor_pair(root, [False, True])
            self.assertEqual(sorted(result["outcome"] for result in results), ["completed", "conflict"])
            self.assertEqual(sum(result["mutations"] for result in results), 1)

            intent_store = harness.IntentStore(root / "intents")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            key = load_fixture("connector_outcomes.json")["create_intent"]["key"]
            stored = intent_store.get(key)
            self.assertEqual(stored["status"], "COMPLETED")
            self.assertEqual(stored["conflict"], "payload_hash_mismatch")
            self.assertEqual(len(state_store.load()), 1)

    def test_multiprocess_distinct_intents_preserve_both_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            fixture = load_fixture("connector_outcomes.json")
            first = copy.deepcopy(fixture["create_intent"])
            second = copy.deepcopy(fixture["create_intent"])
            second["key"] = first["key"] + "-second"
            second["item_id"] = first["item_id"] + "-second"
            second["payload"]["item_id"] = second["item_id"]

            results = self.run_executor_pair(root, [False, False], [first, second])
            self.assertEqual(sorted(result["outcome"] for result in results), ["completed", "completed"])
            self.assertEqual(sum(result["mutations"] for result in results), 2)

            intent_store = harness.IntentStore(root / "intents")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            self.assertEqual(intent_store.get(first["key"])["status"], "COMPLETED")
            self.assertEqual(intent_store.get(second["key"])["status"], "COMPLETED")
            self.assertEqual(len(state_store.load()), 2)

    def test_multiprocess_transition_attempts_have_single_winner(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            row = make_row(state="LISTED")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            state_store.save({row.key: row})

            ctx = process_context()
            processes = [
                ctx.Process(target=transition_worker, args=(str(root), index))
                for index in range(2)
            ]
            run_processes(self, processes)
            results = [read_process_result(root / f"transition-result-{index}.json") for index in range(2)]
            for result in results:
                self.assertNotIn("error", result, result)

            self.assertEqual(sum(1 for result in results if result["accepted"]), 1)
            self.assertEqual(
                sorted(result["classification"] for result in results),
                ["Advanced", "Ignored"],
            )
            stored = state_store.load()[row.key]
            self.assertEqual(stored.state, "ITEM_SENT")
            self.assertEqual(len(stored.evidence), 1)

    def test_multiprocess_restart_waits_while_another_process_holds_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            row = make_row(state="LISTED")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            state_store.save({row.key: row})

            ctx = process_context()
            holder = ctx.Process(target=holding_write_worker, args=(str(root),))
            waiter = ctx.Process(target=waiting_write_worker, args=(str(root),))
            run_processes(self, [holder, waiter])
            self.assertEqual(holder.exitcode, 0)
            self.assertEqual(waiter.exitcode, 0)
            result = read_process_result(root / "waiting-write-result.json")
            self.assertNotIn("error", result, result)
            self.assertEqual(result["classification"], "Advanced")
            self.assertTrue(result["accepted"])
            self.assertGreaterEqual(result["elapsed_seconds"], 0.25)

            rows = state_store.load()
            self.assertEqual(rows[row.key].state, "ITEM_SENT")
            self.assertIn("synthetic-holder-row", rows)
            self.assertEqual(len(rows), 2)

    def test_multiprocess_abandoned_write_recovers_after_holder_crash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            row = make_row(state="LISTED")
            state_store = harness.JsonSaleAttemptStore(root / "attempts")
            state_store.save({row.key: row})

            ctx = process_context()
            process = ctx.Process(target=abandoning_write_worker, args=(str(root),))
            process.start()
            process.join(PROCESS_JOIN_TIMEOUT_SECONDS)
            self.assertFalse(process.is_alive(), "abandoning synthetic writer did not finish")
            self.assertEqual(process.exitcode, 0)

            restarted_store = harness.JsonSaleAttemptStore(root / "attempts")
            temporary = restarted_store.path.with_name(restarted_store.path.name + ".tmp")
            self.assertEqual(temporary.read_text(encoding="utf-8"), '{"synthetic-partial-write":')
            replacement = make_row(state="CANCELLED")
            restarted_store.save({replacement.key: replacement})
            loaded = restarted_store.load()[replacement.key]
            self.assertEqual(loaded.state, "CANCELLED")
            self.assertFalse(temporary.exists(), "abandoned partial temporary write was not recovered")

    def test_multiprocess_simultaneous_partial_batch_recovery_preserves_distinct_batch_rows(self):
        fixture = load_fixture("connector_outcomes.json")["batch"]
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            specs = [
                {
                    "batch_key": fixture["key"] + "-first",
                    "items": fixture["items"],
                    "succeeded_items": [fixture["items"][0]],
                },
                {
                    "batch_key": fixture["key"] + "-second",
                    "items": fixture["items"],
                    "succeeded_items": [fixture["items"][1]],
                },
            ]
            results = self.run_partial_batch_pair(root, specs)
            for result in results:
                self.assertEqual(result.get("status"), "ok", result)

            rows = harness.JsonSaleAttemptStore(root / "attempts").load()
            self.assertEqual(set(rows), {fixture["key"] + "-first-row-0", fixture["key"] + "-second-row-0"})
            self.assertEqual(rows[fixture["key"] + "-first-row-0"].item_id, fixture["items"][0])
            self.assertEqual(rows[fixture["key"] + "-second-row-0"].item_id, fixture["items"][1])
            for row in rows.values():
                self.assertEqual(len(row.evidence), 1)
                self.assertTrue(row.evidence[0]["partial_batch"])

    def test_multiprocess_identical_partial_batch_recovery_converges_without_duplicate_rows(self):
        fixture = load_fixture("connector_outcomes.json")["batch"]
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            spec = {
                "batch_key": fixture["key"],
                "items": fixture["items"],
                "succeeded_items": fixture["succeeded_before_transport_error"],
            }
            results = self.run_partial_batch_pair(root, [spec, copy.deepcopy(spec)])
            for result in results:
                self.assertEqual(result.get("status"), "ok", result)
                self.assertEqual(result["reconciled_items"], fixture["succeeded_before_transport_error"])

            rows = harness.JsonSaleAttemptStore(root / "attempts").load()
            row_key = fixture["key"] + "-row-0"
            self.assertEqual(set(rows), {row_key})
            self.assertEqual(rows[row_key].item_id, fixture["succeeded_before_transport_error"][0])
            self.assertEqual(len(rows[row_key].evidence), 1)

    def test_multiprocess_conflicting_batch_keys_fail_closed_without_overwrite(self):
        fixture = load_fixture("connector_outcomes.json")["batch"]
        first_item = fixture["items"][0]
        second_item = fixture["items"][1]
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "barrier").mkdir()
            specs = [
                {
                    "batch_key": fixture["key"],
                    "items": [first_item, second_item],
                    "succeeded_items": [first_item],
                },
                {
                    "batch_key": fixture["key"],
                    "items": [second_item, first_item],
                    "succeeded_items": [second_item],
                },
            ]
            results = self.run_partial_batch_pair(root, specs)
            successes = [result for result in results if result.get("status") == "ok"]
            conflicts = [result for result in results if result.get("error") == "ValidationError"]
            self.assertEqual(len(successes), 1, results)
            self.assertEqual(len(conflicts), 1, results)

            rows = harness.JsonSaleAttemptStore(root / "attempts").load()
            row_key = fixture["key"] + "-row-0"
            self.assertEqual(set(rows), {row_key})
            self.assertEqual(rows[row_key].item_id, successes[0]["succeeded_items"][0])
            self.assertEqual(len(rows[row_key].evidence), 1)

    def test_multiprocess_abandoned_partial_batch_recovery_write_recovers_after_crash(self):
        fixture = load_fixture("connector_outcomes.json")["batch"]
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ctx = process_context()
            process = ctx.Process(
                target=crashing_partial_batch_worker,
                args=(str(root), fixture["key"], fixture["items"], fixture["succeeded_before_transport_error"]),
            )
            process.start()
            process.join(PROCESS_JOIN_TIMEOUT_SECONDS)
            self.assertFalse(process.is_alive(), "crashing synthetic batch writer did not finish")
            self.assertEqual(process.exitcode, 1)
            self.assertFalse((root / "crash-worker-unexpectedly-completed").exists())

            restarted_store = harness.JsonSaleAttemptStore(root / "attempts")
            temporary = restarted_store.path.with_name(restarted_store.path.name + ".tmp")
            self.assertEqual(temporary.read_text(encoding="utf-8"), '{"synthetic-partial-batch-write":')
            restart = ctx.Process(
                target=restarted_partial_batch_worker,
                args=(str(root), fixture["key"], fixture["items"], fixture["succeeded_before_transport_error"]),
            )
            run_processes(self, [restart])
            self.assertEqual(restart.exitcode, 0)
            restart_result = read_process_result(root / "partial-batch-restart-result.json")
            self.assertEqual(restart_result.get("status"), "ok", restart_result)
            self.assertEqual(restart_result["reconciled_items"], fixture["succeeded_before_transport_error"])
            rows = restarted_store.load()
            row_key = fixture["key"] + "-row-0"
            self.assertEqual(set(rows), {row_key})
            self.assertEqual(rows[row_key].item_id, fixture["succeeded_before_transport_error"][0])
            self.assertFalse(temporary.exists(), "abandoned partial-batch temporary write was not recovered")


if __name__ == "__main__":
    unittest.main()
