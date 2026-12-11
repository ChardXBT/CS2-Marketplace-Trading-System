"""Durable, provider-neutral intent reconciliation for external mutations."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import StrEnum
import hashlib
import json
from datetime import datetime
from typing import Any


class OperationState(StrEnum):
    PLANNED = "planned"
    SUBMITTED = "submitted"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    BLOCKED = "blocked"


@dataclass
class OperationRecord:
    operation_id: str
    provider: str
    account_id: str
    action: str
    request_fingerprint: str
    item_identity: str
    identity_observed_at: str
    pricing_observed_at: str
    fee_schedule: str
    expected_direction: str
    reconciliation_deadline: str
    dry_run: bool
    state: OperationState = OperationState.PLANNED
    provider_operation_id: str | None = None
    response_class: str | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        evidence = (
            self.operation_id, self.provider, self.account_id, self.action, self.item_identity,
            self.fee_schedule, self.request_fingerprint,
        )
        if any(not isinstance(value, str) or not value.strip() for value in evidence):
            raise ValueError("operation identity and evidence are required")
        if not isinstance(self.dry_run, bool):
            raise ValueError("dry_run must be a boolean")
        if self.expected_direction not in ("increase", "decrease", "hold", "observe"):
            raise ValueError("invalid expected direction")
        deadline = _parse_timestamp(self.reconciliation_deadline)
        for observed_at in (self.identity_observed_at, self.pricing_observed_at):
            if _parse_timestamp(observed_at) > deadline:
                raise ValueError("observation follows reconciliation deadline")

    def intent_key(self) -> tuple:
        return (
            self.operation_id, self.provider, self.account_id, self.action, self.request_fingerprint,
            self.item_identity, self.identity_observed_at, self.pricing_observed_at, self.fee_schedule,
            self.expected_direction, self.reconciliation_deadline, self.dry_run,
        )


class OperationLedger:
    def __init__(self, records: dict[str, OperationRecord] | None = None) -> None:
        self.records = records or {}

    def begin(
        self,
        *,
        operation_id: str,
        provider: str,
        account_id: str,
        action: str,
        request: dict[str, Any],
        item_identity: str,
        identity_observed_at: str,
        pricing_observed_at: str,
        fee_schedule: str,
        expected_direction: str,
        reconciliation_deadline: str,
        dry_run: bool,
    ) -> OperationRecord:
        if not isinstance(request, dict):
            raise ValueError("operation request must be an object")
        record = OperationRecord(
            operation_id, provider, account_id, action, _fingerprint(request), item_identity,
            identity_observed_at, pricing_observed_at, fee_schedule, expected_direction,
            reconciliation_deadline, dry_run,
        )
        if operation_id in self.records:
            existing = self.records[operation_id]
            # Mutable response fields may have changed since the first call.
            if record.intent_key() != existing.intent_key():
                raise ValueError("operation id reused with a different intent")
            return existing
        self.records[operation_id] = record
        return record

    def can_submit(self, operation_id: str) -> bool:
        record = self.records[operation_id]
        return record.state == OperationState.PLANNED and not record.dry_run

    def record_response(self, operation_id: str, *, status_code: int | None, error: str | None = None) -> OperationRecord:
        record = self.records[operation_id]
        if record.state is OperationState.CONFIRMED:
            return record  # A delayed transport response cannot undo confirmation.
        record.last_error = error
        if status_code is None or status_code >= 500:
            record.state, record.response_class = OperationState.AMBIGUOUS, "ambiguous"
        elif status_code == 429:
            record.state, record.response_class = OperationState.BLOCKED, "rate_limited"
        elif 200 <= status_code < 300:
            record.state, record.response_class = OperationState.SUBMITTED, "accepted"
        elif 400 <= status_code < 500:
            record.state, record.response_class = OperationState.FAILED, "rejected"
        else:
            record.state, record.response_class = OperationState.AMBIGUOUS, "unknown"
        return record

    def reconcile(
        self, operation_id: str, *, provider_state: str | None,
        provider_operation_id: str | None = None, absence_proven: bool = False,
    ) -> OperationRecord:
        """Only a definitive provider lookup can establish absence."""
        if type(absence_proven) is not bool or (absence_proven and provider_state != "absent"):
            raise ValueError("proof of absence requires an explicit absent result")
        record = self.records[operation_id]
        if provider_operation_id is not None:
            if not isinstance(provider_operation_id, str) or not provider_operation_id.strip():
                raise ValueError("provider operation id is required when supplied")
            if record.provider_operation_id not in (None, provider_operation_id):
                raise ValueError("conflicting provider operation id")
            record.provider_operation_id = provider_operation_id
        if record.state is OperationState.CONFIRMED:
            return record
        if provider_state == "confirmed":
            record.state = OperationState.CONFIRMED
        elif provider_state == "failed" or absence_proven:
            record.state = OperationState.FAILED
        else:
            record.state = OperationState.AMBIGUOUS
        record.response_class = "proven_absent" if absence_proven else "reconciled"
        return record

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {key: {**asdict(value), "state": value.state.value} for key, value in self.records.items()}

    @classmethod
    def from_dict(cls, payload: dict[str, dict[str, Any]]) -> "OperationLedger":
        records = {}
        for key, value in payload.items():
            data = dict(value)
            data["state"] = OperationState(data["state"])
            if key != data.get("operation_id"):
                raise ValueError("ledger key and operation id must agree")
            records[key] = OperationRecord(**data)
        return cls(records)


def _fingerprint(request: dict[str, Any]) -> str:
    encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("evidence timestamps must be non-empty ISO-8601 strings")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("evidence timestamps must include a timezone")
    return parsed
