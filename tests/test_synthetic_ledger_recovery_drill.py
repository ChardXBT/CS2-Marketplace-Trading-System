import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = REPO_ROOT / "tools" / "synthetic_ledger_recovery_drill.py"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "synthetic_ledger" / "operations.json"


def run_drill(fixture=FIXTURE):
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(RUNNER), str(fixture)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def object_keys(value):
    if isinstance(value, dict):
        return set(value) | {key for child in value.values() for key in object_keys(child)}
    if isinstance(value, list):
        return {key for child in value for key in object_keys(child)}
    return set()


class SyntheticLedgerRecoveryDrillTests(unittest.TestCase):
    def test_recovery_drill_entrypoint_reports_redacted_end_to_end_recovery(self):
        result = run_drill()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        summary = json.loads(result.stdout)

        self.assertEqual(summary["schema_version"], "synthetic-ledger-recovery-drill/1")
        self.assertEqual(summary["fixture"]["operation_rows_seen"], 6)
        self.assertEqual(summary["fixture"]["ledger_entry_count"], 4)
        self.assertEqual(summary["backup"]["ledger_entry_count"], 4)
        self.assertEqual(summary["projection"]["lost_rows"], 4)
        self.assertEqual(summary["projection"]["rebuilt_rows"], 4)
        self.assertEqual(summary["projection"]["rebuild_status"], "matches_pre_loss")
        self.assertEqual(
            [step["simulated_primary_state"] for step in summary["restore"]],
            ["corrupt", "missing"],
        )
        for step in summary["restore"]:
            self.assertEqual(step["status"], "restored_from_backup")
            self.assertEqual(step["automation_status"], "unblocked")
            self.assertEqual(step["recovery_hold_count"], 0)
            self.assertEqual(step["verification_status"], "matches_backup")
        self.assertEqual(summary["final"]["verification_status"], "matches_backup")
        self.assertEqual(summary["final"]["counts"]["ledger_entries"], 4)
        self.assertEqual(
            summary["final"]["state_digest"],
            summary["backup"]["state_digest"],
        )

        forbidden_keys = {
            "marketplace",
            "account_scope",
            "subject_id",
            "amount_cents",
            "external_transaction_id",
            "evidence_digest",
        }
        self.assertTrue(forbidden_keys.isdisjoint(object_keys(summary)))
        for fixture_text in ("synthetic-account", "synthetic-subject", "synthetic-external"):
            self.assertNotIn(fixture_text, result.stdout)

    def test_recovery_drill_repeat_runs_are_byte_stable(self):
        first = run_drill()
        second = run_drill()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.stderr, second.stderr)

    def test_recovery_drill_empty_fixture_is_stable_and_zero_count(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fixture_path = Path(temp_dir) / "empty.json"
            fixture_path.write_text(
                json.dumps(
                    {
                        "schema_version": "synthetic-ledger-fixture/1",
                        "description": "empty offline drill fixture",
                        "operations": [],
                    }
                ),
                encoding="utf-8",
            )
            first = run_drill(fixture_path)
            second = run_drill(fixture_path)

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        summary = json.loads(first.stdout)
        self.assertEqual(summary["fixture"]["operation_rows_seen"], 0)
        self.assertEqual(summary["final"]["counts"]["ledger_entries"], 0)
        self.assertEqual(summary["projection"]["lost_rows"], 0)
        self.assertEqual(summary["projection"]["rebuilt_rows"], 0)

    def test_recovery_drill_rejects_unsupported_fixture_schema(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fixture_path = Path(temp_dir) / "unsupported.json"
            fixture_path.write_text(
                json.dumps(
                    {
                        "schema_version": "synthetic-ledger-fixture/999",
                        "description": "unsupported offline drill fixture",
                        "operations": [],
                    }
                ),
                encoding="utf-8",
            )
            result = run_drill(fixture_path)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("unsupported_schema_version", result.stderr)
        self.assertNotIn("synthetic-account", result.stderr)

    def test_recovery_drill_rejects_malformed_json_without_fixture_details(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fixture_path = Path(temp_dir) / "malformed.json"
            fixture_path.write_text('{"schema_version": "synthetic-ledger-fixture/1",', encoding="utf-8")
            result = run_drill(fixture_path)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "error:recovery_drill_failed\n")
        self.assertNotIn("synthetic-ledger-fixture", result.stderr)


if __name__ == "__main__":
    unittest.main()
