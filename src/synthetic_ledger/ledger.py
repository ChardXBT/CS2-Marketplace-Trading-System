"""Offline synthetic append-only ledger and durable idempotency prototype.

The module models failure and recovery behavior with generated data only. It
never contacts a marketplace, reads credentials, or changes runtime trading
behavior. SQLite is used as an ephemeral local durability primitive so unique
constraints, transactions, append-only triggers, crash windows, and concurrent
writers are real rather than mocked away.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = "synthetic-ledger/1"
FIXTURE_SCHEMA_VERSION = "synthetic-ledger-fixture/1"
PUBLIC_SNAPSHOT_SCHEMA_VERSION = "synthetic-ledger-public-snapshot/1"
MAX_AMOUNT_CENTS = 2**63 - 1
CURRENCY = "USD"

POSITIVE_ENTRY_TYPES = {"sale_proceeds"}
NEGATIVE_ENTRY_TYPES = {"purchase_cost", "marketplace_fee"}
SIGNED_ENTRY_TYPES = {"adjustment", "reversal", "import"}
ENTRY_TYPES = POSITIVE_ENTRY_TYPES | NEGATIVE_ENTRY_TYPES | SIGNED_ENTRY_TYPES

PAYLOAD_FIELDS = {
    "marketplace",
    "account_scope",
    "operation_type",
    "subject_id",
    "amount_cents",
    "currency",
    "evidence_digest",
}
FIXTURE_OPERATION_FIELDS = PAYLOAD_FIELDS | {"occurred_at"}
EVIDENCE_FIELDS = {"idempotency_key", "external_transaction_id", "evidence_digest", "occurred_at"}

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UTC_TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
DECIMAL_RE = re.compile(r"^[+-]?[0-9]+(\.[0-9]+)?$")


class LedgerValidationError(ValueError):
    """Validation failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SimulatedCrash(Exception):
    """Raised by tests to simulate process death after external dispatch."""


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_text(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_control_characters(value: str) -> bool:
    return any(unicodedata.category(character)[0] == "C" for character in value)


def validate_utc_timestamp(value: Any, field: str = "timestamp") -> str:
    if not isinstance(value, str) or not UTC_TIMESTAMP_RE.fullmatch(value):
        raise LedgerValidationError("timestamp_must_be_utc", f"{field} must use RFC3339 UTC seconds ending in Z")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise LedgerValidationError("invalid_timestamp", f"{field} must be a valid calendar timestamp") from exc
    return value


def _validate_text(value: Any, field: str, *, slug: bool = False, max_length: int = 256) -> str:
    if not isinstance(value, str):
        raise LedgerValidationError("invalid_type", f"{field} must be a string")
    if not value:
        raise LedgerValidationError("empty_value", f"{field} must not be empty")
    if len(value) > max_length:
        raise LedgerValidationError("out_of_range", f"{field} is too long")
    if _has_control_characters(value):
        raise LedgerValidationError("invalid_text", f"{field} must not contain control characters")
    if slug and not SLUG_RE.fullmatch(value):
        raise LedgerValidationError("invalid_text", f"{field} must be a lowercase ASCII slug")
    return value


def validate_operation_payload(payload: Any) -> dict[str, Any]:
    """Validate and return a normalized synthetic operation payload."""

    if not isinstance(payload, dict):
        raise LedgerValidationError("invalid_type", "operation payload must be an object")
    missing = sorted(PAYLOAD_FIELDS - set(payload))
    if missing:
        raise LedgerValidationError("missing_field", f"missing required field {missing[0]}")
    unexpected = sorted(set(payload) - PAYLOAD_FIELDS)
    if unexpected:
        raise LedgerValidationError("unexpected_field", f"unexpected field {unexpected[0]}")

    normalized = {
        "marketplace": _validate_text(payload["marketplace"], "marketplace", slug=True),
        "account_scope": _validate_text(payload["account_scope"], "account_scope", slug=True),
        "operation_type": _validate_text(payload["operation_type"], "operation_type", slug=True),
        "subject_id": _validate_text(payload["subject_id"], "subject_id"),
        "amount_cents": payload["amount_cents"],
        "currency": _validate_text(payload["currency"], "currency", max_length=3),
        "evidence_digest": _validate_text(payload["evidence_digest"], "evidence_digest", max_length=64),
    }

    if normalized["operation_type"] not in ENTRY_TYPES:
        raise LedgerValidationError("invalid_operation_type", "operation_type is outside the synthetic schema")
    if normalized["currency"] != CURRENCY:
        raise LedgerValidationError("invalid_currency", "synthetic ledger uses USD integer cents only")
    if not SHA256_RE.fullmatch(normalized["evidence_digest"]):
        raise LedgerValidationError("invalid_evidence_digest", "evidence_digest must be lowercase SHA-256 hex")

    amount = normalized["amount_cents"]
    if not _is_int(amount):
        raise LedgerValidationError("invalid_type", "amount_cents must be an integer, not a float or boolean")
    if amount == 0:
        raise LedgerValidationError("amount_must_be_nonzero", "ledger amounts must be nonzero integer cents")
    if abs(amount) > MAX_AMOUNT_CENTS:
        raise LedgerValidationError("out_of_range", "amount_cents exceeds the signed 63-bit synthetic boundary")
    operation_type = normalized["operation_type"]
    if operation_type in POSITIVE_ENTRY_TYPES and amount <= 0:
        raise LedgerValidationError("invalid_amount_sign", f"{operation_type} must be positive")
    if operation_type in NEGATIVE_ENTRY_TYPES and amount >= 0:
        raise LedgerValidationError("invalid_amount_sign", f"{operation_type} must be negative")
    return normalized


def payload_hash(payload: dict[str, Any]) -> str:
    normalized = validate_operation_payload(payload)
    return _sha256_text(_canonical_json(normalized))


def idempotency_key(payload: dict[str, Any]) -> str:
    """Derive the stable logical-operation key.

    The amount and evidence digest are intentionally absent: changing them under
    the same logical operation must be detected as a payload conflict, not
    silently mint a second key. The subject is hashed so keys do not reproduce
    item or subject text.
    """

    normalized = validate_operation_payload(payload)
    subject_digest = _sha256_text(normalized["subject_id"])[:24]
    return ":".join(
        [
            "sl1",
            normalized["marketplace"],
            normalized["account_scope"],
            normalized["operation_type"],
            subject_digest,
        ]
    )


def apply_migrations(conn: sqlite3.Connection, now: str) -> list[int]:
    """Apply the plaintext schema idempotently and return newly applied versions."""

    validate_utc_timestamp(now, "applied_at")
    migration_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if migration_exists and conn.execute("SELECT 1 FROM schema_migrations WHERE version = 1").fetchone():
        return []

    schema_sql = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    with conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)",
            (now,),
        )
    return [1] if cursor.rowcount else []


