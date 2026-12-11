"""Multi-process crash-recovery drills for the offline connector harness.

These drills use separate Python processes, temporary directories, fake durable
connector state, fake UTC clocks, and synthetic fixture identifiers only. They
never use threads as a substitute for process contention, runtime state,
credentials, network access, or a marketplace.
"""

import copy
import os
import tempfile
import time
import unittest
from pathlib import Path

import connector_state_machine_harness as harness
from test_connector_state_machine_multiprocess import (
    file_barrier,
    process_context,
    load_fixture,
    make_clock,
    read_process_result,
    run_processes,
    write_process_result,
)


def build_executor(root):
    root = Path(root)
    intent_store = harness.IntentStore(root / "intents")
    state_store = harness.JsonSaleAttemptStore(root / "attempts")
    connector = harness.DurableFakeConnector(root / "connector")
    executor = harness.WriteAheadExecutor(intent_store, state_store, connector, make_clock())
    return executor, connector, intent_store, state_store


class SlowRecoveryExecutor(harness.WriteAheadExecutor):
    """Executor that holds the recovery key lock long enough for overlap to be observable."""

    def recover_write_ahead_intent(self, key, complete_snapshot):
        with self.intent_store.key_lock(key):
            time.sleep(0.1)
            return self._recover_write_ahead_intent_with_key_lock(key, complete_snapshot)


