#!/usr/bin/env python3
"""Finite synthetic bid-decision replay model.

The model uses symbolic evidence labels only. It has no live connector, real account,
marketplace data, target price, credential, network access or production state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.market_contracts.operations import OperationLedger, OperationRecord, OperationState  # noqa: E402

ELIGIBILITIES = ("eligible_tournament_sticker", "non_tournament_sticker", "damaged_souvenir", "ordinary_item")
FEEDS = ("fresh", "stale", "contradictory")
PRICE_REPLAYS = ("same", "increased", "decreased")
CONNECTORS = ("success", "timeout")
CALLBACKS = ("none", "exact_duplicate", "conflicting_duplicate")
COOLDOWNS = ("inactive", "active")
DECISION_EPOCH = "epoch-0001"
ITEM_IDENTITY = "synthetic-item:identity-v1"
OPERATION_ID = f"decision:{ITEM_IDENTITY}:{DECISION_EPOCH}"
PROVIDER_OPERATION_ID = "synthetic-provider-op-0001"


@dataclass(frozen=True)
class Scenario:
    eligibility: str
    feed: str
    price_replay: str
    connector: str
    callback: str
    cooldown: str

    def __post_init__(self) -> None:
        valid = {
            "eligibility": ELIGIBILITIES,
            "feed": FEEDS,
            "price_replay": PRICE_REPLAYS,
            "connector": CONNECTORS,
            "callback": CALLBACKS,
            "cooldown": COOLDOWNS,
        }
        for field, choices in valid.items():
            if getattr(self, field) not in choices:
                raise ValueError(f"{field} must be one of {choices}")


def canonical_digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def request_payload(price_token: str) -> dict[str, str]:
    return {
        "decision_epoch": DECISION_EPOCH,
        "item_identity": ITEM_IDENTITY,
        "price_token": price_token,
    }


def begin_operation(
    ledger: OperationLedger, payload: dict[str, str], operation_id: str = OPERATION_ID
) -> OperationRecord:
    return ledger.begin(
        operation_id=operation_id,
        provider="synthetic-provider",
        account_id="synthetic-account",
        action="order_intent",
        request=payload,
        item_identity=ITEM_IDENTITY,
        identity_observed_at="2026-01-01T00:00:00Z",
        pricing_observed_at="2026-01-01T00:00:00Z",
        fee_schedule="symbolic-no-amounts-v1",
        expected_direction="observe",
        reconciliation_deadline="2026-01-01T00:05:00Z",
        dry_run=False,
    )


def receipt_for(record: OperationRecord) -> str:
    return canonical_digest(
        {
            "operation_id": record.operation_id,
            "provider_operation_id": record.provider_operation_id,
            "request_fingerprint": record.request_fingerprint,
            "state": record.state.value,
        }
    )


def base_result(scenario: Scenario) -> dict[str, Any]:
    return {
        "scenario": {
            "eligibility": scenario.eligibility,
            "feed": scenario.feed,
            "price_replay": scenario.price_replay,
            "connector": scenario.connector,
            "callback": scenario.callback,
            "cooldown": scenario.cooldown,
        },
        "outcome": "pending",
        "hold_reason": None,
        "intent_count": 0,
        "replay_intent_count": 0,
        "receipt": None,
        "replay_receipt": None,
        "mutated_replay_receipt": None,
        "receipt_after_replay_attempt": None,
        "ambiguous_before_reconcile": False,
        "immediate_retry_blocked": False,
        "conflict": False,
        "price_conflict": False,
        "callback_result": "none",
        "ledger_restart_roundtrip": False,
        "pre_restart_receipt": None,
        "restart_receipt_matches": None,
        "replay_submit_allowed": None,
        "positive_reconciliation_confirmed": None,
    }


def finish_hold(scenario: Scenario, outcome: str, reason: str) -> dict[str, Any]:
    result = base_result(scenario)
    result["outcome"] = outcome
    result["hold_reason"] = reason
    return result


def replay_price_token(price_replay: str) -> str:
    if price_replay == "increased":
        return "P-up"
    if price_replay == "decreased":
        return "P-down"
    return "P0"


def apply_callback(ledger: OperationLedger, provider_id: str) -> str:
    """Keep conflicting provider evidence out of the normal reconciliation path."""
    current = ledger.records[OPERATION_ID]
    if current.provider_operation_id is not None and current.provider_operation_id != provider_id:
        return "held"
    duplicate = current.state is OperationState.CONFIRMED and current.provider_operation_id == provider_id
    ledger.reconcile(OPERATION_ID, provider_state="confirmed", provider_operation_id=provider_id)
    return "duplicate" if duplicate else "confirmed"


def evaluate(scenario: Scenario) -> dict[str, Any]:
    if scenario.eligibility == "damaged_souvenir":
        return finish_hold(scenario, "rejected", "damaged_souvenir")
    if scenario.eligibility == "non_tournament_sticker":
        return finish_hold(scenario, "rejected", "tournament_sticker_not_eligible")
    if scenario.eligibility == "ordinary_item":
        return finish_hold(scenario, "held", "not_target_eligible")
    if scenario.feed == "stale":
        return finish_hold(scenario, "held", "stale_feed")
    if scenario.feed == "contradictory":
        return finish_hold(scenario, "held", "contradictory_feed")
    if scenario.cooldown == "active":
        return finish_hold(scenario, "held", "cooldown_active")

    ledger = OperationLedger()
    result = base_result(scenario)
    payload = request_payload("P0")
    record = begin_operation(ledger, payload)
    result["intent_count"] = 1

    if scenario.connector == "timeout":
        ledger.record_response(OPERATION_ID, status_code=None, error="synthetic-timeout")
        result["ambiguous_before_reconcile"] = record.state is OperationState.AMBIGUOUS
        result["immediate_retry_blocked"] = not ledger.can_submit(OPERATION_ID)
    else:
        ledger.record_response(OPERATION_ID, status_code=202)

    apply_callback(ledger, PROVIDER_OPERATION_ID)
    pre_restart_receipt = receipt_for(record)
    ledger = OperationLedger.from_dict(ledger.to_dict())
    record = ledger.records[OPERATION_ID]
    result["ledger_restart_roundtrip"] = True
    receipt = receipt_for(record)
    result["pre_restart_receipt"] = pre_restart_receipt
    result["restart_receipt_matches"] = pre_restart_receipt == receipt
    result["positive_reconciliation_confirmed"] = record.state is OperationState.CONFIRMED
    result["receipt"] = receipt

    replay_payload = request_payload(replay_price_token(scenario.price_replay))
    try:
        begin_operation(ledger, replay_payload)
        result["replay_receipt"] = receipt_for(record)
    except ValueError:
        result["price_conflict"] = True
        result["mutated_replay_receipt"] = canonical_digest({"operation_id": OPERATION_ID, "request": replay_payload})

    if scenario.callback != "none":
        incoming = PROVIDER_OPERATION_ID if scenario.callback == "exact_duplicate" else "synthetic-provider-op-other"
        result["callback_result"] = apply_callback(ledger, incoming)
    result["conflict"] = result["price_conflict"] or result["callback_result"] == "held"
    record = ledger.records[OPERATION_ID]
    result["replay_intent_count"] = max(0, len(ledger.records) - 1)
    result["replay_submit_allowed"] = ledger.can_submit(OPERATION_ID)
    result["receipt_after_replay_attempt"] = receipt_for(record)
    result["final_record_count"] = len(ledger.records)
    result["outcome"] = "confirmed" if result["positive_reconciliation_confirmed"] else "reconciliation_incomplete"
    return result


def admit_decision(
    ledger: OperationLedger, operation_id: str, payload: dict[str, str], feed: str, cooldown: str
) -> str:
    """Model a serialized admission step. A confirmed order can still be open."""
    if feed != "fresh":
        return "held_feed"
    if cooldown != "inactive":
        return "held_cooldown"
    for existing in ledger.records.values():
        if (existing.item_identity == payload["item_identity"] and existing.operation_id != operation_id
                and existing.state is not OperationState.FAILED):
            return "held_active_item"
    known = operation_id in ledger.records
    try:
        begin_operation(ledger, payload, operation_id)
    except ValueError:
        return "price_conflict"
    return "exact_retry" if known else "created"


def check_cross_decision() -> dict[str, Any]:
    """Explore a first intent and one new attempt, with an optional restart between them."""
    remint = OPERATION_ID + ":retry"
    next_epoch = "epoch-0002"
    attempts = (OPERATION_ID, remint, f"decision:{ITEM_IDENTITY}:{next_epoch}")
    stages = ("planned", "submitted", "timeout", "confirmed")
    outcomes = Counter()
    violations = []
    maximum = 0
    for case in product(stages, attempts, (False, True), PRICE_REPLAYS, FEEDS, COOLDOWNS):
        stage, candidate, restart, movement, feed, cooldown = case
        ledger = OperationLedger()
        admit_decision(ledger, OPERATION_ID, request_payload("P0"), "fresh", "inactive")
        if stage != "planned":
            ledger.record_response(OPERATION_ID, status_code=None if stage == "timeout" else 202)
        if stage == "confirmed":
            apply_callback(ledger, PROVIDER_OPERATION_ID)
        original = ledger.to_dict()
        if restart:
            ledger = OperationLedger.from_dict(json.loads(json.dumps(original)))
        payload = request_payload(replay_price_token(movement))
        if candidate == attempts[2]:
            payload["decision_epoch"] = next_epoch
        outcome = admit_decision(ledger, candidate, payload, feed, cooldown)
        outcomes[outcome] += 1
        maximum = max(maximum, len(ledger.records))
        if ledger.to_dict() != original or set(ledger.records) != {OPERATION_ID} or outcome == "created":
            violations.append({"scenario": case, "property": "one_unchanged_active_item_intent"})

    # Minimal control. The primitive alone keys by operation ID, so both begins succeed.
    control = OperationLedger()
    for candidate in (OPERATION_ID, remint):
        begin_operation(control, request_payload("P0"), candidate)
    return {
        "scenario_count": sum(outcomes.values()),
        "outcomes": dict(outcomes),
        "max_intents_per_item": maximum,
        "unguarded_intents_after_two_begins": len(control.records),
        "violations": violations,
    }


def check_all() -> dict[str, Any]:
    scenarios = [Scenario(*values) for values in product(ELIGIBILITIES, FEEDS, PRICE_REPLAYS, CONNECTORS, CALLBACKS, COOLDOWNS)]
    results = [evaluate(scenario) for scenario in scenarios]
    violations = []
    for result in results:
        scenario = result["scenario"]
        label = json.dumps(scenario, sort_keys=True)
        if result["intent_count"] > 1 or result["replay_intent_count"] != 0:
            violations.append({"scenario": label, "property": "at_most_one_order_intent"})
        if result["outcome"] in {"held", "rejected"} and (result["intent_count"] != 0 or result["receipt"] is not None):
            violations.append({"scenario": label, "property": "held_or_rejected_has_no_intent"})
        if scenario["eligibility"] == "damaged_souvenir" and result["outcome"] != "rejected":
            violations.append({"scenario": label, "property": "damaged_souvenir_rejected"})
        if scenario["eligibility"] == "non_tournament_sticker" and result["outcome"] != "rejected":
            violations.append({"scenario": label, "property": "non_eligible_tournament_sticker_rejected"})
        if scenario["eligibility"] == "eligible_tournament_sticker" and scenario["feed"] in {"stale", "contradictory"}:
            if result["outcome"] != "held":
                violations.append({"scenario": label, "property": "stale_or_contradictory_feed_held"})
        if scenario["cooldown"] == "active" and result["outcome"] == "confirmed":
            violations.append({"scenario": label, "property": "cooldown_blocks_new_intent"})
        if result["outcome"] == "confirmed" and scenario["callback"] == "conflicting_duplicate" and result["callback_result"] != "held":
            violations.append({"scenario": label, "property": "conflicting_duplicate_callback_held"})
        if result["outcome"] in {"confirmed", "reconciliation_incomplete"}:
            if result["replay_submit_allowed"]:
                violations.append({"scenario": label, "property": "replay_cannot_submit_existing_decision"})
            if result["restart_receipt_matches"] is not True:
                violations.append({"scenario": label, "property": "restart_preserves_receipt"})
            if result["positive_reconciliation_confirmed"] is not True:
                violations.append({"scenario": label, "property": "positive_reconciliation_confirms"})
        if result["outcome"] == "confirmed":
            if result.get("final_record_count") != 1:
                violations.append({"scenario": label, "property": "single_durable_operation_record"})
            if not result["receipt"] or result["receipt_after_replay_attempt"] != result["receipt"]:
                violations.append({"scenario": label, "property": "receipt_stable_after_replay"})
            if scenario["callback"] == "exact_duplicate" and result["callback_result"] != "duplicate":
                violations.append({"scenario": label, "property": "exact_callback_idempotent"})
            if scenario["price_replay"] == "same":
                if result["replay_receipt"] != result["receipt"]:
                    violations.append({"scenario": label, "property": "exact_replay_same_receipt"})
            if scenario["price_replay"] != "same" and not result["price_conflict"]:
                violations.append({"scenario": label, "property": "changed_price_replay_conflicts"})
        if scenario["connector"] == "timeout" and result["outcome"] == "confirmed":
            if not result["ambiguous_before_reconcile"] or not result["immediate_retry_blocked"]:
                violations.append({"scenario": label, "property": "timeout_blocks_immediate_retry"})

    cross_decision = check_cross_decision()
    violations.extend(cross_decision["violations"])
    accepted = sum(1 for result in results if result["outcome"] == "confirmed")
    return {
        "schema": "bid-decision-replay-model-result/v1",
        "result": "ok" if not violations else "violations",
        "network": "none",
        "live_trading_touched": False,
        "model_not_implementation_proof": True,
        "scenario_count": len(scenarios),
        "cross_decision": cross_decision,
        "accepted_scenarios": accepted,
        "held_or_rejected_scenarios": len(scenarios) - accepted,
        "max_intents_per_decision": max(result["intent_count"] for result in results),
        "max_steps_per_scenario": 7,
        "state_space": {
            "eligibility": list(ELIGIBILITIES),
            "feed": list(FEEDS),
            "price_replay": list(PRICE_REPLAYS),
            "connector": list(CONNECTORS),
            "callback": list(CALLBACKS),
            "cooldown": list(COOLDOWNS),
        },
        "checked_properties": [
            "at_most_one_order_intent_per_decision",
            "at_most_one_active_intent_per_item_across_decisions",
            "exact_callback_idempotent",
            "stale_or_contradictory_feed_held",
            "damaged_souvenir_rejected",
            "non_eligible_tournament_sticker_rejected",
            "cooldown_blocks_new_intent",
            "timeout_blocks_immediate_retry_until_positive_reconciliation",
            "exact_replay_same_receipt",
            "restart_preserves_receipt",
            "replay_cannot_submit_existing_decision",
            "positive_reconciliation_confirms",
            "changed_price_replay_conflicts_without_second_intent",
            "conflicting_duplicate_callback_held_without_receipt_mutation",
        ],
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the deterministic model-check summary")
    args = parser.parse_args(argv)
    summary = check_all()
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"result={summary['result']} scenarios={summary['scenario_count']} violations={len(summary['violations'])}")
    return 0 if summary["result"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