def _insert_conflict(
    conn: sqlite3.Connection,
    key: str,
    existing_hash: str,
    attempted_hash: str,
    detail: str,
    now: str,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO idempotency_conflict(
                idempotency_key, existing_payload_hash, attempted_payload_hash, detail, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (key, existing_hash, attempted_hash, detail, now),
        )


def _locked_error(exc: sqlite3.Error) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def persist_intent(conn: sqlite3.Connection, payload: dict[str, Any], now: str) -> dict[str, Any]:
    """Persist an operation intent before any external dispatch.

    Exact duplicates return the existing intent. Conflicting payload reuse is
    durably quarantined in ``idempotency_conflict`` and blocks automation.
    """

    normalized = validate_operation_payload(payload)
    validate_utc_timestamp(now, "created_at")
    key = idempotency_key(normalized)
    digest = payload_hash(normalized)

    for attempt in range(20):
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO operation_intent(
                        idempotency_key, payload_hash, marketplace, account_scope, operation_type,
                        subject_id, amount_cents, currency, state, dispatch_attempts,
                        evidence_digest, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                    """,
                    (
                        key,
                        digest,
                        normalized["marketplace"],
                        normalized["account_scope"],
                        normalized["operation_type"],
                        normalized["subject_id"],
                        normalized["amount_cents"],
                        normalized["currency"],
                        normalized["evidence_digest"],
                        now,
                        now,
                    ),
                )
            return {
                "status": "created",
                "idempotency_key": key,
                "payload_hash": digest,
                "automation_blocked": False,
            }
        except sqlite3.IntegrityError:
            existing = get_intent(conn, key)
            if existing is None:
                raise
            if existing["payload_hash"] == digest:
                return {
                    "status": "exact_duplicate",
                    "idempotency_key": key,
                    "payload_hash": digest,
                    "operation_state": existing["state"],
                    "automation_blocked": False,
                }
            _insert_conflict(conn, key, existing["payload_hash"], digest, "same key with different payload", now)
            return {
                "status": "conflict",
                "idempotency_key": key,
                "payload_hash": digest,
                "existing_payload_hash": existing["payload_hash"],
                "automation_blocked": True,
            }
        except sqlite3.OperationalError as exc:
            if not _locked_error(exc) or attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))
    raise AssertionError("unreachable")


def get_intent(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM operation_intent WHERE idempotency_key = ?", (key,)).fetchone()


def _begin_dispatch(conn: sqlite3.Connection, key: str, now: str) -> bool:
    for attempt in range(20):
        try:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE operation_intent
                    SET state = 'dispatching', dispatch_attempts = dispatch_attempts + 1, updated_at = ?
                    WHERE idempotency_key = ? AND state = 'pending' AND dispatch_attempts = 0
                    """,
                    (now, key),
                )
            return cursor.rowcount == 1
        except sqlite3.OperationalError as exc:
            if not _locked_error(exc) or attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))
    return False