def crash_executor_worker(root, crash_at, outcome):
    root = Path(root)
    try:
        intent = copy.deepcopy(load_fixture("connector_outcomes.json")["create_intent"])
        intent["outcome"] = outcome
        executor, _, _, _ = build_executor(root)
        executor.execute(intent, crash_at=crash_at)
        write_process_result(root / "crash-worker-unexpected-success.json", {"crash_at": crash_at})
    except harness.SimulatedCrash:
        os._exit(1)
    except BaseException as exc:  # noqa: BLE001 - crash-drill process failures must be observable
        write_process_result(
            root / "crash-worker-error.json",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        os._exit(2)


def recovery_worker(root, worker_index, key, complete_snapshot, use_barrier):
    root = Path(root)
    result_path = root / f"recovery-result-{worker_index}.json"
    try:
        if use_barrier:
            file_barrier(root / "recovery-barrier", 2)
        base_executor, connector, _, _ = build_executor(root)
        executor = SlowRecoveryExecutor(
            base_executor.intent_store,
            base_executor.state_store,
            connector,
            make_clock(),
        )
        outcome = executor.recover_write_ahead_intent(key, complete_snapshot=complete_snapshot)
        write_process_result(
            result_path,
            {
                "worker_index": worker_index,
                "status": outcome.status,
                "winner": outcome.winner,
                "reason": outcome.reason,
                "row_key": outcome.row.key if outcome.row is not None else None,
                "mutation_count": connector.total_mutation_count(),
            },
        )
    except BaseException as exc:  # noqa: BLE001 - process results must capture every synthetic failure
        write_process_result(
            result_path,
            {"worker_index": worker_index, "error": type(exc).__name__, "message": str(exc)},
        )


class ConnectorStateMachineCrashRecoveryTests(unittest.TestCase):
    def assert_crashed_at_write_ahead_point(self, root, crash_at, outcome, expected_status, mutations_before):
        ctx = process_context()
        process = ctx.Process(target=crash_executor_worker, args=(str(root), crash_at, outcome))
        run_processes(self, [process])
        self.assertEqual(process.exitcode, 1)
        self.assertFalse((root / "crash-worker-error.json").exists())
        self.assertFalse((root / "crash-worker-unexpected-success.json").exists())

        key = load_fixture("connector_outcomes.json")["create_intent"]["key"]
        _, connector, intent_store, _ = build_executor(root)
        self.assertEqual(intent_store.get(key)["status"], expected_status)
        self.assertEqual(connector.total_mutation_count(), mutations_before)
        return key

    def run_recovery_processes(self, root, key, count=1, complete_snapshot=True, use_barrier=False):
        ctx = process_context()
        if use_barrier:
            (root / "recovery-barrier").mkdir()
        processes = [
            ctx.Process(
                target=recovery_worker,
                args=(str(root), index, key, complete_snapshot, use_barrier),
            )
            for index in range(count)
        ]
        run_processes(self, processes)
        for process in processes:
            self.assertEqual(process.exitcode, 0)
        results = []
        for index in range(count):
            result_path = root / f"recovery-result-{index}.json"
            self.assertTrue(result_path.exists(), f"missing {result_path.name}")
            results.append(read_process_result(result_path))
        for result in results:
            self.assertNotIn("error", result, result)
        return results

    def assert_completed_exactly_once(self, root, key, mutation_count):
        _, connector, intent_store, state_store = build_executor(root)
        stored = intent_store.get(key)
        self.assertEqual(stored["status"], "COMPLETED")
        rows = state_store.load()
        self.assertEqual(len(rows), 1)
        row = rows["synthetic-attempt-for-" + key]
        self.assertEqual(row.state, "LISTED")
        self.assertEqual(row.item_id, load_fixture("connector_outcomes.json")["create_intent"]["item_id"])
        self.assertTrue(row.external_listing_id.startswith("synthetic-external-write-"))
        self.assertEqual(connector.total_mutation_count(), mutation_count)
        return row

    def test_multiprocess_crash_before_dispatch_after_intent_record_recovers_in_new_process(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="before_dispatch",
                outcome="success",
                expected_status="RECORDED",
                mutations_before=0,
            )

            results = self.run_recovery_processes(root, key)
            self.assertEqual(results[0]["status"], "recovered")
            self.assertTrue(results[0]["winner"])
            self.assertEqual(results[0]["reason"], "proved_absent_and_dispatched")
            self.assertEqual(results[0]["mutation_count"], 1)
            self.assert_completed_exactly_once(root, key, mutation_count=1)

    def test_multiprocess_crash_after_dispatch_before_response_recovers_in_new_process(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="after_dispatch_before_response",
                outcome="drop_response_after_accept",
                expected_status="DISPATCHED",
                mutations_before=1,
            )

            results = self.run_recovery_processes(root, key)
            self.assertEqual(results[0]["status"], "recovered")
            self.assertTrue(results[0]["winner"])
            self.assertEqual(results[0]["reason"], "authoritative_observation")
            self.assertEqual(results[0]["mutation_count"], 1)
            self.assert_completed_exactly_once(root, key, mutation_count=1)

    def test_multiprocess_crash_after_response_before_state_commit_recovers_in_new_process(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="after_response_before_state_commit",
                outcome="success",
                expected_status="RESPONSE_RECEIVED",
                mutations_before=1,
            )

            results = self.run_recovery_processes(root, key)
            self.assertEqual(results[0]["status"], "recovered")
            self.assertTrue(results[0]["winner"])
            self.assertEqual(results[0]["reason"], "durable_response_replayed")
            self.assertEqual(results[0]["mutation_count"], 1)
            self.assert_completed_exactly_once(root, key, mutation_count=1)

    def test_multiprocess_competing_recovery_attempts_have_single_winner(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="after_response_before_state_commit",
                outcome="success",
                expected_status="RESPONSE_RECEIVED",
                mutations_before=1,
            )

            results = self.run_recovery_processes(root, key, count=2, use_barrier=True)
            self.assertEqual(sorted(result["status"] for result in results), ["already_completed", "recovered"])
            self.assertEqual(sum(1 for result in results if result["winner"]), 1)
            self.assertEqual(len({result["row_key"] for result in results}), 1)
            self.assertTrue(all(result["mutation_count"] == 1 for result in results))
            self.assert_completed_exactly_once(root, key, mutation_count=1)

    def test_multiprocess_recorded_recovery_without_complete_snapshot_does_not_dispatch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="before_dispatch",
                outcome="success",
                expected_status="RECORDED",
                mutations_before=0,
            )

            results = self.run_recovery_processes(root, key, complete_snapshot=False)
            self.assertEqual(results[0]["status"], "not_proven")
            self.assertFalse(results[0]["winner"])
            self.assertEqual(results[0]["reason"], "complete_snapshot_required")
            self.assertEqual(results[0]["mutation_count"], 0)

            _, connector, intent_store, state_store = build_executor(root)
            self.assertEqual(intent_store.get(key)["status"], "RECORDED")
            self.assertEqual(state_store.load(), {})
            self.assertEqual(connector.total_mutation_count(), 0)

    def test_multiprocess_timeout_no_accept_crash_restarts_fail_closed_without_blind_retry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            key = self.assert_crashed_at_write_ahead_point(
                root,
                crash_at="after_dispatch_before_response",
                outcome="timeout_no_accept",
                expected_status="DISPATCHED",
                mutations_before=1,
            )

            results = self.run_recovery_processes(root, key, complete_snapshot=True)
            self.assertEqual(results[0]["status"], "not_proven")
            self.assertFalse(results[0]["winner"])
            self.assertEqual(results[0]["reason"], "authoritative_observation_absent")
            self.assertEqual(results[0]["mutation_count"], 1)

            _, connector, intent_store, state_store = build_executor(root)
            self.assertEqual(intent_store.get(key)["status"], "DISPATCHED")
            self.assertEqual(state_store.load(), {})
            self.assertEqual(connector.total_mutation_count(), 1)

    def test_multiprocess_malformed_response_crash_recovers_from_authoritative_observation(self):
        for outcome in ("malformed_after_accept", "non_json_after_accept"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                key = self.assert_crashed_at_write_ahead_point(
                    root,
                    crash_at="after_response_before_outcome_commit",
                    outcome=outcome,
                    expected_status="DISPATCHED",
                    mutations_before=1,
                )

                results = self.run_recovery_processes(root, key, complete_snapshot=True)
                self.assertEqual(results[0]["status"], "recovered")
                self.assertTrue(results[0]["winner"])
                self.assertEqual(results[0]["reason"], "authoritative_observation")
                self.assertEqual(results[0]["mutation_count"], 1)
                self.assert_completed_exactly_once(root, key, mutation_count=1)

    def test_multiprocess_malformed_no_accept_crash_writes_no_success_row_without_authoritative_evidence(self):
        for outcome in ("malformed_no_accept", "non_json_no_accept"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                key = self.assert_crashed_at_write_ahead_point(
                    root,
                    crash_at="after_response_before_outcome_commit",
                    outcome=outcome,
                    expected_status="DISPATCHED",
                    mutations_before=1,
                )

                results = self.run_recovery_processes(root, key, complete_snapshot=True)
                self.assertEqual(results[0]["status"], "not_proven")
                self.assertFalse(results[0]["winner"])
                self.assertEqual(results[0]["reason"], "authoritative_observation_absent")
                self.assertEqual(results[0]["mutation_count"], 1)

                _, connector, intent_store, state_store = build_executor(root)
                self.assertEqual(intent_store.get(key)["status"], "DISPATCHED")
                self.assertEqual(state_store.load(), {})
                self.assertEqual(connector.total_mutation_count(), 1)


if __name__ == "__main__":
    unittest.main()
