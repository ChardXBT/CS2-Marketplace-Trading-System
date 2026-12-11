"""Synthetic offline connector state-machine prototype used only by tests.

The module models lifecycle and reconciliation boundaries with fake connectors,
temporary JSON stores, and a fake UTC clock. It has no production import path,
network client, credential access, or marketplace behavior.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


VALID_STATES = {
    "PENDING",
    "LISTED",
    "ITEM_SENT",
    "ESCROW",
    "SOLD",
    "FAILED",
    "CANCELLED",
    "DISPUTED",
}
TERMINAL_STATES = {"SOLD", "FAILED", "CANCELLED"}
PROTECTED_STATES = {"ITEM_SENT", "ESCROW", "DISPUTED"}
VALID_SOURCES = {
    "AccountAction",
    "MarketplaceObservation",
    "Reconciliation",
    "Manual",
    "History",
}
PROGRESSION = {"PENDING": 0, "LISTED": 1, "ITEM_SENT": 2, "ESCROW": 3, "SOLD": 4}
MAX_JSON_SAFE_INTEGER = 2**53 - 1


class ValidationError(ValueError):
    pass


class UnknownStateError(ValidationError):
    pass


class DuplicateKeyError(ValidationError):
    pass


class StorageWriteError(RuntimeError):
    pass


class CrossProcessLockError(StorageWriteError):
    pass


class CrossProcessLockTimeout(CrossProcessLockError):
    pass


class SimulatedCrash(RuntimeError):
    pass


class ConnectorTimeout(RuntimeError):
    pass


class DroppedResponseError(RuntimeError):
    pass


class MalformedResponse(RuntimeError):
    pass


class RateLimitError(RuntimeError):
    def __init__(self, retry_after_seconds: int):
        super().__init__("synthetic rate limit")
        self.retry_after_seconds = retry_after_seconds


class PartialBatchTransportError(RuntimeError):
    def __init__(self, succeeded_items: list[str]):
        super().__init__("synthetic partial batch transport failure")
        self.succeeded_items = list(succeeded_items)


def _reject_duplicate_object_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate object key: {key}")
        result[key] = value
    return result


def json_loads_fail_closed(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_reject_duplicate_object_keys)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def payload_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _require_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValidationError("time must be timezone-aware UTC")
    return value.astimezone(timezone.utc)


def parse_utc(value: Any) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValidationError("timestamp must be RFC3339 UTC ending in Z")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValidationError("timestamp must be a valid UTC calendar time") from exc
    return parsed.replace(tzinfo=timezone.utc)


def format_utc(value: datetime) -> str:
    return _require_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeClock:
    def __init__(self, now: datetime):
        self._now = _require_utc(now)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: int | float) -> datetime:
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
            raise ValidationError("clock advance must be numeric seconds")
        if seconds < 0:
            raise ValidationError("fake clock cannot move backward")
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


@dataclass
class SaleAttempt:
    key: str
    marketplace: str
    account_id: str
    item_id: str
    state: str
    external_listing_id: str | None = None
    trade_offer_id: str | None = None
    payload_hash: str | None = None
    price_cents: int | None = None
    needs_attention: bool = False
    attention_reason: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    state_entered_at: str | None = None
    evidence: list[dict[str, Any]] = field(default_factory=list)

    REQUIRED_STRING_FIELDS = ("key", "marketplace", "account_id", "item_id", "state")
    OPTIONAL_STRING_FIELDS = (
        "external_listing_id",
        "trade_offer_id",
        "payload_hash",
        "attention_reason",
        "created_at",
        "updated_at",
        "state_entered_at",
    )
    FIELDS = set(REQUIRED_STRING_FIELDS) | set(OPTIONAL_STRING_FIELDS) | {
        "price_cents",
        "needs_attention",
        "evidence",
    }

    @classmethod
    def from_dict(cls, value: Any) -> "SaleAttempt":
        if not isinstance(value, dict):
            raise ValidationError("sale attempt must be an object")
        unknown = set(value) - cls.FIELDS
        missing = set(cls.REQUIRED_STRING_FIELDS) - set(value)
        if unknown or missing:
            raise ValidationError(f"sale attempt fields invalid: unknown={sorted(unknown)} missing={sorted(missing)}")
        for field_name in cls.REQUIRED_STRING_FIELDS:
            if not isinstance(value.get(field_name), str) or not value[field_name]:
                raise ValidationError(f"{field_name} must be a non-empty string")
        if value["state"] not in VALID_STATES:
            raise UnknownStateError(f"unknown sale attempt state: {value['state']}")
        for field_name in cls.OPTIONAL_STRING_FIELDS:
            if field_name in value and value[field_name] is not None and not isinstance(value[field_name], str):
                raise ValidationError(f"{field_name} must be null or a string")
        for field_name in ("created_at", "updated_at", "state_entered_at"):
            if value.get(field_name) is not None:
                parse_utc(value[field_name])
        price_cents = value.get("price_cents")
        if price_cents is not None:
            if not isinstance(price_cents, int) or isinstance(price_cents, bool):
                raise ValidationError("price_cents must be null or an integer")
            if abs(price_cents) > MAX_JSON_SAFE_INTEGER:
                raise ValidationError("price_cents must remain JSON-safe")
        needs_attention = value.get("needs_attention", False)
        if not isinstance(needs_attention, bool):
            raise ValidationError("needs_attention must be boolean")
        evidence = value.get("evidence", [])
        if not isinstance(evidence, list) or any(not isinstance(item, dict) for item in evidence):
            raise ValidationError("evidence must be a list of objects")
        return cls(
            key=value["key"],
            marketplace=value["marketplace"],
            account_id=value["account_id"],
            item_id=value["item_id"],
            state=value["state"],
            external_listing_id=value.get("external_listing_id"),
            trade_offer_id=value.get("trade_offer_id"),
            payload_hash=value.get("payload_hash"),
            price_cents=price_cents,
            needs_attention=needs_attention,
            attention_reason=value.get("attention_reason"),
            created_at=value.get("created_at"),
            updated_at=value.get("updated_at"),
            state_entered_at=value.get("state_entered_at"),
            evidence=copy.deepcopy(evidence),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "marketplace": self.marketplace,
            "account_id": self.account_id,
            "item_id": self.item_id,
            "state": self.state,
            "external_listing_id": self.external_listing_id,
            "trade_offer_id": self.trade_offer_id,
            "payload_hash": self.payload_hash,
            "price_cents": self.price_cents,
            "needs_attention": self.needs_attention,
            "attention_reason": self.attention_reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "state_entered_at": self.state_entered_at,
            "evidence": copy.deepcopy(self.evidence),
        }


class CrossProcessWriteLock:
    """Reentrant exclusive database-file lock for independent offline test processes.

    SQLite file locks are owned by the operating-system process, so a crash or
    os._exit releases the lock even when the lock database file itself remains.
    Locking errors fail closed instead of silently allowing unsynchronized writes.
    """

    def __init__(self, path: Path, timeout_seconds: float = 5.0):
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValidationError("cross-process lock timeout must be positive seconds")
        self.path = Path(path)
        self.timeout_seconds = float(timeout_seconds)
        self._condition = threading.Condition()
        self._owner_thread: int | None = None
        self._depth = 0
        self._connection: sqlite3.Connection | None = None

    def acquire(self) -> None:
        thread_id = threading.get_ident()
        deadline = time.monotonic() + self.timeout_seconds
        with self._condition:
            if self._owner_thread == thread_id and self._depth > 0:
                self._depth += 1
                return
            while self._depth > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CrossProcessLockTimeout("timed out waiting for in-process file-lock owner")
                self._condition.wait(min(remaining, 0.05))

            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection: sqlite3.Connection | None = None
            try:
                connection = sqlite3.connect(
                    self.path,
                    timeout=max(0.001, deadline - time.monotonic()),
                    isolation_level=None,
                )
                connection.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                if connection is not None:
                    connection.close()
                if "locked" in str(exc).lower():
                    raise CrossProcessLockTimeout("timed out waiting for cross-process write lock") from exc
                raise CrossProcessLockError(f"cross-process write lock failed closed: {exc}") from exc
            except sqlite3.Error as exc:
                if connection is not None:
                    connection.close()
                raise CrossProcessLockError(f"cross-process write lock failed closed: {exc}") from exc
            self._connection = connection
            self._owner_thread = thread_id
            self._depth = 1

    def release(self) -> None:
        thread_id = threading.get_ident()
        with self._condition:
            if self._depth == 0 or self._owner_thread != thread_id or self._connection is None:
                raise CrossProcessLockError("cross-process write lock released by a non-owner")
            self._depth -= 1
            if self._depth > 0:
                return
            connection = self._connection
            self._connection = None
            self._owner_thread = None
            try:
                connection.execute("ROLLBACK")
            finally:
                connection.close()
                self._condition.notify_all()

    @contextmanager
    def locked(self):
        self.acquire()
        try:
            yield
        finally:
            self.release()


def _atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise StorageWriteError(str(exc)) from exc


class JsonSaleAttemptStore:
    """Small atomic JSON store for tests; thread-safe inside one test process."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / "sale_attempts.json"
        self.fail_next_write = False
        self._lock = threading.RLock()
        self.process_lock = CrossProcessWriteLock(self.path.with_name(self.path.name + ".lock"))

    def load(self) -> dict[str, SaleAttempt]:
        with self._lock, self.process_lock.locked():
            if not self.path.exists():
                return {}
            value = json_loads_fail_closed(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValidationError("sale attempt store must contain an object")
            rows = {}
            for key, row_value in value.items():
                row = SaleAttempt.from_dict(row_value)
                if row.key != key:
                    raise ValidationError("sale attempt key does not match store key")
                rows[key] = row
            return rows

    def save(self, rows: dict[str, SaleAttempt]) -> None:
        with self._lock, self.process_lock.locked():
            if self.fail_next_write:
                self.fail_next_write = False
                raise StorageWriteError("injected sale attempt store failure")
            payload = {key: row.to_dict() for key, row in sorted(rows.items())}
            _atomic_write_json(self.path, payload)

    def update_row(self, key: str, mutator: Callable[[SaleAttempt], Any]) -> Any:
        with self._lock, self.process_lock.locked():
            rows = self.load()
            if key not in rows:
                raise ValidationError("missing sale attempt row")
            result = mutator(copy.deepcopy(rows[key]))
            next_row = getattr(result, "row", result)
            if not isinstance(next_row, SaleAttempt):
                raise ValidationError("row mutator must return a SaleAttempt or TransitionResult")
            rows[key] = next_row
            self.save(rows)
            return result

    def upsert_row(self, key: str, factory: Callable[[], SaleAttempt]) -> SaleAttempt:
        with self._lock, self.process_lock.locked():
            rows = self.load()
            if key in rows:
                return rows[key]
            row = factory()
            if not isinstance(row, SaleAttempt) or row.key != key:
                raise ValidationError("row factory must return a SaleAttempt for the requested key")
            rows[key] = row
            self.save(rows)
            return row


class IntentStore:
    """Durable write-ahead intent store backed by one atomic JSON file."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / "intents.json"
        self.fail_next_write = False
        self._lock = threading.RLock()
        self.process_lock = CrossProcessWriteLock(self.path.with_name(self.path.name + ".lock"))
        self._key_locks: dict[str, CrossProcessWriteLock] = {}
        self._key_locks_guard = threading.Lock()

    def key_lock(self, key: str):
        if not isinstance(key, str) or not key:
            raise ValidationError("intent key lock requires a non-empty synthetic key")
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        with self._key_locks_guard:
            lock = self._key_locks.get(digest)
            if lock is None:
                lock = CrossProcessWriteLock(self.directory / "intent-locks" / f"{digest}.lock")
                self._key_locks[digest] = lock
        return lock.locked()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        value = json_loads_fail_closed(self.path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValidationError("intent store must contain an object")
        return copy.deepcopy(value)

    def _save(self, intents: dict[str, dict[str, Any]]) -> None:
        if self.fail_next_write:
            self.fail_next_write = False
            raise StorageWriteError("injected intent store failure")
        _atomic_write_json(self.path, intents)

    def record(self, intent: dict[str, Any]) -> None:
        with self._lock, self.process_lock.locked():
            intents = self._load()
            if intent["key"] in intents:
                raise ValidationError("intent already exists")
            stored = copy.deepcopy(intent)
            stored.pop("outcome", None)
            stored["status"] = "RECORDED"
            stored["payload_digest"] = intent_payload_hash(intent)
            stored["conflict"] = None
            stored["response"] = None
            intents[intent["key"]] = stored
            self._save(intents)

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock, self.process_lock.locked():
            return self._load().get(key)

    def mark_status(self, key: str, status: str, **fields: Any) -> None:
        with self._lock, self.process_lock.locked():
            intents = self._load()
            if key not in intents:
                raise ValidationError("missing intent")
            intents[key]["status"] = status
            for field_name, value in fields.items():
                intents[key][field_name] = value
            self._save(intents)

    def mark_conflict(self, key: str, reason: str) -> None:
        with self._lock, self.process_lock.locked():
            intents = self._load()
            if key not in intents:
                raise ValidationError("missing intent")
            intents[key]["conflict"] = reason
            self._save(intents)


def intent_payload_hash(intent: dict[str, Any]) -> str:
    material = {
        "operation": intent.get("operation"),
        "marketplace": intent.get("marketplace"),
        "account_id": intent.get("account_id"),
        "item_id": intent.get("item_id"),
        "price_cents": intent.get("price_cents"),
        "payload": intent.get("payload"),
    }
    return payload_hash(material)


def validate_intent(intent: dict[str, Any]) -> None:
    if not isinstance(intent, dict):
        raise ValidationError("intent must be an object")
    for field_name in ("key", "operation", "marketplace", "account_id", "item_id"):
        if not isinstance(intent.get(field_name), str) or not intent[field_name]:
            raise ValidationError(f"intent {field_name} must be a non-empty synthetic string")
    for field_name in ("key", "marketplace", "account_id", "item_id"):
        if not intent[field_name].startswith("synthetic"):
            raise ValidationError(f"intent {field_name} must use an explicit synthetic identifier")
    price_cents = intent.get("price_cents")
    if price_cents is not None:
        if not isinstance(price_cents, int) or isinstance(price_cents, bool):
            raise ValidationError("intent price_cents must be null or an integer")
        if abs(price_cents) > MAX_JSON_SAFE_INTEGER:
            raise ValidationError("intent price_cents must remain JSON-safe")
    if "payload" not in intent or not isinstance(intent["payload"], dict):
        raise ValidationError("intent payload must be an object")


@dataclass(frozen=True)
class TransitionDecision:
    classification: str
    accepted: bool
    attention: bool
    reason: str


@dataclass
class TransitionResult:
    row: SaleAttempt
    decision: TransitionDecision


def classify_transition(current: str, candidate: str, source: str) -> TransitionDecision:
    if current not in VALID_STATES:
        raise UnknownStateError(f"unknown current state: {current}")
    if candidate not in VALID_STATES:
        raise UnknownStateError(f"unknown candidate state: {candidate}")
    if source not in VALID_SOURCES:
        raise ValidationError(f"unknown transition source: {source}")

    if current in TERMINAL_STATES:
        if candidate == current:
            return TransitionDecision("Ignored", False, False, "terminal_noop")
        return TransitionDecision("Conflict", False, True, "terminal_state_immutable")

    if candidate == current:
        return TransitionDecision("Ignored", False, False, "same_state_noop")

    if candidate == "ITEM_SENT" and source != "AccountAction":
        return TransitionDecision("Ignored", False, False, "source_cannot_claim_local_send")

    if current == "DISPUTED":
        if candidate in TERMINAL_STATES:
            return TransitionDecision("Recovered", True, False, "dispute_resolved_to_terminal")
        return TransitionDecision("Conflict", False, True, "dispute_requires_terminal_resolution")

    if candidate in {"FAILED", "CANCELLED", "DISPUTED"}:
        return TransitionDecision("Advanced", True, candidate == "DISPUTED", "explicit_nonterminal_branch")

    if current in PROGRESSION and candidate in PROGRESSION:
        current_rank = PROGRESSION[current]
        candidate_rank = PROGRESSION[candidate]
        if candidate_rank < current_rank:
            return TransitionDecision("Ignored", False, False, "backward_observation")
        distance = candidate_rank - current_rank
        if distance == 1:
            return TransitionDecision("Advanced", True, False, "next_forward_state")
        if distance > 1:
            return TransitionDecision("Recovered", True, False, "missed_intermediate_evidence")

    return TransitionDecision("Conflict", False, True, "unclassified_transition")


def apply_transition(
    row: SaleAttempt,
    candidate: str,
    source: str,
    clock: FakeClock,
    evidence_details: dict[str, Any] | None = None,
) -> TransitionResult:
    decision = classify_transition(row.state, candidate, source)
    next_row = copy.deepcopy(row)
    if decision.accepted:
        now = format_utc(clock.now())
        next_row.state = candidate
        next_row.state_entered_at = now
        next_row.updated_at = now
        if decision.attention:
            next_row.needs_attention = True
            next_row.attention_reason = decision.reason
        evidence = {
            "source": source,
            "candidate": candidate,
            "classification": decision.classification,
            "reason": decision.reason,
            "observed_at": now,
        }
        if source == "AccountAction":
            evidence["causal_timestamp"] = now
        if evidence_details:
            evidence.update(copy.deepcopy(evidence_details))
        next_row.evidence.append(evidence)
    elif decision.attention:
        next_row.needs_attention = True
        next_row.attention_reason = decision.reason
        next_row.updated_at = format_utc(clock.now())
    return TransitionResult(next_row, decision)


def reconcile_identity(row: SaleAttempt, observation: dict[str, Any]) -> SaleAttempt:
    next_row = copy.deepcopy(row)
    conflicts = []

    for field_name in ("marketplace", "account_id", "item_id"):
        observed = observation.get(field_name)
        if observed is not None and observed != getattr(next_row, field_name):
            conflicts.append(field_name)

    for field_name in ("external_listing_id", "trade_offer_id", "payload_hash"):
        observed = observation.get(field_name)
        if observed is None:
            continue
        current = getattr(next_row, field_name)
        if current is None:
            setattr(next_row, field_name, observed)
        elif current != observed:
            conflicts.append(field_name)

    observed_price = observation.get("price_cents")
    if observed_price is not None and next_row.price_cents is not None and observed_price != next_row.price_cents:
        conflicts.append("price_cents")

    if conflicts:
        next_row.needs_attention = True
        reason = "identity_conflict:" + ",".join(sorted(set(conflicts)))
        next_row.attention_reason = reason
    return next_row


def automation_blocked(row: SaleAttempt) -> bool:
    return row.needs_attention or row.state in PROTECTED_STATES


@dataclass
class AbsenceReconciliationResult:
    rows: dict[str, SaleAttempt]
    preserved_uncertain: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)


def reconcile_absence(
    rows: dict[str, SaleAttempt], snapshot: dict[str, Any], clock: FakeClock
) -> AbsenceReconciliationResult:
    result = AbsenceReconciliationResult(rows=copy.deepcopy(rows))
    observed = set(snapshot.get("observed_external_listing_ids") or [])
    complete = snapshot.get("complete") is True

    coverage_start = snapshot.get("coverage_started_at")
    coverage_end = snapshot.get("coverage_completed_at")
    coverage_interval = None
    if coverage_start is not None and coverage_end is not None:
        coverage_interval = (parse_utc(coverage_start), parse_utc(coverage_end))
    else:
        complete = False

    for key, row in sorted(result.rows.items()):
        if row.external_listing_id is not None and row.external_listing_id in observed:
            continue
        if row.external_listing_id is None:
            result.preserved_uncertain.append(key)
            result.reasons[key] = "missing_external_identity"
            continue
        if not complete:
            result.preserved_uncertain.append(key)
            result.reasons[key] = "incomplete_snapshot"
            continue
        if coverage_interval is None:
            result.preserved_uncertain.append(key)
            result.reasons[key] = "missing_coverage_interval"
            continue
        if row.updated_at is not None and parse_utc(row.updated_at) > coverage_interval[1]:
            result.preserved_uncertain.append(key)
            result.reasons[key] = "coverage_finished_before_row_version"
            continue
        if automation_blocked(row):
            result.protected.append(key)
            result.reasons[key] = "protected_in_flight_or_attention"
            continue
        if row.state != "LISTED":
            result.preserved_uncertain.append(key)
            result.reasons[key] = "not_a_passive_listed_row"
            continue
        transition = apply_transition(
            row,
            "CANCELLED",
            "Reconciliation",
            clock,
            {
                "snapshot_complete": True,
                "coverage_started_at": coverage_start,
                "coverage_completed_at": coverage_end,
                "absence_evidence": True,
            },
        )
        result.rows[key] = transition.row
        result.cancelled.append(key)
        result.reasons[key] = "complete_authoritative_absence"
    return result


@dataclass
class HistoryIngestionResult:
    rows: dict[str, SaleAttempt]
    created_count: int
    duplicate_count: int
    conflict_count: int
    money_fact_count: int
    quarantined: list[dict[str, Any]] = field(default_factory=list)


def _history_key(event: dict[str, Any]) -> str:
    return "synthetic-recovered-" + hashlib.sha256(event["external_trade_id"].encode("utf-8")).hexdigest()[:16]


def _history_events_in_row(row: SaleAttempt) -> set[str]:
    ids = set()
    for evidence in row.evidence:
        if evidence.get("source") == "History" and evidence.get("external_trade_id"):
            ids.add(evidence["external_trade_id"])
    return ids


def ingest_history(
    rows: dict[str, SaleAttempt], events: list[dict[str, Any]], clock: FakeClock
) -> HistoryIngestionResult:
    next_rows = copy.deepcopy(rows)
    created_count = 0
    duplicate_count = 0
    conflict_count = 0
    quarantined = []
    seen: dict[str, str] = {}
    accepted_ids = set()
    for row in next_rows.values():
        accepted_ids.update(_history_events_in_row(row))

    for event in events:
        required = ("history_id", "external_trade_id", "marketplace", "account_id", "item_id", "amount_cents", "completed_at")
        if any(field_name not in event for field_name in required):
            conflict_count += 1
            quarantined.append(copy.deepcopy(event))
            continue
        external_id = event["external_trade_id"]
        canonical = canonical_json(event)
        parse_utc(event["completed_at"])
        if external_id in seen:
            if seen[external_id] == canonical:
                duplicate_count += 1
            else:
                conflict_count += 1
                quarantined.append(copy.deepcopy(event))
            continue
        if external_id in accepted_ids:
            existing_canonical_match = True
            for row in next_rows.values():
                for evidence in row.evidence:
                    if evidence.get("external_trade_id") == external_id and evidence.get("canonical_event") != canonical:
                        existing_canonical_match = False
            if existing_canonical_match:
                duplicate_count += 1
                seen[external_id] = canonical
            else:
                conflict_count += 1
                quarantined.append(copy.deepcopy(event))
            continue

        seen[external_id] = canonical
        accepted_ids.add(external_id)
        key = _history_key(event)
        if key not in next_rows:
            now = format_utc(clock.now())
            row = SaleAttempt(
                key=key,
                marketplace=event["marketplace"],
                account_id=event["account_id"],
                item_id=event["item_id"],
                state="SOLD",
                trade_offer_id=None,
                price_cents=event["amount_cents"],
                created_at=now,
                updated_at=event["completed_at"],
                state_entered_at=event["completed_at"],
                evidence=[
                    {
                        "source": "History",
                        "causality": "external_history",
                        "classification": "Recovered",
                        "history_id": event["history_id"],
                        "external_trade_id": external_id,
                        "canonical_event": canonical,
                        "observed_at": event["completed_at"],
                    }
                ],
            )
            next_rows[key] = row
            created_count += 1
        else:
            row = next_rows[key]
            transition = apply_transition(row, "SOLD", "History", clock)
            next_rows[key] = transition.row

    return HistoryIngestionResult(
        rows=next_rows,
        created_count=created_count,
        duplicate_count=duplicate_count,
        conflict_count=conflict_count,
        money_fact_count=len(accepted_ids),
        quarantined=quarantined,
    )


_SENSITIVE_KEY_PARTS = (
    "secret",
    "token",
    "cookie",
    "authorization",
    "password",
    "session",
    "api_key",
)
_SENSITIVE_EXACT_KEYS = {
    "account_id",
    "item_id",
    "external_listing_id",
    "external_trade_id",
    "trade_offer_id",
    "price",
    "price_cents",
    "amount",
    "amount_cents",
    "fee",
    "fee_cents",
    "strategy_note",
}


def _redaction_digest(value: Any) -> str:
    return "redacted-sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE_EXACT_KEYS or any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_evidence(value: Any, key: str = "") -> Any:
    if key and _sensitive_key(key):
        return _redaction_digest(value)
    if isinstance(value, dict):
        return {str(child_key): redact_evidence(child_value, str(child_key)) for child_key, child_value in value.items()}
    if isinstance(value, list):
        return [redact_evidence(item, key) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                embedded = json_loads_fail_closed(value)
            except (json.JSONDecodeError, DuplicateKeyError):
                embedded = None
            if embedded is not None:
                return canonical_json(redact_evidence(embedded))
        if "SYNTHETIC_SECRET" in value or "SYNTHETIC_SESSION" in value or value.startswith("Bearer "):
            return _redaction_digest(value)
    return copy.deepcopy(value)


class FakeConnector:
    """Scripted fake connector; every remote object and identifier is synthetic."""

    def __init__(self):
        self.mutation_count = 0
        self.batch_mutation_count = 0
        self.calls: list[dict[str, Any]] = []
        self.remote_listings: dict[str, dict[str, Any]] = {}
        self._next_listing = 1

    def _accept_listing(self, intent: dict[str, Any]) -> str:
        external_id = f"synthetic-external-write-{self._next_listing}"
        self._next_listing += 1
        self.remote_listings[external_id] = {
            "external_listing_id": external_id,
            "marketplace": intent["marketplace"],
            "account_id": intent["account_id"],
            "item_id": intent["item_id"],
            "price_cents": intent.get("price_cents"),
            "payload": copy.deepcopy(intent["payload"]),
        }
        return external_id

    def _record_mutation(self) -> None:
        self.mutation_count += 1

    def create_listing(self, intent: dict[str, Any], outcome: str) -> dict[str, Any]:
        self._record_mutation()
        self.calls.append(copy.deepcopy(intent))
        accepted = outcome in {
            "success",
            "timeout_after_accept",
            "drop_response_after_accept",
            "malformed_after_accept",
            "non_json_after_accept",
        }
        external_id = self._accept_listing(intent) if accepted else None
        if outcome == "success":
            return {"external_listing_id": external_id}
        if outcome in {"timeout_after_accept", "timeout_no_accept"}:
            raise ConnectorTimeout("synthetic timeout")
        if outcome == "drop_response_after_accept":
            raise DroppedResponseError("synthetic dropped response")
        if outcome in {"malformed_after_accept", "malformed_no_accept"}:
            return {"raw_shape": "synthetic-non-json-response"}
        if outcome in {"non_json_after_accept", "non_json_no_accept"}:
            return "synthetic-non-json-response"  # type: ignore[return-value]
        if outcome == "rate_limited":
            raise RateLimitError(int(intent.get("rate_limit_retry_after_seconds", 60)))
        raise ValidationError(f"unknown fake connector outcome: {outcome}")

    def create_batch(self, items: list[str], succeeded_items: list[str]) -> list[str]:
        self.batch_mutation_count += 1
        for item in succeeded_items:
            external_id = f"synthetic-batch-external-{self._next_listing}"
            self._next_listing += 1
            self.remote_listings[external_id] = {
                "external_listing_id": external_id,
                "marketplace": "synthetic-marketplace",
                "account_id": "synthetic-account-001",
                "item_id": item,
                "price_cents": 1000,
                "payload": {"item_id": item, "synthetic_fixture": True},
            }
        raise PartialBatchTransportError(succeeded_items)

    def find_listing_for_intent(self, intent: dict[str, Any]) -> dict[str, Any] | None:
        for listing in self.remote_listings.values():
            if (
                listing["marketplace"] == intent["marketplace"]
                and listing["account_id"] == intent["account_id"]
                and listing["item_id"] == intent["item_id"]
                and listing["price_cents"] == intent.get("price_cents")
            ):
                return copy.deepcopy(listing)
        return None


class DurableFakeConnector(FakeConnector):
    """Fake connector with synthetic remote state durable across test processes.

    Batch creation is intentionally unsupported here: the durable connector has no
    atomic multi-item write-ahead model, so a batch caller must fail closed before
    any synthetic mutation instead of mistaking process-local state for durable
    marketplace evidence.
    """

    STATE_FIELDS = {"mutation_count", "next_listing", "remote_listings"}
    LISTING_FIELDS = {
        "external_listing_id",
        "marketplace",
        "account_id",
        "item_id",
        "price_cents",
        "payload",
    }

    def __init__(self, directory: Path):
        super().__init__()
        self.directory = Path(directory)
        self.path = self.directory / "remote_state.json"
        self.process_lock = CrossProcessWriteLock(self.path.with_name(self.path.name + ".lock"))

    def _empty_state(self) -> dict[str, Any]:
        return {"mutation_count": 0, "next_listing": 1, "remote_listings": {}}

    @staticmethod
    def _require_json_integer(value: Any, field_name: str, minimum: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationError(f"durable fake connector {field_name} must be an integer")
        if value < minimum or value > MAX_JSON_SAFE_INTEGER:
            raise ValidationError(
                f"durable fake connector {field_name} must stay between {minimum} and JSON-safe maximum"
            )
        return value

    @classmethod
    def _validate_listing_row(cls, key: Any, row: Any) -> None:
        if not isinstance(key, str) or not key:
            raise ValidationError("durable fake connector listing key must be a non-empty string")
        if not isinstance(row, dict):
            raise ValidationError("durable fake connector listing row must be an object")
        unknown = set(row) - cls.LISTING_FIELDS
        missing = cls.LISTING_FIELDS - set(row)
        if unknown or missing:
            raise ValidationError(
                f"durable fake connector listing fields invalid: unknown={sorted(unknown)} missing={sorted(missing)}"
            )
        if row["external_listing_id"] != key:
            raise ValidationError("durable fake connector listing key does not match external listing id")
        for field_name in ("external_listing_id", "marketplace", "account_id", "item_id"):
            if not isinstance(row[field_name], str) or not row[field_name]:
                raise ValidationError(f"durable fake connector listing {field_name} must be a non-empty string")
        cls._require_json_integer(row["price_cents"], "listing price_cents", 1)
        if not isinstance(row["payload"], dict):
            raise ValidationError("durable fake connector listing payload must be an object")

    def _validate_state(self, state: Any) -> None:
        if not isinstance(state, dict):
            raise ValidationError("durable fake connector state must be an object")
        unknown = set(state) - self.STATE_FIELDS
        missing = self.STATE_FIELDS - set(state)
        if unknown or missing:
            raise ValidationError(
                f"durable fake connector state fields invalid: unknown={sorted(unknown)} missing={sorted(missing)}"
            )
        self._require_json_integer(state["mutation_count"], "mutation_count", 0)
        self._require_json_integer(state["next_listing"], "next_listing", 1)
        if not isinstance(state["remote_listings"], dict):
            raise ValidationError("durable fake connector listings must be an object")
        for key, row in state["remote_listings"].items():
            self._validate_listing_row(key, row)
            prefix = "synthetic-external-write-"
            suffix = key.removeprefix(prefix)
            if key.startswith(prefix) and suffix.isascii() and suffix.isdigit():
                if len(suffix) > len(str(MAX_JSON_SAFE_INTEGER)) or int(suffix) >= state["next_listing"]:
                    raise ValidationError("next_listing must exceed all allocated numeric listing IDs")

    def _load_state(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty_state()
        state = json_loads_fail_closed(self.path.read_text(encoding="utf-8"))
        self._validate_state(state)
        return copy.deepcopy(state)

    def _save_state(self, state: dict[str, Any]) -> None:
        self._validate_state(state)
        _atomic_write_json(self.path, state)

    def _record_mutation(self) -> None:
        with self.process_lock.locked():
            state = self._load_state()
            state["mutation_count"] += 1
            self._save_state(state)
        super()._record_mutation()

    def _accept_listing(self, intent: dict[str, Any]) -> str:
        with self.process_lock.locked():
            state = self._load_state()
            external_id = f"synthetic-external-write-{state['next_listing']}"
            state["next_listing"] += 1
            state["remote_listings"][external_id] = {
                "external_listing_id": external_id,
                "marketplace": intent["marketplace"],
                "account_id": intent["account_id"],
                "item_id": intent["item_id"],
                "price_cents": intent.get("price_cents"),
                "payload": copy.deepcopy(intent["payload"]),
            }
            self._save_state(state)
        return external_id

    def create_batch(self, items: list[str], succeeded_items: list[str]) -> list[str]:
        raise ValidationError("durable fake connector does not support batch creation")

    def find_listing_for_intent(self, intent: dict[str, Any]) -> dict[str, Any] | None:
        with self.process_lock.locked():
            listings = self._load_state()["remote_listings"]
        for listing in listings.values():
            if (
                listing["marketplace"] == intent["marketplace"]
                and listing["account_id"] == intent["account_id"]
                and listing["item_id"] == intent["item_id"]
                and listing["price_cents"] == intent.get("price_cents")
            ):
                return copy.deepcopy(listing)
        return None

    def total_mutation_count(self) -> int:
        with self.process_lock.locked():
            return self._load_state()["mutation_count"]


def load_validated_durable_connector_state(connector: DurableFakeConnector) -> dict[str, Any]:
    """Load durable connector state under its cross-process lock with schema validation."""
    if not isinstance(connector, DurableFakeConnector):
        raise ValidationError("durable connector state loader requires a DurableFakeConnector")
    with connector.process_lock.locked():
        return connector._load_state()


@dataclass
class MutationOutcome:
    status: str
    retry_after_seconds: int = 0
    reason: str = ""


@dataclass
class RecoveryOutcome:
    status: str
    winner: bool
    row: SaleAttempt | None = None
    reason: str = ""


class WriteAheadExecutor:
    """Offline executor modeling write-ahead intent and crash recovery."""

    def __init__(
        self,
        intent_store: IntentStore,
        state_store: JsonSaleAttemptStore,
        connector: FakeConnector,
        clock: FakeClock,
    ):
        self.intent_store = intent_store
        self.state_store = state_store
        self.connector = connector
        self.clock = clock
        self.rate_limited_until: datetime | None = None

    def execute(self, intent: dict[str, Any], crash_at: str | None = None) -> MutationOutcome:
        validate_intent(intent)
        with self.intent_store.key_lock(intent["key"]):
            return self._execute_with_key_lock(intent, crash_at)

    def _execute_with_key_lock(self, intent: dict[str, Any], crash_at: str | None = None) -> MutationOutcome:
        validate_intent(intent)
        now = self.clock.now()
        existing = self.intent_store.get(intent["key"])
        rate_limited_until = self.rate_limited_until
        if rate_limited_until is None and existing is not None and existing.get("rate_limited_until"):
            rate_limited_until = parse_utc(existing["rate_limited_until"])
        if rate_limited_until is not None and now < rate_limited_until:
            return MutationOutcome("rate_limit_blocked", reason="inside_explicit_retry_window")

        digest = intent_payload_hash(intent)
        if existing is not None:
            if existing.get("payload_digest") != digest:
                self.intent_store.mark_conflict(intent["key"], "payload_hash_mismatch")
                return MutationOutcome("conflict", reason="payload_hash_mismatch")
            if existing.get("status") == "COMPLETED":
                return MutationOutcome("duplicate_exact", reason="same_idempotency_key_and_hash")
            if existing.get("status") == "RECORDED":
                return MutationOutcome("retry_requires_proof", reason="not_dispatched_requires_proof")
            if existing.get("status") == "RATE_LIMITED" and self.rate_limited_until is not None and now < self.rate_limited_until:
                return MutationOutcome("rate_limit_blocked", reason="inside_explicit_retry_window")
            return MutationOutcome("manual_recovery_required", reason=existing.get("status", "unknown_intent_status"))

        try:
            self.intent_store.record(intent)
        except StorageWriteError:
            return MutationOutcome("intent_persist_failed", reason="write_ahead_intent_not_durable")

        if crash_at == "before_dispatch":
            raise SimulatedCrash("synthetic crash before dispatch")

        return self._dispatch_recorded_intent(intent, crash_at)

    def _dispatch_recorded_intent(self, intent: dict[str, Any], crash_at: str | None = None) -> MutationOutcome:
        self.intent_store.mark_status(intent["key"], "DISPATCHED")
        try:
            response = self.connector.create_listing(intent, intent.get("outcome", "success"))
        except DroppedResponseError:
            if crash_at == "after_dispatch_before_response":
                raise SimulatedCrash("synthetic crash after dispatch before response")
            self.intent_store.mark_status(intent["key"], "AMBIGUOUS", ambiguity="dropped_response")
            return MutationOutcome("ambiguous", reason="dropped_response")
        except ConnectorTimeout:
            if crash_at == "after_dispatch_before_response":
                raise SimulatedCrash("synthetic crash after dispatch before response")
            self.intent_store.mark_status(intent["key"], "AMBIGUOUS", ambiguity="timeout")
            return MutationOutcome("ambiguous", reason="timeout")
        except RateLimitError as exc:
            self.rate_limited_until = self.clock.now() + timedelta(seconds=exc.retry_after_seconds)
            self.intent_store.mark_status(
                intent["key"],
                "RATE_LIMITED",
                retry_after_seconds=exc.retry_after_seconds,
                rate_limited_until=format_utc(self.rate_limited_until),
            )
            return MutationOutcome("rate_limited", retry_after_seconds=exc.retry_after_seconds, reason="explicit_rate_limit")

        if crash_at == "after_response_before_outcome_commit":
            raise SimulatedCrash("synthetic crash after response before outcome commit")

        external_id = response.get("external_listing_id") if isinstance(response, dict) else None
        if not isinstance(external_id, str) or not external_id:
            self.intent_store.mark_status(intent["key"], "AMBIGUOUS", ambiguity="malformed_response")
            return MutationOutcome("ambiguous", reason="malformed_response")

        self.intent_store.mark_status(intent["key"], "RESPONSE_RECEIVED", response=copy.deepcopy(response))
        if crash_at == "after_response_before_state_commit":
            raise SimulatedCrash("synthetic crash after response before state commit")

        self._write_listing_row(intent, external_id)
        self.intent_store.mark_status(intent["key"], "COMPLETED")
        return MutationOutcome("completed")

    def _write_listing_row(self, intent: dict[str, Any], external_id: str) -> SaleAttempt:
        key = "synthetic-attempt-for-" + intent["key"]

        def build_row() -> SaleAttempt:
            now = format_utc(self.clock.now())
            return SaleAttempt(
                key=key,
                marketplace=intent["marketplace"],
                account_id=intent["account_id"],
                item_id=intent["item_id"],
                state="LISTED",
                external_listing_id=external_id,
                payload_hash=intent_payload_hash(intent),
                price_cents=intent.get("price_cents"),
                created_at=now,
                updated_at=now,
                state_entered_at=now,
                evidence=[
                    {
                        "source": "AccountAction",
                        "operation": intent["operation"],
                        "classification": "Advanced",
                        "observed_at": now,
                        "causal_timestamp": now,
                    }
                ],
            )

        return self.state_store.upsert_row(key, build_row)

    def diagnose_intent(self, key: str, complete_snapshot: bool) -> str:
        intent = self.intent_store.get(key)
        if intent is None:
            raise ValidationError("missing intent")
        if intent["status"] == "RECORDED":
            return "not_dispatched_requires_proof"
        if intent["status"] in {"DISPATCHED", "AMBIGUOUS"}:
            return "ambiguous_not_confirmed" if complete_snapshot else "ambiguous_snapshot_incomplete"
        if intent["status"] == "RESPONSE_RECEIVED":
            return "response_received_needs_state_recovery"
        if intent["status"] == "COMPLETED":
            return "completed"
        return "manual_review_required"

    def recover_write_ahead_intent(self, key: str, complete_snapshot: bool) -> RecoveryOutcome:
        with self.intent_store.key_lock(key):
            return self._recover_write_ahead_intent_with_key_lock(key, complete_snapshot)

    def _recover_write_ahead_intent_with_key_lock(self, key: str, complete_snapshot: bool) -> RecoveryOutcome:
        intent = self.intent_store.get(key)
        if intent is None:
            raise ValidationError("missing intent")
        status = intent.get("status")
        row_key = "synthetic-attempt-for-" + key
        if status == "COMPLETED":
            row = self.state_store.load().get(row_key)
            if row is None:
                raise ValidationError("completed intent is missing its committed state row")
            return RecoveryOutcome("already_completed", winner=False, row=row, reason="already_completed")
        if intent.get("payload_digest") != intent_payload_hash(intent):
            self.intent_store.mark_conflict(key, "payload_hash_mismatch")
            return RecoveryOutcome("manual_recovery_required", winner=False, reason="payload_hash_mismatch")

        if status == "RESPONSE_RECEIVED":
            row = self._recover_response_received_with_key_lock(key)
            return RecoveryOutcome("recovered", winner=True, row=row, reason="durable_response_replayed")

        if status in {"DISPATCHED", "AMBIGUOUS"}:
            if self.connector.find_listing_for_intent(intent) is None:
                return RecoveryOutcome("not_proven", winner=False, reason="authoritative_observation_absent")
            row = self._reconcile_dispatched_intent_with_key_lock(key)
            return RecoveryOutcome("recovered", winner=True, row=row, reason="authoritative_observation")

        if status == "RECORDED":
            listing = self.connector.find_listing_for_intent(intent)
            if listing is not None:
                row = self._write_listing_row(intent, listing["external_listing_id"])
                self.intent_store.mark_status(key, "COMPLETED", recovered_from="authoritative_observation")
                return RecoveryOutcome("recovered", winner=True, row=row, reason="authoritative_observation")
            if not complete_snapshot:
                return RecoveryOutcome("not_proven", winner=False, reason="complete_snapshot_required")
            mutation = self._dispatch_recorded_intent(intent)
            if mutation.status != "completed":
                return RecoveryOutcome(
                    "manual_recovery_required",
                    winner=False,
                    reason=mutation.reason or mutation.status,
                )
            row = self.state_store.load().get(row_key)
            if row is None:
                raise ValidationError("completed recovery dispatch is missing its committed state row")
            return RecoveryOutcome("recovered", winner=True, row=row, reason="proved_absent_and_dispatched")

        return RecoveryOutcome("manual_recovery_required", winner=False, reason=status or "unknown_intent_status")

    def recover_response_received(self, key: str) -> SaleAttempt:
        with self.intent_store.key_lock(key):
            return self._recover_response_received_with_key_lock(key)

    def _recover_response_received_with_key_lock(self, key: str) -> SaleAttempt:
        intent = self.intent_store.get(key)
        if intent is None:
            raise ValidationError("missing intent")
        if intent["status"] not in {"RESPONSE_RECEIVED", "COMPLETED"}:
            raise ValidationError("intent has no durable successful response")
        response = intent.get("response")
        if not isinstance(response, dict) or not isinstance(response.get("external_listing_id"), str):
            raise ValidationError("durable response is malformed")
        row = self._write_listing_row(intent, response["external_listing_id"])
        if intent["status"] != "COMPLETED":
            self.intent_store.mark_status(key, "COMPLETED")
        return row

    def reconcile_dispatched_intent(self, key: str) -> SaleAttempt:
        with self.intent_store.key_lock(key):
            return self._reconcile_dispatched_intent_with_key_lock(key)

    def _reconcile_dispatched_intent_with_key_lock(self, key: str) -> SaleAttempt:
        intent = self.intent_store.get(key)
        if intent is None:
            raise ValidationError("missing intent")
        if intent["status"] not in {"DISPATCHED", "AMBIGUOUS"}:
            raise ValidationError("only dispatched or ambiguous intents need observation recovery")
        listing = self.connector.find_listing_for_intent(intent)
        if listing is None:
            raise ValidationError("no authoritative external object in fake observation")
        row = self._write_listing_row(intent, listing["external_listing_id"])
        self.intent_store.mark_status(key, "COMPLETED", recovered_from="authoritative_observation")
        return row


@dataclass
class BatchResult:
    reconciled_items: list[str]
    unresolved_items: list[str]
    blind_retry_permitted: bool


def execute_partial_batch_fixture(
    connector: FakeConnector,
    state_store: JsonSaleAttemptStore,
    clock: FakeClock,
    batch_key: str,
    items: list[str],
    succeeded_before_transport_error: list[str],
) -> BatchResult:
    try:
        connector.create_batch(items, succeeded_before_transport_error)
    except PartialBatchTransportError as exc:
        with state_store.process_lock.locked():
            rows = state_store.load()
            now = format_utc(clock.now())
            for index, item in enumerate(exc.succeeded_items):
                key = f"{batch_key}-row-{index}"
                existing = rows.get(key)
                if existing is not None:
                    partial_batch_row = any(evidence.get("partial_batch") is True for evidence in existing.evidence)
                    if not partial_batch_row or existing.item_id != item:
                        raise ValidationError(f"conflicting partial batch recovery row: {key}")
                    continue
                rows[key] = SaleAttempt(
                    key=key,
                    marketplace="synthetic-marketplace",
                    account_id="synthetic-account-001",
                    item_id=item,
                    state="LISTED",
                    created_at=now,
                    updated_at=now,
                    state_entered_at=now,
                    evidence=[
                        {
                            "source": "Reconciliation",
                            "classification": "Recovered",
                            "partial_batch": True,
                            "observed_at": now,
                        }
                    ],
                )
            state_store.save(rows)
        unresolved = [item for item in items if item not in set(exc.succeeded_items)]
        return BatchResult(
            reconciled_items=list(exc.succeeded_items),
            unresolved_items=unresolved,
            blind_retry_permitted=False,
        )
    raise ValidationError("fake batch did not exercise the partial-failure fixture")


def matrix_command_summary(fixture_dir: Path) -> dict[str, Any]:
    """Build the deterministic offline summary printed by this test harness CLI."""

    fixture_dir = Path(fixture_dir)
    fixture_files = sorted(fixture_dir.glob("*.json"))
    fixtures = {path.name: json_loads_fail_closed(path.read_text(encoding="utf-8")) for path in fixture_files}
    states = fixtures["states.json"]
    classifications: dict[str, int] = {}
    triples = [
        (current, candidate, source)
        for current in states["valid_states"]
        for candidate in states["valid_states"]
        for source in states["sources"]
    ]
    for current, candidate, source in triples:
        decision = classify_transition(current, candidate, source)
        classifications[decision.classification] = classifications.get(decision.classification, 0) + 1

    redaction_fixture = fixtures["redaction_evidence.json"]
    redacted = json.dumps(redact_evidence(redaction_fixture["raw_evidence"]), sort_keys=True)
    redaction_verified = all(literal not in redacted for literal in redaction_fixture["sensitive_literals"])
    if not redaction_verified:
        raise ValidationError("redaction fixture leaked a synthetic sensitive literal")

    return {
        "schema_version": "connector-state-machine-matrix-result/1",
        "classification_counts": dict(sorted(classifications.items())),
        "fixture_files": len(fixture_files),
        "redaction_verified": redaction_verified,
        "required_cases": len(fixtures["transition_cases.json"]["required_cases"]),
        "result": "ok",
        "transition_triples": len(triples),
        "valid_states": len(states["valid_states"]),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run the offline connector state-machine fixture summary.")
    parser.add_argument(
        "fixture_dir",
        nargs="?",
        default=Path(__file__).parent / "fixtures" / "connector_state_machine",
        type=Path,
    )
    args = parser.parse_args(argv)
    print(json.dumps(matrix_command_summary(args.fixture_dir), sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