def _mark_ambiguous(conn: sqlite3.Connection, key: str, now: str) -> None:
    with conn:
        conn.execute(
            """
            UPDATE operation_intent
            SET state = 'ambiguous', updated_at = ?
            WHERE idempotency_key = ? AND state = 'dispatching'
            """,
            (now, key),
        )


def validate_external_evidence(evidence: Any) -> dict[str, Any]:
    if not isinstance(evidence, dict):
        raise LedgerValidationError("invalid_type", "external evidence must be an object")
    missing = sorted(EVIDENCE_FIELDS - set(evidence))
    if missing:
        raise LedgerValidationError("missing_field", f"missing external evidence field {missing[0]}")
    unexpected = sorted(set(evidence) - EVIDENCE_FIELDS)
    if unexpected:
        raise LedgerValidationError("unexpected_field", f"unexpected external evidence field {unexpected[0]}")
    normalized = {
        "idempotency_key": _validate_text(evidence["idempotency_key"], "idempotency_key"),
        "external_transaction_id": _validate_text(evidence["external_transaction_id"], "external_transaction_id"),
        "evidence_digest": _validate_text(evidence["evidence_digest"], "evidence_digest", max_length=64),
        "occurred_at": validate_utc_timestamp(evidence["occurred_at"], "occurred_at"),
    }
    if not SHA256_RE.fullmatch(normalized["evidence_digest"]):
        raise LedgerValidationError("invalid_evidence_digest", "evidence_digest must be lowercase SHA-256 hex")
    return normalized


def _ledger_exact_match(existing: sqlite3.Row, intent: sqlite3.Row, evidence: dict[str, Any]) -> bool:
    return (
        existing["payload_hash"] == intent["payload_hash"]
        and existing["entry_type"] == intent["operation_type"]
        and existing["amount_cents"] == intent["amount_cents"]
        and existing["currency"] == intent["currency"]
        and existing["external_transaction_id"] == evidence["external_transaction_id"]
        and existing["evidence_digest"] == evidence["evidence_digest"]
        and existing["occurred_at"] == evidence["occurred_at"]
    )


def _classify_ledger_integrity_error(
    conn: sqlite3.Connection,
    key: str,
    intent: sqlite3.Row,
    evidence: dict[str, Any],
    now: str,
) -> dict[str, Any] | None:
    existing = conn.execute("SELECT * FROM ledger_entry WHERE idempotency_key = ?", (key,)).fetchone()
    if existing is not None:
        if _ledger_exact_match(existing, intent, evidence):
            return {
                "status": "exact_duplicate",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "ledger_entry_id": existing["ledger_entry_id"],
                "automation_blocked": False,
            }
        _insert_conflict(conn, key, existing["payload_hash"], intent["payload_hash"], "ledger key conflict", now)
        return {
            "status": "conflict",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": True,
        }

    tx_row = conn.execute(
        "SELECT * FROM ledger_entry WHERE external_transaction_id = ?",
        (evidence["external_transaction_id"],),
    ).fetchone()
    if tx_row is not None:
        _insert_conflict(conn, key, tx_row["payload_hash"], intent["payload_hash"], "external transaction already recorded", now)
        return {
            "status": "conflict",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": True,
        }
    return None


