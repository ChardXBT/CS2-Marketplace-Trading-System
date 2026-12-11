import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from src.synthetic_ledger.ledger import (
    MAX_AMOUNT_CENTS,
    LedgerValidationError,
    SimulatedCrash,
    apply_migrations,
    calculate_fee_cents,
    connect,
    dollars_to_cents,
    execute_operation,
    import_fixture,
    ledger_state_digest,
    persist_intent,
    public_snapshot,
    recover_operation,
    validate_operation_payload,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = Path(__file__).parent / "fixtures" / "synthetic_ledger" / "operations.json"
NOW = "2026-01-02T03:04:05Z"


def fixture_document():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class SyntheticLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "ledger.sqlite3"
        self.conn = connect(self.db_path)
        apply_migrations(self.conn, NOW)

    def tearDown(self):
        self.conn.close()

    def payload(self, **overrides):
        payload = {
            "marketplace": "synthetic-market",
            "account_scope": "synthetic-account",
            "operation_type": "purchase_cost",
            "subject_id": "synthetic-subject-0001",
            "amount_cents": -1250,
            "currency": "USD",
            "evidence_digest": "a" * 64,
        }
        payload.update(overrides)
        return payload

    def response(self, payload, transaction_suffix=None):
        if transaction_suffix is None:
            transaction_suffix = payload["evidence_digest"][:8]
        return {
            "external_transaction_id": f"synthetic-external-{transaction_suffix}",
            "evidence_digest": payload["evidence_digest"],
            "occurred_at": NOW,
        }

    def dispatcher(self, payload, calls=None):
        def dispatch(key, dispatched_payload):
            self.assertEqual(dispatched_payload, payload)
            if calls is not None:
                calls.append(dispatched_payload)
            result = self.response(payload)
            result["idempotency_key"] = key
            return result

        return dispatch

    def scalar(self, sql, parameters=()):
        return self.conn.execute(sql, parameters).fetchone()[0]

    def test_migration_and_fixture_reruns_are_idempotent_and_append_only(self):
        first_import = import_fixture(self.conn, fixture_document(), NOW)
        self.assertEqual(first_import["ledger_entry_count"], 4)
        self.assertEqual(first_import["conflict_count"], 1)
        before_counts = (
            self.scalar("SELECT COUNT(*) FROM schema_migrations"),
            self.scalar("SELECT COUNT(*) FROM operation_intent"),
            self.scalar("SELECT COUNT(*) FROM ledger_entry"),
            self.scalar("SELECT COUNT(*) FROM idempotency_conflict"),
            self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"),
            ledger_state_digest(self.conn),
        )

        self.assertEqual(apply_migrations(self.conn, NOW), [])
        second_import = import_fixture(self.conn, fixture_document(), NOW)
        after_counts = (
            self.scalar("SELECT COUNT(*) FROM schema_migrations"),
            self.scalar("SELECT COUNT(*) FROM operation_intent"),
            self.scalar("SELECT COUNT(*) FROM ledger_entry"),
            self.scalar("SELECT COUNT(*) FROM idempotency_conflict"),
            self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"),
            ledger_state_digest(self.conn),
        )
        self.assertEqual(first_import["schema_version"], "synthetic-ledger-fixture/1")
        self.assertEqual(second_import["exact_duplicate_count"], 5)
        self.assertEqual(before_counts, after_counts)

        row_id = self.scalar("SELECT ledger_entry_id FROM ledger_entry LIMIT 1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE ledger_entry SET amount_cents = amount_cents + 1 WHERE ledger_entry_id = ?", (row_id,))
        self.conn.rollback()
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM ledger_entry WHERE ledger_entry_id = ?", (row_id,))
        self.conn.rollback()

    def test_fixture_rerun_with_changed_occurred_at_is_conflict_not_exact_duplicate(self):
        fixture = fixture_document()
        import_fixture(self.conn, fixture, NOW)
        before = (
            self.scalar("SELECT COUNT(*) FROM ledger_entry"),
            self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"),
            self.scalar("SELECT COUNT(*) FROM idempotency_conflict"),
        )
        sale_key = self.scalar("SELECT idempotency_key FROM ledger_entry WHERE entry_type = 'sale_proceeds'")

        changed = fixture_document()
        sale_operation = next(row for row in changed["operations"] if row["operation_type"] == "sale_proceeds")
        sale_operation["occurred_at"] = "2026-01-06T03:04:05Z"
        second = import_fixture(self.conn, changed, NOW)
        third = import_fixture(self.conn, changed, NOW)

        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), before[0])
        self.assertEqual(self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"), before[1])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM idempotency_conflict"), before[2] + 1)
        self.assertEqual(second["conflict_count"], before[2] + 1)
        self.assertEqual(third["conflict_count"], before[2] + 1)
        self.assertEqual(
            self.scalar("SELECT occurred_at FROM ledger_entry WHERE idempotency_key = ?", (sale_key,)),
            "2026-01-03T03:04:05Z",
        )
        self.assertEqual(
            self.scalar("SELECT detail FROM idempotency_conflict WHERE idempotency_key = ?", (sale_key,)),
            "ledger key conflict",
        )

    def test_exact_duplicate_returns_original_result_without_second_dispatch_or_ledger_row(self):
        payload = self.payload()
        calls = []
        first = execute_operation(self.conn, payload, self.dispatcher(payload, calls), NOW)
        self.assertEqual(first["status"], "confirmed")

        def forbidden_dispatch(_key, _payload):
            raise AssertionError("exact duplicate must not be dispatched again")

        second = execute_operation(self.conn, payload, forbidden_dispatch, NOW)
        self.assertEqual(second["status"], "exact_duplicate")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM operation_intent"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)
        self.assertEqual(self.scalar("SELECT dispatch_attempts FROM operation_intent"), 1)

    def test_conflicting_duplicate_is_recorded_and_blocks_automation(self):
        payload = self.payload()
        execute_operation(self.conn, payload, self.dispatcher(payload), NOW)
        conflict_payload = self.payload(amount_cents=-1251, evidence_digest="e" * 64)
        result = persist_intent(self.conn, conflict_payload, NOW)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["automation_blocked"])

        def forbidden_dispatch(_key, _payload):
            raise AssertionError("conflicting duplicate must not be dispatched")

        repeated = execute_operation(self.conn, conflict_payload, forbidden_dispatch, NOW)
        self.assertEqual(repeated["status"], "conflict")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM idempotency_conflict"), 1)

    def test_crash_before_dispatch_recovers_as_not_sent_and_can_dispatch_once(self):
        payload = self.payload()
        created = persist_intent(self.conn, payload, NOW)
        self.assertEqual(created["status"], "created")
        self.conn.close()
        self.conn = connect(self.db_path)
        apply_migrations(self.conn, NOW)

        recovery = recover_operation(self.conn, created["idempotency_key"], None, NOW)
        self.assertEqual(recovery["status"], "not_sent")
        self.assertTrue(recovery["safe_to_dispatch"])
        calls = []
        completed = execute_operation(self.conn, payload, self.dispatcher(payload, calls), NOW)
        self.assertEqual(completed["status"], "confirmed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)

    def test_crash_after_dispatch_before_commit_blocks_retry_then_reconciles_once(self):
        payload = self.payload()
        calls = []
        with self.assertRaises(SimulatedCrash):
            execute_operation(
                self.conn,
                payload,
                self.dispatcher(payload, calls),
                NOW,
                crash_after_dispatch=True,
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 0)
        key = self.scalar("SELECT idempotency_key FROM operation_intent")
        self.conn.close()
        self.conn = connect(self.db_path)
        apply_migrations(self.conn, NOW)

        def forbidden_dispatch(_key, _payload):
            raise AssertionError("ambiguous in-flight operation must not retry automatically")

        retried = execute_operation(self.conn, payload, forbidden_dispatch, NOW)
        self.assertEqual(retried["status"], "blocked_ambiguous")
        self.assertEqual(recover_operation(self.conn, key, None, NOW)["status"], "blocked_ambiguous")

        evidence = self.response(payload)
        evidence["idempotency_key"] = key
        recovered = recover_operation(self.conn, key, evidence, NOW)
        self.assertEqual(recovered["status"], "confirmed_from_external_evidence")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)
        repeated = recover_operation(self.conn, key, evidence, NOW)
        self.assertEqual(repeated["status"], "already_confirmed")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)

    def test_reversal_and_adjustment_are_compensating_entries_and_original_is_unchanged(self):
        sale = self.payload(operation_type="sale_proceeds", amount_cents=2500, evidence_digest="b" * 64)
        execute_operation(self.conn, sale, self.dispatcher(sale), NOW)
        original = dict(self.conn.execute("SELECT * FROM ledger_entry").fetchone())

        reversal = self.payload(operation_type="reversal", amount_cents=-2500, evidence_digest="c" * 64)
        execute_operation(self.conn, reversal, self.dispatcher(reversal), NOW)
        adjustment = self.payload(operation_type="adjustment", amount_cents=-25, evidence_digest="d" * 64)
        execute_operation(self.conn, adjustment, self.dispatcher(adjustment), NOW)

        rows = self.conn.execute(
            "SELECT entry_type, amount_cents FROM ledger_entry ORDER BY ledger_entry_id"
        ).fetchall()
        self.assertEqual(
            [(row["entry_type"], row["amount_cents"]) for row in rows],
            [("sale_proceeds", 2500), ("reversal", -2500), ("adjustment", -25)],
        )
        after_original = dict(self.conn.execute("SELECT * FROM ledger_entry WHERE ledger_entry_id = ?", (original["ledger_entry_id"],)).fetchone())
        self.assertEqual(original, after_original)
        self.assertEqual(self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"), -25)

    def test_zero_float_negative_boolean_and_huge_amounts_are_classified(self):
        cases = [
            ({"amount_cents": 0}, "amount_must_be_nonzero"),
            ({"amount_cents": 1.5}, "invalid_type"),
            ({"amount_cents": True}, "invalid_type"),
            ({"operation_type": "sale_proceeds", "amount_cents": -1}, "invalid_amount_sign"),
            ({"operation_type": "purchase_cost", "amount_cents": 1}, "invalid_amount_sign"),
            ({"operation_type": "sale_proceeds", "amount_cents": MAX_AMOUNT_CENTS + 1}, "out_of_range"),
            ({"operation_type": "purchase_cost", "amount_cents": -MAX_AMOUNT_CENTS - 1}, "out_of_range"),
        ]
        for overrides, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(LedgerValidationError) as caught:
                    validate_operation_payload(self.payload(**overrides))
                self.assertEqual(caught.exception.code, code)

        validate_operation_payload(self.payload(operation_type="sale_proceeds", amount_cents=MAX_AMOUNT_CENTS))
        validate_operation_payload(self.payload(operation_type="purchase_cost", amount_cents=-MAX_AMOUNT_CENTS))

    def test_rounding_boundaries_are_decimal_half_up_and_float_inputs_are_rejected(self):
        self.assertEqual(dollars_to_cents("0.005"), 1)
        self.assertEqual(dollars_to_cents("1.005"), 101)
        self.assertEqual(dollars_to_cents("-0.005"), -1)
        self.assertEqual(dollars_to_cents("92233720368547758.07"), MAX_AMOUNT_CENTS)
        with self.assertRaises(LedgerValidationError):
            dollars_to_cents("92233720368547758.08")
        with self.assertRaises(LedgerValidationError) as caught:
            dollars_to_cents(1.01)
        self.assertEqual(caught.exception.code, "invalid_type")

        self.assertEqual(calculate_fee_cents(1, 5000), 1)
        self.assertEqual(calculate_fee_cents(1, 4999), 0)
        self.assertEqual(calculate_fee_cents(MAX_AMOUNT_CENTS, 0), 0)
        with self.assertRaises(LedgerValidationError):
            calculate_fee_cents(100, -1)

    def test_concurrent_duplicate_inserts_resolve_exactly_one_intent(self):
        payload = self.payload()
        worker_count = 8
        barrier = threading.Barrier(worker_count)
        results = []
        errors = []

        def worker():
            conn = connect(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(persist_intent(conn, payload, NOW))
            except Exception as exc:  # noqa: BLE001 - test records any unclassified race failure.
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(worker_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), worker_count)
        self.assertEqual([result["status"] for result in results].count("created"), 1)
        self.assertEqual([result["status"] for result in results].count("exact_duplicate"), worker_count - 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM operation_intent"), 1)

    def test_timeout_after_dispatch_is_ambiguous_and_never_automatically_retried(self):
        payload = self.payload()
        calls = []

        def timeout_dispatch(_key, _payload):
            calls.append(1)
            raise TimeoutError("synthetic timeout")

        first = execute_operation(self.conn, payload, timeout_dispatch, NOW)
        self.assertEqual(first["status"], "ambiguous")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 0)

        retried = execute_operation(self.conn, payload, timeout_dispatch, NOW)
        self.assertEqual(retried["status"], "blocked_ambiguous")
        self.assertEqual(len(calls), 1)

        evidence = self.response(payload)
        evidence["idempotency_key"] = first["idempotency_key"]
        recovered = recover_operation(self.conn, first["idempotency_key"], evidence, NOW)
        self.assertEqual(recovered["status"], "confirmed_from_external_evidence")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)

    def test_empty_none_control_unicode_and_currency_identity_edges(self):
        with self.assertRaises(LedgerValidationError) as caught:
            validate_operation_payload(self.payload(subject_id=""))
        self.assertEqual(caught.exception.code, "empty_value")
        with self.assertRaises(LedgerValidationError) as caught:
            validate_operation_payload(self.payload(subject_id=None))
        self.assertEqual(caught.exception.code, "invalid_type")
        with self.assertRaises(LedgerValidationError) as caught:
            validate_operation_payload(self.payload(subject_id="bad\x00subject"))
        self.assertEqual(caught.exception.code, "invalid_text")
        with self.assertRaises(LedgerValidationError) as caught:
            validate_operation_payload(self.payload(currency="EUR"))
        self.assertEqual(caught.exception.code, "invalid_currency")

        unicode_payload = self.payload(subject_id="synthetic-subject-é-☃")
        normalized = validate_operation_payload(unicode_payload)
        self.assertEqual(normalized["subject_id"], "synthetic-subject-é-☃")

    def test_external_evidence_must_be_bound_to_the_same_key_before_recovery(self):
        payload = self.payload()
        with self.assertRaises(SimulatedCrash):
            execute_operation(
                self.conn,
                payload,
                self.dispatcher(payload),
                NOW,
                crash_after_dispatch=True,
            )
        key = self.scalar("SELECT idempotency_key FROM operation_intent")
        wrong_evidence = self.response(payload)
        wrong_evidence["idempotency_key"] = "sl1:wrong-scope"
        self.assertEqual(recover_operation(self.conn, key, wrong_evidence, NOW)["status"], "blocked_ambiguous")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 0)

    def test_signed_63bit_boundary_amounts_can_be_inserted_without_float_math(self):
        sale = self.payload(operation_type="sale_proceeds", amount_cents=MAX_AMOUNT_CENTS, evidence_digest="f" * 64)
        purchase = self.payload(operation_type="purchase_cost", amount_cents=-MAX_AMOUNT_CENTS, evidence_digest="1" * 64)
        sale_result = execute_operation(self.conn, sale, self.dispatcher(sale), NOW)
        purchase_result = execute_operation(self.conn, purchase, self.dispatcher(purchase), NOW)
        self.assertEqual(sale_result["status"], "confirmed")
        self.assertEqual(purchase_result["status"], "confirmed")
        self.assertEqual(self.scalar("SELECT SUM(amount_cents) FROM ledger_entry"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 2)

    def test_redacted_public_snapshot_omits_fixture_identities_amounts_and_evidence(self):
        import_fixture(self.conn, fixture_document(), NOW)
        snapshot = public_snapshot(self.conn)
        encoded = json.dumps(snapshot, sort_keys=True)
        forbidden_values = [
            "synthetic-market",
            "synthetic-account",
            "synthetic-subject-0001",
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "-1250",
            "2500",
        ]
        for value in forbidden_values:
            self.assertNotIn(value, encoded)
        forbidden_keys = {
            "marketplace",
            "account_scope",
            "subject_id",
            "amount_cents",
            "evidence_digest",
            "external_transaction_id",
        }

        def walk(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    self.assertNotIn(key, forbidden_keys)
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(snapshot)
        self.assertEqual(snapshot["schema_version"], "synthetic-ledger-public-snapshot/1")
        self.assertEqual(snapshot["counts"]["ledger_entries"], 4)
        self.assertEqual(snapshot["counts"]["idempotency_conflicts"], 1)

    def test_competitor_audit_plaintext_exemptions_do_not_decrypt_market_contracts(self):
        def git_filter(path):
            result = subprocess.run(
                ["git", "check-attr", "filter", "--", path],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip().rsplit(" ", 1)[-1]

        self.assertEqual(git_filter("docs/competitor-audit/MARKET_CONTRACTS.md"), "git-crypt")
        self.assertEqual(git_filter("docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md"), "unspecified")
        self.assertEqual(git_filter("docs/competitor-audit/SYNTHETIC_LEDGER_PROTOTYPE.md"), "unspecified")

    def test_cli_isolated_end_to_end_and_second_run_is_stable(self):
        db_path = Path(self.temp_dir.name) / "cli.sqlite3"
        command = [
            sys.executable,
            "-X",
            "utf8",
            str(REPO_ROOT / "tools" / "synthetic_ledger_prototype.py"),
            str(FIXTURE_PATH),
            "--db",
            str(db_path),
        ]
        first = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        first_summary = json.loads(first.stdout)
        second = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(second.returncode, 0, second.stderr)
        second_summary = json.loads(second.stdout)

        self.assertEqual(first_summary["counts"]["ledger_entries"], 4)
        self.assertEqual(first_summary["counts"]["idempotency_conflicts"], 1)
        self.assertEqual(first_summary["migration_versions"], [1])
        self.assertEqual(first_summary["state_digest"], second_summary["state_digest"])
        self.assertEqual(first_summary["counts"], second_summary["counts"])


if __name__ == "__main__":
    unittest.main()
