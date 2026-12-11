"""Offline synthetic append-only ledger and durable idempotency prototype.

The module models failure and recovery behavior with generated data only. It
never contacts a marketplace, reads credentials, or changes runtime trading
behavior. SQLite is used as an ephemeral local durability primitive so unique
constraints, transactions, append-only triggers, crash windows, and concurrent
writers are real rather than mocked away.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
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
BACKUP_SCHEMA_VERSION = "synthetic-ledger-backup/1"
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
REQUIRED_LEDGER_TABLES = {
    "schema_migrations",
    "operation_intent",
    "ledger_entry",
    "idempotency_conflict",
    "projection_total",
    "operation_recovery_hold",
}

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
    """Apply the plaintext schema idempotently and return newly applied versions.

    The prototype schema is declarative and every object uses IF NOT EXISTS, so
    rerunning it is safe and also repairs a partially applied synthetic schema.
    """

    validate_utc_timestamp(now, "applied_at")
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


def _dispatch_barrier(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    hold = conn.execute(
        "SELECT reason FROM operation_recovery_hold WHERE idempotency_key = ?", (key,)
    ).fetchone()
    if hold is not None:
        return {"status": "blocked_stale_recovery", "recovery_hold_reason": hold["reason"]}
    if conn.execute("SELECT 1 FROM idempotency_conflict WHERE idempotency_key = ?", (key,)).fetchone():
        return {"status": "blocked_conflict"}
    return None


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
                "automation_blocked": _dispatch_barrier(conn, key) is not None,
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
                    "automation_blocked": _dispatch_barrier(conn, key) is not None,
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
                      AND NOT EXISTS (
                          SELECT 1 FROM idempotency_conflict
                          WHERE idempotency_key = operation_intent.idempotency_key
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM operation_recovery_hold
                          WHERE idempotency_key = operation_intent.idempotency_key
                      )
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
            rebuild_projection(conn)
            return {
                "status": "exact_duplicate",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "ledger_entry_id": existing["ledger_entry_id"],
                "automation_blocked": False,
            }

    confirmation = None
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
            confirmation = {
                "status": "confirmed",
                "idempotency_key": key,
                "payload_hash": intent["payload_hash"],
                "ledger_entry_id": cursor.lastrowid,
                "automation_blocked": False,
            }
            break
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
                    rebuild_projection(conn)
                return classified
            raise
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if not _locked_error(exc) or attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))
    if confirmation is None:
        raise AssertionError("unreachable")
    rebuild_projection(conn)
    return confirmation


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
        rebuild_projection(conn)
        return {
            "status": "exact_duplicate",
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "ledger_entry_id": ledger_row["ledger_entry_id"],
            "automation_blocked": False,
        }
    barrier = _dispatch_barrier(conn, key)
    if barrier:
        return {
            **barrier,
            "idempotency_key": key,
            "payload_hash": intent["payload_hash"],
            "automation_blocked": True,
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
    """Recover a persisted intent after restart without assuming absence means not completed.

    Positive evidence is evaluated before the local pending fast path because a
    restored stale backup can look pending even when the external effect later
    completed. Without evidence, that same pending state remains provably not
    sent only for the synthetic backup boundary represented by the input.
    """

    intent = get_intent(conn, key)
    if intent is None:
        raise KeyError(f"unknown idempotency key: {key}")
    if intent["state"] == "confirmed":
        return {"status": "already_confirmed", "idempotency_key": key, "safe_to_dispatch": False}

    if external_evidence is not None:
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

    barrier = _dispatch_barrier(conn, key)
    if barrier:
        return {**barrier, "idempotency_key": key, "safe_to_dispatch": False}
    if intent["state"] == "pending" and intent["dispatch_attempts"] == 0:
        return {"status": "not_sent", "idempotency_key": key, "safe_to_dispatch": True}
    return {"status": "blocked_ambiguous", "idempotency_key": key, "safe_to_dispatch": False}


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


def _validated_fixture_operations(fixture: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate every row before import and return a deterministic processing order."""

    records = []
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
        records.append({"index": index, "occurred_at": occurred_at, "payload": normalized})
    records.sort(key=lambda record: (record["occurred_at"], _canonical_json(record["payload"])))
    return records


def import_fixture(conn: sqlite3.Connection, fixture: dict[str, Any], now: str) -> dict[str, Any]:
    """Import deterministic synthetic operations idempotently.

    Validation is two-phase so one malformed row cannot leave a partial import.
    Valid rows are processed in timestamp/canonical-payload order rather than
    trusting file order. Re-running the same fixture does not duplicate
    operations, entries, or conflict records.
    """

    fixture = _validate_fixture(fixture)
    operations = _validated_fixture_operations(fixture)
    apply_migrations(conn, now)
    created_count = 0
    exact_duplicate_count = 0
    conflict_count = 0

    for operation in operations:
        index = operation["index"]
        occurred_at = operation["occurred_at"]
        normalized = operation["payload"]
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

    rebuild_projection(conn)
    return {
        "schema_version": fixture["schema_version"],
        "operation_rows_seen": len(fixture["operations"]),
        "created_count": created_count,
        "exact_duplicate_count": exact_duplicate_count,
        "conflict_count": conn.execute("SELECT COUNT(*) FROM idempotency_conflict").fetchone()[0],
        "operation_intent_count": conn.execute("SELECT COUNT(*) FROM operation_intent").fetchone()[0],
        "ledger_entry_count": conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0],
    }


