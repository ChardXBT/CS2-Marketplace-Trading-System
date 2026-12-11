import copy
import json
import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from src.synthetic_ledger import ledger


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "synthetic_ledger" / "operations.json"
NOW = "2026-01-02T03:04:05Z"


def fixture_document():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class SyntheticLedgerFailureMatrixTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "ledger.sqlite3"
        self.conn = ledger.connect(self.db_path)
        ledger.apply_migrations(self.conn, NOW)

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

    def empty_fixture(self, operations):
        return {
            "schema_version": "synthetic-ledger-fixture/1",
            "description": "generated offline failure-matrix rows",
            "operations": operations,
        }

    def assert_restore_rejects_backup(self, primary_path, backup_path, expected_code):
        primary_before = primary_path.read_bytes()
        with self.assertRaises(ledger.LedgerValidationError) as caught:
            ledger.restore_ledger_state(primary_path, backup_path, NOW)
        self.assertEqual(caught.exception.code, expected_code)
        self.assertEqual(primary_path.read_bytes(), primary_before)

    def test_malformed_fixture_rows_fail_closed_without_partial_import(self):
        valid_row = fixture_document()["operations"][0]
        malformed_rows = [
            None,
            {**valid_row, "amount_cents": None},
            {key: value for key, value in valid_row.items() if key != "amount_cents"},
            {**valid_row, "unexpected": "field"},
            {**valid_row, "occurred_at": "not-a-utc-time"},
        ]
        for index, row in enumerate(malformed_rows):
            with self.subTest(row=row):
                db_path = Path(self.temp_dir.name) / f"malformed-{index}.sqlite3"
                conn = ledger.connect(db_path)
                try:
                    ledger.apply_migrations(conn, NOW)
                    document = self.empty_fixture([copy.deepcopy(valid_row), row])
                    with self.assertRaises(ledger.LedgerValidationError):
                        ledger.import_fixture(conn, document, NOW)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM operation_intent").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0], 0)
                finally:
                    conn.close()

    def test_unknown_fixture_schema_version_fails_closed(self):
        document = fixture_document()
        document["schema_version"] = "synthetic-ledger-fixture/999"
        with self.assertRaises(ledger.LedgerValidationError) as caught:
            ledger.import_fixture(self.conn, document, NOW)
        self.assertEqual(caught.exception.code, "unsupported_schema_version")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM operation_intent"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 0)

    def test_conflicting_concurrent_inserts_resolve_one_created_and_conflicts(self):
        worker_count = 6
        payloads = [
            self.payload(amount_cents=-1250 - index, evidence_digest=f"{index + 1:x}" * 64)
            for index in range(worker_count)
        ]
        barrier = threading.Barrier(worker_count)
        results = []
        errors = []

        def worker(payload):
            conn = ledger.connect(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(ledger.persist_intent(conn, payload, NOW))
            except Exception as exc:  # noqa: BLE001 - the test records any unclassified race failure.
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(payload,)) for payload in payloads]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), worker_count)
        self.assertEqual([result["status"] for result in results].count("created"), 1)
        self.assertEqual([result["status"] for result in results].count("conflict"), worker_count - 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM operation_intent"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM idempotency_conflict"), 1)

    def test_external_transaction_id_reuse_is_conflict_not_second_entry(self):
        first = self.payload()
        first_result = ledger.execute_operation(self.conn, first, self.dispatcher(first), NOW)
        self.assertEqual(first_result["status"], "confirmed")
        reused_transaction_id = self.response(first)["external_transaction_id"]

        second = self.payload(subject_id="synthetic-subject-0002", evidence_digest="2" * 64)

        def reused_dispatcher(key, dispatched_payload):
            self.assertEqual(dispatched_payload, second)
            return {
                "idempotency_key": key,
                "external_transaction_id": reused_transaction_id,
                "evidence_digest": second["evidence_digest"],
                "occurred_at": NOW,
            }

        result = ledger.execute_operation(self.conn, second, reused_dispatcher, NOW)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["automation_blocked"])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM ledger_entry"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM idempotency_conflict"), 1)

    def test_restore_rejects_missing_backup_path_before_touching_primary(self):
        case_dir = Path(self.temp_dir.name) / "missing-backup"
        case_dir.mkdir()
        primary_path = case_dir / "corrupt-primary.sqlite3"
        backup_path = case_dir / "absent-backup.sqlite3"
        primary_path.write_bytes(b"corrupt primary bytes")

        self.assert_restore_rejects_backup(primary_path, backup_path, "missing_backup")
        self.assertFalse(backup_path.exists())

    def test_restore_rejects_empty_and_non_sqlite_backup_files(self):
        cases = (
            ("empty", b""),
            ("non-sqlite", b"this is not a SQLite database"),
        )
        for case, contents in cases:
            with self.subTest(case=case):
                case_dir = Path(self.temp_dir.name) / f"invalid-backup-{case}"
                case_dir.mkdir()
                primary_path = case_dir / "corrupt-primary.sqlite3"
                backup_path = case_dir / "invalid-backup.sqlite3"
                primary_path.write_bytes(b"corrupt primary bytes")
                backup_path.write_bytes(contents)

                self.assert_restore_rejects_backup(primary_path, backup_path, "invalid_backup")

    def test_restore_rejects_backup_missing_required_synthetic_tables(self):
        case_dir = Path(self.temp_dir.name) / "backup-missing-tables"
        case_dir.mkdir()
        primary_path = case_dir / "corrupt-primary.sqlite3"
        backup_path = case_dir / "incomplete-backup.sqlite3"
        primary_path.write_bytes(b"corrupt primary bytes")

        backup_conn = ledger.connect(backup_path)
        try:
            ledger.apply_migrations(backup_conn, NOW)
            backup_conn.execute("DROP TABLE operation_recovery_hold")
            backup_conn.commit()
        finally:
            backup_conn.close()

        self.assertGreater(backup_path.stat().st_size, 0)
        self.assert_restore_rejects_backup(primary_path, backup_path, "invalid_backup")

    def test_restore_rejects_foreign_key_invalid_backup(self):
        case_dir = Path(self.temp_dir.name) / "backup-foreign-key-invalid"
        case_dir.mkdir()
        primary_path = case_dir / "corrupt-primary.sqlite3"
        backup_path = case_dir / "foreign-key-invalid-backup.sqlite3"
        primary_path.write_bytes(b"corrupt primary bytes")

        backup_conn = ledger.connect(backup_path)
        try:
            ledger.apply_migrations(backup_conn, NOW)
            ledger.import_fixture(backup_conn, fixture_document(), NOW)
            backup_conn.execute("PRAGMA foreign_keys = OFF")
            backup_conn.execute("DELETE FROM operation_intent")
            backup_conn.commit()
            self.assertIsNotNone(backup_conn.execute("PRAGMA foreign_key_check").fetchone())
        finally:
            backup_conn.close()

        self.assert_restore_rejects_backup(primary_path, backup_path, "invalid_backup")

    def test_create_backup_replaces_destination_only_after_validated_copy(self):
        case_dir = Path(self.temp_dir.name) / "backup-destination"
        case_dir.mkdir()
        source_path = case_dir / "source.sqlite3"
        backup_path = case_dir / "destination.sqlite3"
        backup_path.write_bytes(b"pre-existing invalid destination")

        source = ledger.connect(source_path)
        try:
            ledger.apply_migrations(source, NOW)
            ledger.import_fixture(source, fixture_document(), NOW)
            created = ledger.create_backup(source, backup_path)
        finally:
            source.close()

        self.assertEqual(created["schema_version"], ledger.BACKUP_SCHEMA_VERSION)
        self.assertEqual(created["operation_intent_count"], 4)
        self.assertEqual(ledger.validate_backup_file(backup_path)["state_digest"], created["state_digest"])
        valid_backup_bytes = backup_path.read_bytes()
        self.assertNotEqual(valid_backup_bytes, b"pre-existing invalid destination")

        invalid_source_path = case_dir / "invalid-source.sqlite3"
        invalid_source = ledger.connect(invalid_source_path)
        try:
            invalid_source.execute("CREATE TABLE unrelated (value TEXT)")
            invalid_source.commit()
            with self.assertRaises(ledger.LedgerValidationError) as caught:
                ledger.create_backup(invalid_source, backup_path)
            self.assertEqual(caught.exception.code, "invalid_backup")
        finally:
            invalid_source.close()

        self.assertEqual(backup_path.read_bytes(), valid_backup_bytes)
        self.assertEqual(list(case_dir.glob(f".{backup_path.name}.*.tmp")), [])

    def test_conflict_blocks_replay_and_recovery_of_original_pending_payload(self):
        original = self.payload()
        key = ledger.persist_intent(self.conn, original, NOW)["idempotency_key"]
        conflict = ledger.persist_intent(self.conn, self.payload(amount_cents=-1251), NOW)
        self.assertEqual(conflict["status"], "conflict")
        self.conn.close()
        self.conn = ledger.connect(self.db_path)
        recovery = ledger.recover_operation(self.conn, key, None, NOW)
        calls = []
        replay = ledger.execute_operation(self.conn, original, self.dispatcher(original, calls), NOW)
        self.assertEqual(calls, [])
        self.assertFalse(recovery["safe_to_dispatch"])
        self.assertTrue(replay["automation_blocked"])
        self.assertEqual(self.scalar("SELECT dispatch_attempts FROM operation_intent"), 0)
        self.assertTrue(ledger.persist_intent(self.conn, original, NOW)["automation_blocked"])

    def test_atomic_claim_refuses_new_conflict_and_stale_recovery_hold(self):
        for kind in ("conflict", "stale"):
            with self.subTest(kind=kind):
                payload = self.payload(subject_id="synthetic-subject-" + kind)
                key = ledger.persist_intent(self.conn, payload, NOW)["idempotency_key"]
                if kind == "conflict":
                    ledger.persist_intent(self.conn, dict(payload, amount_cents=-1251), NOW)
                else:
                    backup = Path(self.temp_dir.name) / "stale.sqlite3"
                    ledger.create_backup(self.conn, backup)
                    evidence = self.dispatcher(payload)(key, payload)
                    ledger.restore_ledger_state(self.db_path, backup, NOW, newer_evidence=[evidence])
                self.assertFalse(ledger._begin_dispatch(self.conn, key, NOW))
                self.assertFalse(ledger.recover_operation(self.conn, key, None, NOW)["safe_to_dispatch"])

    def test_restore_does_not_replace_unrecognized_sqlite_schema(self):
        backup = Path(self.temp_dir.name) / "valid.sqlite3"
        other = Path(self.temp_dir.name) / "other.sqlite3"
        ledger.create_backup(self.conn, backup)
        conn = sqlite3.connect(other)
        try:
            conn.execute("CREATE TABLE unrelated(value TEXT)")
        finally:
            conn.close()
        before = other.read_bytes()
        with self.assertRaises(ledger.LedgerValidationError) as caught:
            ledger.restore_ledger_state(other, backup, NOW)
        self.assertEqual(caught.exception.code, "unavailable_primary")
        self.assertEqual(other.read_bytes(), before)

    def test_restore_refuses_locked_primary_and_keeps_newer_data(self):
        backup = Path(self.temp_dir.name) / "older.sqlite3"
        ledger.create_backup(self.conn, backup)
        ledger.persist_intent(self.conn, self.payload(), NOW)
        connect = ledger.connect

        def no_wait(path):
            connection = connect(path)
            connection.execute("PRAGMA busy_timeout = 0")
            return connection

        self.conn.execute("BEGIN EXCLUSIVE")
        try:
            with patch.object(ledger, "connect", no_wait), self.assertRaises(ledger.LedgerValidationError) as caught:
                ledger.restore_ledger_state(self.db_path, backup, NOW)
            self.assertEqual(caught.exception.code, "unavailable_primary")
        finally:
            self.conn.rollback()
        self.conn.close()
        self.conn = ledger.connect(self.db_path)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM operation_intent"), 1)

    def test_corrupted_or_missing_state_restores_valid_backup(self):
        for case in ("corrupted", "missing"):
            with self.subTest(case=case):
                case_dir = Path(self.temp_dir.name) / case
                case_dir.mkdir()
                primary_path = case_dir / "ledger.sqlite3"
                backup_path = case_dir / "ledger-backup.sqlite3"
                source = ledger.connect(primary_path)
                ledger.apply_migrations(source, NOW)
                ledger.import_fixture(source, fixture_document(), NOW)
                backup = ledger.create_backup(source, backup_path)
                source.close()

                if case == "corrupted":
                    primary_path.write_bytes(b"not-a-sqlite-ledger")
                else:
                    primary_path.unlink()

                restored = ledger.restore_ledger_state(primary_path, backup_path, NOW)
                self.assertEqual(restored["status"], "restored_from_backup")
                self.assertFalse(restored["automation_blocked"])
                verify = ledger.connect(primary_path)
                try:
                    self.assertEqual(ledger.ledger_state_digest(verify), backup["state_digest"])
                    self.assertEqual(verify.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0], 4)
                finally:
                    verify.close()

    def test_restore_rejects_backup_with_incomplete_or_weakened_schema(self):
        for case in ("missing_columns", "missing_append_only_triggers"):
            with self.subTest(case=case):
                case_dir = Path(self.temp_dir.name) / f"schema-{case}"
                case_dir.mkdir()
                primary_path = case_dir / "primary.sqlite3"
                backup_path = case_dir / "backup.sqlite3"
                primary = ledger.connect(primary_path)
                ledger.apply_migrations(primary, NOW)
                primary.close()
                primary_bytes = primary_path.read_bytes()

                if case == "missing_columns":
                    backup = sqlite3.connect(backup_path)
                    try:
                        for table, key_column in (
                            ("operation_intent", "operation_intent_id"),
                            ("ledger_entry", "ledger_entry_id"),
                            ("idempotency_conflict", "idempotency_key"),
                            ("projection_total", "entry_type"),
                            ("operation_recovery_hold", "idempotency_key"),
                        ):
                            backup.execute(f"CREATE TABLE {table} ({key_column} INTEGER PRIMARY KEY)")
                        backup.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
                        backup.execute(
                            "INSERT INTO schema_migrations(version, applied_at) VALUES (1, ?)",
                            (NOW,),
                        )
                        backup.commit()
                    finally:
                        backup.close()
                else:
                    valid_source = ledger.connect(case_dir / "valid-source.sqlite3")
                    ledger.apply_migrations(valid_source, NOW)
                    ledger.create_backup(valid_source, backup_path)
                    valid_source.close()
                    backup = sqlite3.connect(backup_path)
                    try:
                        backup.execute("DROP TRIGGER ledger_entry_append_only_update")
                        backup.execute("DROP TRIGGER ledger_entry_append_only_delete")
                        backup.commit()
                    finally:
                        backup.close()

                with self.assertRaises(ledger.LedgerValidationError):
                    ledger.restore_ledger_state(primary_path, backup_path, NOW)
                self.assertEqual(primary_path.read_bytes(), primary_bytes)

    def test_restore_rejects_semantically_inconsistent_backup_rows(self):
        for case in ("ledger_intent_mismatch", "confirmed_intent_without_ledger"):
            with self.subTest(case=case):
                case_dir = Path(self.temp_dir.name) / f"semantic-{case}"
                case_dir.mkdir()
                primary_path = case_dir / "primary.sqlite3"
                backup_path = case_dir / "backup.sqlite3"
                source = ledger.connect(primary_path)
                ledger.apply_migrations(source, NOW)
                ledger.import_fixture(source, fixture_document(), NOW)
                ledger.create_backup(source, backup_path)
                source.close()
                primary_bytes = primary_path.read_bytes()

                backup = sqlite3.connect(backup_path)
                try:
                    if case == "ledger_intent_mismatch":
                        trigger_sql = backup.execute(
                            "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'ledger_entry_append_only_update'"
                        ).fetchone()[0]
                        backup.execute("DROP TRIGGER ledger_entry_append_only_update")
                        backup.execute("UPDATE ledger_entry SET amount_cents = amount_cents + 1")
                        backup.execute(trigger_sql)
                    else:
                        backup.execute(
                            """
                            INSERT INTO operation_intent(
                                idempotency_key, payload_hash, marketplace, account_scope, operation_type,
                                subject_id, amount_cents, currency, state, dispatch_attempts,
                                external_transaction_id, evidence_digest, created_at, updated_at
                            )
                            SELECT
                                'sl1:synthetic-market:synthetic-account:purchase_cost:missing-ledger',
                                payload_hash, marketplace, account_scope, operation_type,
                                subject_id, amount_cents, currency, 'confirmed', dispatch_attempts,
                                external_transaction_id, evidence_digest, created_at, updated_at
                            FROM operation_intent
                            LIMIT 1
                            """
                        )
                    backup.commit()
                finally:
                    backup.close()

                with self.assertRaises(ledger.LedgerValidationError):
                    ledger.restore_ledger_state(primary_path, backup_path, NOW)
                self.assertEqual(primary_path.read_bytes(), primary_bytes)

    def test_stale_backup_recovery_blocks_automatic_retry_until_positive_evidence(self):
        cases = (
            ("missing-primary", True, "restored_stale_blocked"),
            ("valid-stale-primary", True, "primary_valid_stale_blocked"),
            ("valid-stale-primary-without-intent", False, "primary_valid_stale_blocked"),
        )
        for case, persist_before_backup, expected_status in cases:
            with self.subTest(case=case):
                case_dir = Path(self.temp_dir.name) / case
                case_dir.mkdir()
                primary_path = case_dir / "stale-primary.sqlite3"
                backup_path = case_dir / "stale-backup.sqlite3"
                source = ledger.connect(primary_path)
                ledger.apply_migrations(source, NOW)
                payload = self.payload()
                if persist_before_backup:
                    created = ledger.persist_intent(source, payload, NOW)
                    self.assertEqual(created["status"], "created")
                ledger.create_backup(source, backup_path)
                if not persist_before_backup:
                    created = ledger.persist_intent(source, payload, NOW)
                    self.assertEqual(created["status"], "created")

                captured_evidence = []

                def dispatch_after_backup(key, dispatched_payload):
                    self.assertEqual(dispatched_payload, payload)
                    evidence = self.response(payload)
                    evidence["idempotency_key"] = key
                    captured_evidence.append(evidence)
                    return evidence

                completed = ledger.execute_operation(source, payload, dispatch_after_backup, NOW)
                self.assertEqual(completed["status"], "confirmed")
                self.assertEqual(len(captured_evidence), 1)
                source.close()
                if case == "missing-primary":
                    primary_path.unlink()
                else:
                    shutil.copyfile(backup_path, primary_path)

                restored = ledger.restore_ledger_state(
                    primary_path,
                    backup_path,
                    NOW,
                    newer_evidence=captured_evidence,
                )
                self.assertEqual(restored["status"], expected_status)
                self.assertTrue(restored["automation_blocked"])

                restored_conn = ledger.connect(primary_path)
                try:
                    def forbidden_dispatch(_key, _payload):
                        raise AssertionError("stale restored backup must not automatically redispatch")

                    retried = ledger.execute_operation(restored_conn, payload, forbidden_dispatch, NOW)
                    self.assertEqual(retried["status"], "blocked_stale_recovery")
                    self.assertTrue(retried["automation_blocked"])
                    self.assertEqual(restored_conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0], 0)

                    key = captured_evidence[0]["idempotency_key"]
                    recovered = ledger.recover_operation(restored_conn, key, captured_evidence[0], NOW)
                    self.assertEqual(recovered["status"], "confirmed_from_external_evidence")
                    self.assertEqual(restored_conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0], 1)
                finally:
                    restored_conn.close()

    def test_projection_rebuild_after_projection_loss_reproduces_totals(self):
        ledger.import_fixture(self.conn, fixture_document(), NOW)
        expected = {}
        for row in self.conn.execute(
            """
            SELECT entry_type, COUNT(*) AS entry_count, SUM(amount_cents) AS total_amount_cents,
                   MAX(ledger_entry_id) AS last_ledger_entry_id
            FROM ledger_entry GROUP BY entry_type
            """
        ):
            expected[row["entry_type"]] = {
                "entry_count": row["entry_count"],
                "total_amount_cents": row["total_amount_cents"],
                "last_ledger_entry_id": row["last_ledger_entry_id"],
            }

        first = ledger.rebuild_projection(self.conn)
        self.assertEqual(first, expected)
        digest_before_loss = ledger.ledger_state_digest(self.conn)
        self.conn.execute("DELETE FROM projection_total")
        self.conn.commit()
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM projection_total"), 0)

        rebuilt = ledger.rebuild_projection(self.conn)
        self.assertEqual(rebuilt, expected)
        self.assertEqual(ledger.ledger_state_digest(self.conn), digest_before_loss)

    def test_empty_fixture_import_is_stable_and_zero_count(self):
        document = self.empty_fixture([])
        first = ledger.import_fixture(self.conn, document, NOW)
        digest_after_first = ledger.ledger_state_digest(self.conn)
        second = ledger.import_fixture(self.conn, document, NOW)

        self.assertEqual(first["operation_rows_seen"], 0)
        self.assertEqual(first["created_count"], 0)
        self.assertEqual(first["exact_duplicate_count"], 0)
        self.assertEqual(second["exact_duplicate_count"], 0)
        self.assertEqual(second["operation_intent_count"], 0)
        self.assertEqual(second["ledger_entry_count"], 0)
        self.assertEqual(second["conflict_count"], 0)
        self.assertEqual(ledger.ledger_state_digest(self.conn), digest_after_first)

    def test_plaintext_gitattributes_are_anchored_to_synthetic_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        attribute_lines = (repo_root / ".gitattributes").read_text(encoding="utf-8").splitlines()
        required = {
            "/docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md !filter !diff",
            "/docs/competitor-audit/SYNTHETIC_LEDGER_PROTOTYPE.md !filter !diff",
            "/tests/test_synthetic_ledger_failure_matrix.py !filter !diff",
        }
        self.assertTrue(required.issubset(set(attribute_lines)))
        self.assertNotIn("/docs/competitor-audit/** !filter !diff", attribute_lines)

    def test_out_of_order_migration_and_import_input_is_deterministic(self):
        purchase = self.payload(occurred_at="2026-01-01T00:00:00Z")
        sale = self.payload(
            operation_type="sale_proceeds",
            amount_cents=2500,
            evidence_digest="b" * 64,
            occurred_at="2026-01-02T00:00:00Z",
        )
        adjustment = self.payload(
            operation_type="adjustment",
            amount_cents=-25,
            evidence_digest="c" * 64,
            occurred_at="2026-01-03T00:00:00Z",
        )
        out_of_order = self.empty_fixture([adjustment, purchase, sale])
        canonical = self.empty_fixture([purchase, sale, adjustment])
        outcomes = []

        for index, (migrate_first, document) in enumerate(((True, out_of_order), (False, canonical))):
            db_path = Path(self.temp_dir.name) / f"ordered-{index}.sqlite3"
            conn = ledger.connect(db_path)
            try:
                if migrate_first:
                    ledger.apply_migrations(conn, NOW)
                summary = ledger.import_fixture(conn, document, NOW)
                outcomes.append(
                    {
                        "summary": summary,
                        "digest": ledger.ledger_state_digest(conn),
                        "versions": [
                            row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")
                        ],
                    }
                )
            finally:
                conn.close()

        self.assertEqual(outcomes[0]["versions"], [1])
        self.assertEqual(outcomes[1]["versions"], [1])
        self.assertEqual(outcomes[0]["digest"], outcomes[1]["digest"])
        self.assertEqual(outcomes[0]["summary"]["ledger_entry_count"], 3)
        self.assertEqual(outcomes[1]["summary"]["ledger_entry_count"], 3)


if __name__ == "__main__":
    unittest.main()
