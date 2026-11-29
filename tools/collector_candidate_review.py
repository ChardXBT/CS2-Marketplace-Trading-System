"""Build an offline watch-only collector candidate review."""

from __future__ import annotations

import argparse
import csv
import json
import os
import tempfile
from pathlib import Path
from typing import Any

INPUT_SCHEMA = "collector-candidate-review/v1"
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
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=_pairs_without_duplicates)
    except (OSError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"invalid fixture JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("fixture root must be an object")
    return data


def validate(data: dict[str, Any]) -> None:
    if data.get("schema") != INPUT_SCHEMA:
        raise ValueError("wrong schema")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidates must be a nonempty list")
    for row in candidates:
        if not row.get("exact_candidate_identity"):
            raise ValueError("missing exact_candidate_identity")
        fee = row.get("fee_assumptions", {}).get("steam_percent")
        if isinstance(fee, bool) or not isinstance(fee, (int, float)) or fee < 0:
            raise ValueError("invalid fee")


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
            "comps": "" if candidate["completed_comp_count"] == 0 else "aggregate-historical-evidence-only",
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


def write_csv(path: str | Path, review: dict[str, Any]) -> None:
    fields = ["candidate", "mode", "live_order_action", "exact_candidate_identity", "research_source", "tracked_bid_match", "completed_comp_count", "comps", "fee_assumptions", "settlement_assumption", "concentration_gate", "partial_actionability", "no_go_gates", "evidence_dependencies"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in review["rows"]:
                writer.writerow({k: json.dumps(row[k], sort_keys=True) if isinstance(row[k], (dict, list)) else row[k] for k in fields})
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