def rebuild_projection(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Rebuild the mutable operation-type projection from immutable ledger rows."""

    with conn:
        conn.execute("DELETE FROM projection_total")
        conn.execute(
            """
            INSERT INTO projection_total(entry_type, entry_count, total_amount_cents, last_ledger_entry_id)
            SELECT entry_type, COUNT(*), SUM(amount_cents), MAX(ledger_entry_id)
            FROM ledger_entry
            GROUP BY entry_type
            """
        )
    rows = conn.execute(
        """
        SELECT entry_type, entry_count, total_amount_cents, last_ledger_entry_id
        FROM projection_total
        ORDER BY entry_type
        """
    ).fetchall()
    return {
        row["entry_type"]: {
            "entry_count": row["entry_count"],
            "total_amount_cents": row["total_amount_cents"],
            "last_ledger_entry_id": row["last_ledger_entry_id"],
        }
        for row in rows
    }


def _schema_objects(conn: sqlite3.Connection) -> tuple[tuple[str, str, str], ...]:
    rows = conn.execute(
        """
        SELECT type, name, sql
        FROM sqlite_master
        WHERE type IN ('table', 'trigger') AND name NOT LIKE 'sqlite_%'
        ORDER BY type, name
        """
    ).fetchall()
    return tuple((row["type"], row["name"], row["sql"]) for row in rows)


def _expected_schema_objects() -> tuple[tuple[str, str, str], ...]:
    schema_sql = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
    memory_conn = sqlite3.connect(":memory:")
    memory_conn.row_factory = sqlite3.Row
    try:
        memory_conn.executescript(schema_sql)
        return _schema_objects(memory_conn)
    finally:
        memory_conn.close()


def validate_backup_file(path: str | Path) -> dict[str, Any]:
    """Validate a synthetic SQLite backup and return redacted metadata."""

    backup_path = Path(path)
    if not backup_path.exists():
        raise LedgerValidationError("missing_backup", "synthetic ledger backup does not exist")
    try:
        backup_size = backup_path.stat().st_size
    except OSError as exc:
        raise LedgerValidationError("invalid_backup", "synthetic ledger backup metadata cannot be read") from exc
    if not backup_path.is_file() or backup_size == 0:
        raise LedgerValidationError("invalid_backup", "synthetic ledger backup is empty or not a file")

    conn = None
    try:
        conn = connect(backup_path)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise LedgerValidationError("invalid_backup", "synthetic ledger backup failed SQLite integrity_check")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise LedgerValidationError("invalid_backup", "synthetic ledger backup failed SQLite foreign_key_check")
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing_tables = sorted(REQUIRED_LEDGER_TABLES - tables)
        if missing_tables:
            raise LedgerValidationError("invalid_backup", f"synthetic ledger backup is missing table {missing_tables[0]}")
        migration = conn.execute("SELECT 1 FROM schema_migrations WHERE version = 1").fetchone()
        if migration is None:
            raise LedgerValidationError("invalid_backup", "synthetic ledger backup has no schema migration marker")
        if _schema_objects(conn) != _expected_schema_objects():
            raise LedgerValidationError("invalid_backup", "synthetic ledger backup schema does not match the prototype schema")
        inconsistent_entries = conn.execute(
            """
            SELECT COUNT(*)
            FROM ledger_entry
            JOIN operation_intent
              ON operation_intent.operation_intent_id = ledger_entry.operation_intent_id
            WHERE ledger_entry.idempotency_key != operation_intent.idempotency_key
               OR ledger_entry.payload_hash != operation_intent.payload_hash
               OR ledger_entry.entry_type != operation_intent.operation_type
               OR ledger_entry.amount_cents != operation_intent.amount_cents
               OR ledger_entry.currency != operation_intent.currency
               OR ledger_entry.evidence_digest != operation_intent.evidence_digest
               OR operation_intent.state != 'confirmed'
               OR operation_intent.external_transaction_id IS NOT ledger_entry.external_transaction_id
            """
        ).fetchone()[0]
        confirmed_without_entries = conn.execute(
            """
            SELECT COUNT(*)
            FROM operation_intent
            WHERE state = 'confirmed'
              AND NOT EXISTS (
                  SELECT 1
                  FROM ledger_entry
                  WHERE ledger_entry.operation_intent_id = operation_intent.operation_intent_id
              )
            """
        ).fetchone()[0]
        if inconsistent_entries or confirmed_without_entries:
            raise LedgerValidationError("invalid_backup", "synthetic ledger backup rows are internally inconsistent")
        return {
            "schema_version": BACKUP_SCHEMA_VERSION,
            "state_digest": ledger_state_digest(conn),
            "operation_intent_count": conn.execute("SELECT COUNT(*) FROM operation_intent").fetchone()[0],
            "ledger_entry_count": conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0],
        }
    except (OSError, sqlite3.Error) as exc:
        raise LedgerValidationError("invalid_backup", "synthetic ledger backup is not a valid SQLite ledger") from exc
    finally:
        if conn is not None:
            conn.close()


def create_backup(conn: sqlite3.Connection, backup_path: str | Path) -> dict[str, Any]:
    """Create a validated SQLite backup copy of the synthetic ledger."""

    destination = Path(backup_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    temporary_path = Path(temporary_name)
    temporary_path.unlink()
    try:
        backup_conn = sqlite3.connect(str(temporary_path))
        try:
            conn.backup(backup_conn)
        finally:
            backup_conn.close()
        validate_backup_file(temporary_path)
        os.replace(temporary_path, destination)
        return validate_backup_file(destination)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _valid_ledger_file(path: Path) -> bool:
    try:
        if path.stat().st_size == 0 and path.is_file():
            return False
    except FileNotFoundError:
        return False
    try:
        validate_backup_file(path)
        return True
    except LedgerValidationError as exc:
        # A busy database, an I/O error or a different schema cannot prove corruption.
        code = getattr(exc.__cause__, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return False
        raise LedgerValidationError(
            "unavailable_primary", "cannot establish primary integrity, refusing replacement"
        ) from exc


def _record_recovery_holds(
    conn: sqlite3.Connection,
    evidence_inputs: list[dict[str, Any]],
    now: str,
) -> int:
    for evidence in evidence_inputs:
        key = evidence["idempotency_key"]
        ledger_row = conn.execute(
            "SELECT * FROM ledger_entry WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if ledger_row is not None:
            intent = get_intent(conn, key)
            if intent is not None and _ledger_exact_match(ledger_row, intent, evidence):
                continue
            reason = "stale_backup_conflicting_positive_evidence"
        else:
            reason = "stale_backup_missing_positive_evidence"
        with conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO operation_recovery_hold(
                    idempotency_key, reason, evidence_digest, external_transaction_id, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    key,
                    reason,
                    evidence["evidence_digest"],
                    evidence["external_transaction_id"],
                    now,
                ),
            )
    return conn.execute("SELECT COUNT(*) FROM operation_recovery_hold").fetchone()[0]


def restore_ledger_state(
    primary_path: str | Path,
    backup_path: str | Path,
    now: str,
    *,
    newer_evidence: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> dict[str, Any]:
    """Restore a missing or corrupt synthetic primary from a validated backup.

    Positive evidence supplied by the caller is fail-closed input: when the
    restored backup does not contain the corresponding ledger row, a durable
    recovery hold blocks automatic redispatch. The hold does not publish or
    require live evidence; tests pass generated evidence objects explicitly.
    """

    validate_utc_timestamp(now, "restored_at")
    primary = Path(primary_path)
    backup_info = validate_backup_file(backup_path)
    evidence_inputs = [validate_external_evidence(item) for item in (newer_evidence or [])]

    if _valid_ledger_file(primary):
        conn = connect(primary)
        try:
            hold_count = _record_recovery_holds(conn, evidence_inputs, now)
            return {
                "status": "primary_valid_stale_blocked" if hold_count else "primary_valid",
                "primary_state": "valid",
                "automation_blocked": bool(hold_count),
                "backup_state_digest": backup_info["state_digest"],
                "restored_state_digest": ledger_state_digest(conn),
                "recovery_hold_count": hold_count,
            }
        finally:
            conn.close()

    primary_state = "missing" if not primary.exists() else "corrupt"
    primary.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{primary.name}.restore.", suffix=".tmp", dir=primary.parent)
    os.close(fd)
    temporary_path = Path(temporary_name)
    try:
        shutil.copyfile(backup_path, temporary_path)
        os.replace(temporary_path, primary)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()

    conn = connect(primary)
    try:
        validate_backup_file(primary)
        hold_count = _record_recovery_holds(conn, evidence_inputs, now)
        return {
            "status": "restored_stale_blocked" if hold_count else "restored_from_backup",
            "primary_state": primary_state,
            "automation_blocked": bool(hold_count),
            "backup_state_digest": backup_info["state_digest"],
            "restored_state_digest": ledger_state_digest(conn),
            "recovery_hold_count": hold_count,
        }
    finally:
        conn.close()


def ledger_state_digest(conn: sqlite3.Connection) -> str:
    """Digest durable table state in a deterministic order."""

    tables = {}
    for table in (
        "schema_migrations",
        "operation_intent",
        "ledger_entry",
        "idempotency_conflict",
        "projection_total",
        "operation_recovery_hold",
    ):
        order_column = {
            "schema_migrations": "version",
            "operation_intent": "operation_intent_id",
            "ledger_entry": "ledger_entry_id",
            "idempotency_conflict": "idempotency_key",
            "projection_total": "entry_type",
            "operation_recovery_hold": "idempotency_key",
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
            "projection_totals": conn.execute("SELECT COUNT(*) FROM projection_total").fetchone()[0],
            "operation_recovery_holds": conn.execute("SELECT COUNT(*) FROM operation_recovery_hold").fetchone()[0],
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