def record_confirmation(
    conn: sqlite3.Connection,
    key: str,
    evidence: dict[str, Any],
    now: str,
) -> dict[str, Any]:
    """Insert the money fact and confirm the intent in one local transaction."""

    validate_utc_timestamp(now, "recorded_at")
    evidence = validate_external_evidence(evidence)
    if evidence["idempotency_key"] != key:
        raise LedgerValidationError("evidence_key_mismatch", "external evidence is not bound to this idempotency key")
    intent = get_intent(conn, key)
    if intent is None:
        raise KeyError(f"unknown idempotency key: {key}")
    if evidence["evidence_digest"] != intent["evidence_digest"]:
        raise LedgerValidationError("evidence_digest_mismatch", "external evidence digest differs from the persisted payload")

    if intent["state"] == "confirmed":
        existing = conn.execute("SELECT * FROM ledger_entry WHERE idempotency_key = ?", (key,)).fetchone()
        if existing is not None and _ledger_exact_match(existing, intent, evidence):
            return {
                "status": "exact_duplicate",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "ledger_entry_id": existing["ledger_entry_id"],
                "automation_blocked": False,
            }

    for attempt in range(20):
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                INSERT INTO ledger_entry(
                    idempotency_key, payload_hash, entry_type, amount_cents, currency,
                    occurred_at, recorded_at, operation_intent_id, external_transaction_id, evidence_digest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    intent["payload_hash"],
                    intent["operation_type"],
                    intent["amount_cents"],
                    intent["currency"],
                    evidence["occurred_at"],
                    now,
                    intent["operation_intent_id"],
                    evidence["external_transaction_id"],
                    evidence["evidence_digest"],
                ),
            )
            conn.execute(
                """
                UPDATE operation_intent
                SET state = 'confirmed', external_transaction_id = ?, updated_at = ?
                WHERE idempotency_key = ?
                """,
                (evidence["external_transaction_id"], now, key),
            )
            conn.commit()
            return {
                "status": "confirmed",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "ledger_entry_id": cursor.lastrowid,
                "automation_blocked": False,
            }
        except sqlite3.IntegrityError:
            conn.rollback()
            classified = _classify_ledger_integrity_error(conn, key, intent, evidence, now)
            if classified is not None:
                if classified["status"] == "exact_duplicate":
                    with conn:
                        conn.execute(
                            """
                            UPDATE operation_intent
                            SET state = 'confirmed', external_transaction_id = ?, updated_at = ?
                            WHERE idempotency_key = ? AND state != 'confirmed'
                            """,
                            (evidence["external_transaction_id"], now, key),
                        )
                return classified
            raise
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if not _locked_error(exc) or attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))
    raise AssertionError("unreachable")


def execute_operation(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    dispatcher: Callable[[str, dict[str, Any]], dict[str, Any]],
    now: str,
    *,
    crash_after_dispatch: bool = False,
) -> dict[str, Any]:
    """Execute the synthetic persist-dispatch-confirm path once.

    ``dispatcher`` is always a test-controlled local callable. Timeout and
    connection errors make the operation ambiguous rather than retryable.
    """

    normalized = validate_operation_payload(payload)
    intent_result = persist_intent(conn, normalized, now)
    if intent_result["status"] == "conflict":
        return intent_result
    key = intent_result["idempotency_key"]
    intent = get_intent(conn, key)
    if intent is None:
        raise RuntimeError("persisted intent is missing")

    if intent["state"] == "confirmed":
        ledger_row = conn.execute("SELECT ledger_entry_id FROM ledger_entry WHERE idempotency_key = ?", (key,)).fetchone()
        if ledger_row is None:
            return {
                "status": "blocked_inconsistent",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "automation_blocked": True,
            }
        return {
            "status": "exact_duplicate",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "ledger_entry_id": ledger_row["ledger_entry_id"],
            "automation_blocked": False,
        }
    if intent["state"] != "pending" or intent["dispatch_attempts"] != 0:
        return {
            "status": "blocked_ambiguous",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": True,
        }
    if not _begin_dispatch(conn, key, now):
        refreshed = get_intent(conn, key)
        status = "exact_duplicate" if refreshed is not None and refreshed["state"] == "confirmed" else "blocked_ambiguous"
        return {
            "status": status,
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": status != "exact_duplicate",
        }

    try:
        evidence = dispatcher(key, dict(normalized))
    except (TimeoutError, ConnectionError) as exc:
        _mark_ambiguous(conn, key, now)
        return {
            "status": "ambiguous",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": True,
            "error_type": type(exc).__name__,
        }

    if crash_after_dispatch:
        raise SimulatedCrash("simulated process death after dispatch before local commit")
    return record_confirmation(conn, key, evidence, now)


