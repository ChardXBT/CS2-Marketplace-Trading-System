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
        if operation_id in self.records:
            existing = self.records[operation_id]
            fingerprint = _fingerprint(request)
            if existing.request_fingerprint != fingerprint:
                raise ValueError("operation id reused with a different request")
            return existing
        if dry_run and expected_direction not in {"increase", "decrease", "hold", "observe"}:
            raise ValueError("invalid expected direction")
        if not all((provider, account_id, action, item_identity, identity_observed_at, pricing_observed_at, fee_schedule, reconciliation_deadline)):
            raise ValueError("identity, pricing, provider, and fee evidence are required")
        _parse_timestamp(identity_observed_at)
        _parse_timestamp(pricing_observed_at)
        _parse_timestamp(reconciliation_deadline)
        record = OperationRecord(
            operation_id, provider, account_id, action, _fingerprint(request), item_identity,
            identity_observed_at, pricing_observed_at, fee_schedule, expected_direction,
            reconciliation_deadline, dry_run,
        )
        self.records[operation_id] = record
        return record

    def can_submit(self, operation_id: str) -> bool:
        record = self.records[operation_id]
        return record.state == OperationState.PLANNED and not record.dry_run

    def record_response(self, operation_id: str, *, status_code: int | None, error: str | None = None) -> OperationRecord:
        record = self.records[operation_id]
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

    def reconcile(self, operation_id: str, *, provider_state: str, provider_operation_id: str | None = None) -> OperationRecord:
        record = self.records[operation_id]
        record.provider_operation_id = provider_operation_id
        if provider_state == "confirmed":
            record.state = OperationState.CONFIRMED
        elif provider_state in {"absent", "failed"}:
            record.state = OperationState.FAILED
        else:
            record.state = OperationState.AMBIGUOUS
        record.response_class = "reconciled"
        return record

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {key: {**asdict(value), "state": value.state.value} for key, value in self.records.items()}

    @classmethod
    def from_dict(cls, payload: dict[str, dict[str, Any]]) -> "OperationLedger":
        records = {}
        for key, value in payload.items():
            data = dict(value)
            data["state"] = OperationState(data["state"])
            records[key] = OperationRecord(**data)
        return cls(records)


def _fingerprint(request: dict[str, Any]) -> str:
    encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("evidence timestamps must be non-empty ISO-8601 strings")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("evidence timestamps must include a timezone")
    return parsed
