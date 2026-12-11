"""Cross-process contention drills for the durable offline fake connector.

The simulated marketplace is only the connector's temporary JSON file. Workers are
separate Python processes using synthetic identifiers; no network, credentials,
runtime state, or marketplace account is involved.
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import connector_state_machine_harness as harness
from test_connector_state_machine_multiprocess import (
    file_barrier,
    process_context,
    read_process_result,
    run_processes,
    write_process_result,
)
from test_durable_fake_connector_hardening import make_intent


WORKER_COUNT = 4
WRITES_PER_WORKER = 5
EXPECTED_WRITE_COUNT = WORKER_COUNT * WRITES_PER_WORKER


def contention_intent(worker_index, write_index):
    item_id = f"synthetic-contention-item-{worker_index}-{write_index}-é"
    price_cents = 1000 + worker_index * WRITES_PER_WORKER + write_index
    intent = make_intent(
        key=f"synthetic-contention-intent-{worker_index}-{write_index}",
        item_id=item_id,
        price_cents=price_cents,
    )
    intent["payload"]["item_id"] = item_id
    intent["payload"]["price_cents"] = price_cents
    intent["payload"]["synthetic_worker_index"] = worker_index
    return intent


def concurrent_valid_write_worker(root, worker_index):
    result_path = Path(root) / f"concurrent-write-result-{worker_index}.json"
    try:
        Path(root, "barrier").mkdir(parents=True, exist_ok=True)
        file_barrier(Path(root) / "barrier", WORKER_COUNT)
        connector = harness.DurableFakeConnector(Path(root) / "connector")
        external_ids = []
        for write_index in range(WRITES_PER_WORKER):
            response = connector.create_listing(contention_intent(worker_index, write_index), "success")
            external_ids.append(response["external_listing_id"])
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "external_ids": external_ids,
                "process_mutation_count": connector.mutation_count,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(
            result_path,
            {"worker_index": worker_index, "error": type(exc).__name__, "message": str(exc)},
        )


def restart_validation_worker(root, expected_count):
    result_path = Path(root) / "restart-validation-result.json"
    try:
        connector = harness.DurableFakeConnector(Path(root) / "connector")
        state = harness.load_validated_durable_connector_state(connector)
        write_process_result(
            result_path,
            {
                "mutation_count": state["mutation_count"],
                "next_listing": state["next_listing"],
                "listing_count": len(state["remote_listings"]),
                "unique_external_id_count": len(set(state["remote_listings"])),
                "expected_count": expected_count,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(result_path, {"error": type(exc).__name__, "message": str(exc)})


def abandoning_lock_and_temp_write_worker(root):
    connector = harness.DurableFakeConnector(Path(root) / "connector")
    connector.process_lock.acquire()
    temporary = connector.path.with_name(connector.path.name + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text('{"mutation_count":', encoding="utf-8")
    Path(root, "abandoning-holder-ready").write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 7
    while not Path(root, "retry-observed-timeout").exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("second worker never observed the held lock")
        time.sleep(0.005)
    os._exit(0)


def retrying_write_worker(root):
    result_path = Path(root) / "retrying-write-result.json"
    try:
        deadline = time.monotonic() + 5
        while not Path(root, "abandoning-holder-ready").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for synthetic lock holder")
            time.sleep(0.005)

        connector = harness.DurableFakeConnector(Path(root) / "connector")
        connector.process_lock.timeout_seconds = 0.05
        attempts = []
        response = None
        for attempt in range(1, 6):
            started = time.monotonic()
            try:
                response = connector.create_listing(contention_intent(90, 0), "success")
                attempts.append({"attempt": attempt, "status": "success"})
                break
            except harness.CrossProcessLockTimeout as exc:
                Path(root, "retry-observed-timeout").touch()
                attempts.append(
                    {
                        "attempt": attempt,
                        "status": "lock-timeout",
                        "error": type(exc).__name__,
                        "elapsed_seconds": time.monotonic() - started,
                    }
                )
                time.sleep(0.05)
        if response is None:
            raise AssertionError("synthetic create_listing retry never succeeded")
        write_process_result(
            result_path,
            {
                "attempts": attempts,
                "external_listing_id": response["external_listing_id"],
                "process_mutation_count": connector.mutation_count,
            },
        )
    except Exception as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(result_path, {"error": type(exc).__name__, "message": str(exc)})


class DurableFakeConnectorCrossProcessTests(unittest.TestCase):
    def test_multiprocess_concurrent_valid_create_listings_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ctx = process_context()
            processes = [
                ctx.Process(target=concurrent_valid_write_worker, args=(str(root), worker_index))
                for worker_index in range(WORKER_COUNT)
            ]
            run_processes(self, processes)
            for process in processes:
                self.assertEqual(process.exitcode, 0)

            results = [
                read_process_result(root / f"concurrent-write-result-{worker_index}.json")
                for worker_index in range(WORKER_COUNT)
            ]
            for result in results:
                self.assertNotIn("error", result, result)
                self.assertEqual(result["process_mutation_count"], WRITES_PER_WORKER)
                self.assertEqual(len(result["external_ids"]), WRITES_PER_WORKER)
            all_external_ids = [external_id for result in results for external_id in result["external_ids"]]
            self.assertEqual(len(all_external_ids), EXPECTED_WRITE_COUNT)
            self.assertEqual(len(set(all_external_ids)), EXPECTED_WRITE_COUNT)

            connector = harness.DurableFakeConnector(root / "connector")
            state = harness.load_validated_durable_connector_state(connector)
            self.assertEqual(state["mutation_count"], EXPECTED_WRITE_COUNT)
            self.assertEqual(state["next_listing"], EXPECTED_WRITE_COUNT + 1)
            self.assertEqual(len(state["remote_listings"]), EXPECTED_WRITE_COUNT)
            self.assertEqual(set(state["remote_listings"]), set(all_external_ids))
            self.assertEqual(
                {row["item_id"] for row in state["remote_listings"].values()},
                {
                    contention_intent(worker_index, write_index)["item_id"]
                    for worker_index in range(WORKER_COUNT)
                    for write_index in range(WRITES_PER_WORKER)
                },
            )

            probe = ctx.Process(
                target=restart_validation_worker,
                args=(str(root), EXPECTED_WRITE_COUNT),
            )
            run_processes(self, [probe])
            self.assertEqual(probe.exitcode, 0)
            restart_result = read_process_result(root / "restart-validation-result.json")
            self.assertNotIn("error", restart_result, restart_result)
            self.assertEqual(restart_result["mutation_count"], EXPECTED_WRITE_COUNT)
            self.assertEqual(restart_result["next_listing"], EXPECTED_WRITE_COUNT + 1)
            self.assertEqual(restart_result["listing_count"], EXPECTED_WRITE_COUNT)
            self.assertEqual(restart_result["unique_external_id_count"], EXPECTED_WRITE_COUNT)

    def test_multiprocess_abandoned_lock_and_temp_write_retry_stays_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ctx = process_context()
            holder = ctx.Process(target=abandoning_lock_and_temp_write_worker, args=(str(root),))
            retryer = ctx.Process(target=retrying_write_worker, args=(str(root),))
            run_processes(self, [holder, retryer])
            self.assertEqual(holder.exitcode, 0)
            self.assertEqual(retryer.exitcode, 0)

            result = read_process_result(root / "retrying-write-result.json")
            self.assertNotIn("error", result, result)
            self.assertGreaterEqual(len(result["attempts"]), 1)
            self.assertEqual(result["attempts"][-1]["status"], "success")
            self.assertIn(
                "lock-timeout",
                {attempt["status"] for attempt in result["attempts"]},
                result,
            )
            self.assertEqual(result["process_mutation_count"], 1)

            connector = harness.DurableFakeConnector(root / "connector")
            state = harness.load_validated_durable_connector_state(connector)
            self.assertEqual(state["mutation_count"], 1)
            self.assertEqual(state["next_listing"], 2)
            self.assertEqual(list(state["remote_listings"]), [result["external_listing_id"]])
            row = state["remote_listings"][result["external_listing_id"]]
            self.assertEqual(row["external_listing_id"], result["external_listing_id"])
            self.assertEqual(row["item_id"], contention_intent(90, 0)["item_id"])
            self.assertFalse(
                connector.path.with_name(connector.path.name + ".tmp").exists(),
                "abandoned temporary write survived the successful atomic retry",
            )

            corrupted = connector.path.read_bytes()
            connector.path.write_text('{"mutation_count":', encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                harness.load_validated_durable_connector_state(connector)
            connector.path.write_bytes(corrupted)
            restored = harness.load_validated_durable_connector_state(connector)
            self.assertEqual(restored["mutation_count"], 1)


if __name__ == "__main__":
    unittest.main()