def recover_operation(
    conn: sqlite3.Connection,
    key: str,
    external_evidence: dict[str, Any] | None,
    now: str,
) -> dict[str, Any]:
    """Recover a persisted intent after restart without assuming absence means not completed."""

    intent = get_intent(conn, key)
    if intent is None:
        raise KeyError(f"unknown idempotency key: {key}")
    if intent["state"] == "confirmed":
        return {"status": "already_confirmed", "idempotency_key": key, "safe_to_dispatch": False}
    if intent["state"] == "pending" and intent["dispatch_attempts"] == 0:
        return {"status": "not_sent", "idempotency_key": key, "safe_to_dispatch": True}
    if external_evidence is None:
        return {"status": "blocked_ambiguous", "idempotency_key": key, "safe_to_dispatch": False}

    evidence = validate_external_evidence(external_evidence)
    if evidence["idempotency_key"] != key:
        return {"status": "blocked_ambiguous", "idempotency_key": key, "safe_to_dispatch": False}
    result = record_confirmation(conn, key, evidence, now)
    if result["status"] == "confirmed":
        result["status"] = "confirmed_from_external_evidence"
    elif result["status"] == "exact_duplicate":
        result["status"] = "already_confirmed"
    result["safe_to_dispatch"] = False
    return result


def _validate_fixture(fixture: Any) -> dict[str, Any]:
    if not isinstance(fixture, dict):
        raise LedgerValidationError("invalid_type", "fixture must be an object")
    expected = {"schema_version", "description", "operations"}
    missing = sorted(expected - set(fixture))
    if missing:
        raise LedgerValidationError("missing_field", f"missing fixture field {missing[0]}")
    unexpected = sorted(set(fixture) - expected)
    if unexpected:
        raise LedgerValidationError("unexpected_field", f"unexpected fixture field {unexpected[0]}")
    if fixture["schema_version"] != FIXTURE_SCHEMA_VERSION:
        raise LedgerValidationError("unsupported_schema_version", f"fixture must be {FIXTURE_SCHEMA_VERSION}")
    if not isinstance(fixture["operations"], list):
        raise LedgerValidationError("invalid_type", "fixture operations must be an array")
    return fixture


def import_fixture(conn: sqlite3.Connection, fixture: dict[str, Any], now: str) -> dict[str, Any]:
    """Import deterministic synthetic operations idempotently.

    A conflicting fixture row is quarantined. Re-running the same fixture does
    not duplicate operations, entries, or conflict records.
    """

    fixture = _validate_fixture(fixture)
    created_count = 0
    exact_duplicate_count = 0
    conflict_count = 0

    for index, operation in enumerate(fixture["operations"]):
        if not isinstance(operation, dict):
            raise LedgerValidationError("invalid_type", f"fixture operation {index} must be an object")
        missing = sorted(FIXTURE_OPERATION_FIELDS - set(operation))
        if missing:
            raise LedgerValidationError("missing_field", f"fixture operation {index} missing {missing[0]}")
        unexpected = sorted(set(operation) - FIXTURE_OPERATION_FIELDS)
        if unexpected:
            raise LedgerValidationError("unexpected_field", f"fixture operation {index} has unexpected {unexpected[0]}")
        occurred_at = validate_utc_timestamp(operation["occurred_at"], "occurred_at")
        payload = {field: operation[field] for field in sorted(PAYLOAD_FIELDS)}
        normalized = validate_operation_payload(payload)
        intent_result = persist_intent(conn, normalized, now)
        key = intent_result["idempotency_key"]
        if intent_result["status"] == "conflict":
            conflict_count += 1
            continue
        ledger_row = None
        if intent_result["status"] == "exact_duplicate":
            exact_duplicate_count += 1
            ledger_row = conn.execute(
                "SELECT ledger_entry_id FROM ledger_entry WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
        else:
            created_count += 1

        intent = get_intent(conn, key)
        if intent is None:
            raise RuntimeError("synthetic import intent disappeared")
        if intent["state"] == "pending":
            if intent["dispatch_attempts"] != 0 or not _begin_dispatch(conn, key, now):
                raise RuntimeError("newly created synthetic import intent could not start dispatch")
        elif intent["state"] == "confirmed":
            if ledger_row is None:
                raise RuntimeError("confirmed synthetic import intent is missing its ledger row")
        elif intent["state"] not in {"dispatching", "ambiguous"}:
            raise RuntimeError(f"synthetic import intent has unexpected state {intent['state']}")

        evidence = {
            "idempotency_key": key,
            "external_transaction_id": f"synthetic-external-{intent_result['payload_hash'][:24]}",
            "evidence_digest": normalized["evidence_digest"],
            "occurred_at": occurred_at,
        }
        confirmation = record_confirmation(conn, key, evidence, now)
        if confirmation["status"] == "conflict":
            conflict_count += 1
            continue
        if confirmation["status"] not in {"confirmed", "exact_duplicate"}:
            raise RuntimeError(f"synthetic import could not confirm operation {index}: {confirmation['status']}")

    return {
        "schema_version": fixture["schema_version"],
        "operation_rows_seen": len(fixture["operations"]),
        "created_count": created_count,
        "exact_duplicate_count": exact_duplicate_count,
        "conflict_count": conn.execute("SELECT COUNT(*) FROM idempotency_conflict").fetchone()[0],
        "operation_intent_count": conn.execute("SELECT COUNT(*) FROM operation_intent").fetchone()[0],
        "ledger_entry_count": conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0],
    }


