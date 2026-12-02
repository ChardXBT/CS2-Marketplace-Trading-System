"""Build an offline watch-only collector candidate review."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

INPUT_SCHEMA = "collector-candidate-review/v1"
MAX_INPUT_BYTES = 2_000_000
OUTPUT_SCHEMA_VERSION = "collector-candidate-review/v1"


def _pairs_without_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key}")
        out[key] = value
    return out


def load_fixture(path: str | Path) -> dict[str, Any]:
    try:
        if Path(path).stat().st_size > MAX_INPUT_BYTES:
            raise ValueError("fixture exceeds maximum input size")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=_pairs_without_duplicates)
    except (OSError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"invalid fixture JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("fixture root must be an object")
    return data


def _text(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {label}")


def _percent_or_none(value: Any, label: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError(f"invalid {label}")


def _timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("generated_at must be a timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError as exc:
        raise ValueError("generated_at must be an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("generated_at must include a timezone")


def validate(data: dict[str, Any]) -> None:
    if data.get("schema") != INPUT_SCHEMA:
        raise ValueError("wrong schema")
    _timestamp(data.get("generated_at"))
    tracked = data.get("tracked_bid_system")
    if not isinstance(tracked, dict):
        raise ValueError("tracked_bid_system must be an object")
    _text(tracked.get("status"), "tracked bid status")
    _text(tracked.get("evidence_dependency"), "tracked bid evidence dependency")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidates must be a nonempty list")
    seen = set()
    allowed_states = {"measure-comps-only", "observe-first", "watch-only-insufficient-comps", "no-go"}
    for index, row in enumerate(candidates):
        label = f"candidates[{index}]"
        if not isinstance(row, dict):
            raise ValueError(f"{label} must be an object")
        for field in ("candidate", "exact_candidate_identity", "research_source", "partial_actionability"):
            _text(row.get(field), f"{label}.{field}")
        if row["candidate"] in seen:
            raise ValueError("duplicate candidate")
        seen.add(row["candidate"])
        if "<" in row["exact_candidate_identity"] or ">" in row["exact_candidate_identity"]:
            raise ValueError("exact_candidate_identity contains a placeholder")
        if row["partial_actionability"] not in allowed_states:
            raise ValueError("invalid partial_actionability")
        count = row.get("completed_comp_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("invalid completed_comp_count")
        fees = row.get("fee_assumptions")
        if not isinstance(fees, dict):
            raise ValueError("fee_assumptions must be an object")
        fee = fees.get("steam_percent")
        if isinstance(fee, bool) or not isinstance(fee, (int, float)) or not math.isfinite(fee) or not 0 <= fee <= 100:
            raise ValueError("invalid fee")
        _percent_or_none(fees.get("csfloat_percent"), "fee")
        _percent_or_none(fees.get("buff_percent"), "fee")
        evidence_counts = row.get("evidence_counts", {})
        if not isinstance(evidence_counts, dict):
            raise ValueError("evidence_counts must be an object")
        for key, value in evidence_counts.items():
            if key.endswith("_count") and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError("invalid evidence count")
            if key == "exactness_gap" and (not isinstance(value, str) or not value.strip()):
                raise ValueError("invalid exactness gap")
        concentration = row.get("concentration_gate")
        if not isinstance(concentration, dict):
            raise ValueError("concentration_gate must be an object")
        _percent_or_none(concentration.get("max_candidate_share_percent"), "concentration gate")
        _percent_or_none(concentration.get("max_event_share_percent"), "concentration gate")
        if concentration.get("max_candidate_share_percent") is None or concentration.get("max_event_share_percent") is None:
            if concentration.get("status") != "owner-input-required" or not concentration.get("evidence_dependency"):
                raise ValueError("blank concentration caps require explicit owner-input dependency")


def build_review(data: dict[str, Any]) -> dict[str, Any]:
    validate(data)
    tracked = data["tracked_bid_system"]
    rows = []
    for candidate in data["candidates"]:
        no_go = ["identity-ambiguous", "missing-comps", "venue-or-fee-unverified", "concentration-gate-unavailable", "live-order-or-config-change"]
        if candidate["partial_actionability"] == "no-go":
            no_go.append("candidate-invalid-or-schema-contradicted")
        rows.append({
            "candidate": candidate["candidate"],
            "mode": "watch-only",
            "live_order_action": "none",
            "exact_candidate_identity": candidate["exact_candidate_identity"],
            "research_source": candidate["research_source"],
            "tracked_bid_match": "",
            "completed_comp_count": candidate["completed_comp_count"],
            "evidence_counts": candidate.get("evidence_counts", {}),
            "comps": "" if candidate["completed_comp_count"] == 0 else "exact-completed-evidence-only",
            "fee_assumptions": candidate["fee_assumptions"],
            "settlement_assumption": "no-instant-settlement-assumed",
            "concentration_gate": candidate["concentration_gate"],
            "partial_actionability": candidate["partial_actionability"],
            "no_go_gates": no_go,
            "evidence_dependencies": [
                tracked["evidence_dependency"],
                "dated completed comps with exact weapon/finish/float/pattern/sticker-position/scratch/custom-placement identity",
                "current venue fee and settlement rules",
            ],
        })
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "generated_at": data["generated_at"],
        "coverage": {
            "tracked_bid_system": tracked["status"],
            "covered_research_inputs": len(data["candidates"]),
            "unmatched_tracked_bids": "",
        },
        "rows": rows,
        "safety": {"live_orders": 0, "configuration_edits": 0, "mode": "offline-watch-only"},
        "falsifiable_next_experiment": "Provide the redacted active-bid export, then test whether any exact identity intersects the review rows. If no exact intersection exists after normalization, keep all rows watch-only rather than broadening identity matching.",
    }


def _blank_nulls(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, list):
        return [_blank_nulls(item) for item in value]
    if isinstance(value, dict):
        return {key: _blank_nulls(item) for key, item in value.items()}
    return value


def write_csv(path: str | Path, review: dict[str, Any]) -> None:
    fields = ["candidate", "mode", "live_order_action", "exact_candidate_identity", "research_source", "tracked_bid_match", "completed_comp_count", "evidence_counts", "comps", "fee_assumptions", "settlement_assumption", "concentration_gate", "partial_actionability", "no_go_gates", "evidence_dependencies"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for row in review["rows"]:
                writer.writerow({k: json.dumps(_blank_nulls(row[k]), sort_keys=True) if isinstance(row[k], (dict, list)) else row[k] for k in fields})
            handle.flush(); os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try: os.unlink(temp)
        except OSError: pass
        raise


def write_json_atomic(path: str | Path, data: dict[str, Any]) -> None:
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True); handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try: os.unlink(temp)
        except OSError: pass
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture"); parser.add_argument("json_output"); parser.add_argument("csv_output")
    args = parser.parse_args(argv)
    review = build_review(load_fixture(args.fixture))
    write_json_atomic(args.json_output, review)
    write_csv(args.csv_output, review)
    print(f"rows={len(review['rows'])} mode=watch-only json={args.json_output} csv={args.csv_output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