def ledger_state_digest(conn: sqlite3.Connection) -> str:
    """Digest durable table state in a deterministic order."""

    tables = {}
    for table in ("schema_migrations", "operation_intent", "ledger_entry", "idempotency_conflict"):
        order_column = {
            "schema_migrations": "version",
            "operation_intent": "operation_intent_id",
            "ledger_entry": "ledger_entry_id",
            "idempotency_conflict": "idempotency_key",
        }[table]
        rows = [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order_column}")]
        tables[table] = rows
    return _sha256_text(_canonical_json(tables))


def public_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return a redacted public artifact containing counts and digests only."""

    versions = [
        row["version"] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")
    ]
    return {
        "schema_version": PUBLIC_SNAPSHOT_SCHEMA_VERSION,
        "generated_by": "offline-synthetic-ledger-prototype",
        "migration_versions": versions,
        "counts": {
            "schema_migrations": len(versions),
            "operation_intents": conn.execute("SELECT COUNT(*) FROM operation_intent").fetchone()[0],
            "ledger_entries": conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0],
            "idempotency_conflicts": conn.execute("SELECT COUNT(*) FROM idempotency_conflict").fetchone()[0],
        },
        "state_digest": ledger_state_digest(conn),
    }


def dollars_to_cents(value: Any) -> int:
    """Convert a decimal dollar string to integer cents using decimal half-up rounding."""

    if not isinstance(value, str):
        raise LedgerValidationError("invalid_type", "dollar input must be a decimal string; floats are forbidden")
    if not DECIMAL_RE.fullmatch(value):
        raise LedgerValidationError("invalid_decimal", "dollar input must be a finite decimal string")
    try:
        cents = (Decimal(value) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise LedgerValidationError("invalid_decimal", "dollar input must be finite") from exc
    result = int(cents)
    if abs(result) > MAX_AMOUNT_CENTS:
        raise LedgerValidationError("out_of_range", "converted cents exceed the signed 63-bit synthetic boundary")
    return result


def calculate_fee_cents(gross_cents: Any, fee_basis_points: Any) -> int:
    """Calculate a synthetic fee with decimal half-up rounding at cent boundaries."""

    if not _is_int(gross_cents) or not _is_int(fee_basis_points):
        raise LedgerValidationError("invalid_type", "fee inputs must be integers")
    if gross_cents < 0 or gross_cents > MAX_AMOUNT_CENTS:
        raise LedgerValidationError("out_of_range", "gross_cents must be between zero and the synthetic maximum")
    if fee_basis_points < 0 or fee_basis_points > 10000:
        raise LedgerValidationError("out_of_range", "fee_basis_points must be between 0 and 10000")
    exact = (Decimal(gross_cents) * Decimal(fee_basis_points)) / Decimal(10000)
    result = int(exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if result > MAX_AMOUNT_CENTS:
        raise LedgerValidationError("out_of_range", "fee exceeds the signed 63-bit synthetic boundary")
    return result
