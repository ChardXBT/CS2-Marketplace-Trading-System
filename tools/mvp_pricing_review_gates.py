SCHEMA = "mvp-pricing-gates/v1"
OUT = "mvp-pricing-go-no-go/v1"
REQUIRED = {
    "canonical-item-identity",
    "base-price",
    "sticker-aware-unknown-state",
    "provenance",
    "fees",
    "liquidity",
    "human-review",
    "rollback",
}
STATUSES = {"ready", "missing-evidence", "blocked", "unknown"}


def build_go_no_go_checklist(d):
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ValueError("schema")
    gates = d.get("gates")
    features = d.get("proposed_features")
    if not isinstance(gates, list) or not isinstance(features, list):
        raise ValueError("gates/features")
    by = {}
    if not all(isinstance(x, str) and x.strip() and x == x.strip() for x in features):
        raise ValueError("features")
    if len({x.casefold() for x in features}) != len(features):
        raise ValueError("duplicate feature")
    upstream = d.get("upstream_issues", [])
    if not isinstance(upstream, list) or not all(
        isinstance(x, str) and x.strip() and x == x.strip() for x in upstream
    ):
        raise ValueError("upstream_issues")
    if len({x.casefold() for x in upstream}) != len(upstream):
        raise ValueError("duplicate upstream issue")
    for g in gates:
        if (
            not isinstance(g, dict)
            or not isinstance(g.get("key"), str)
            or not g["key"].strip()
            or g["key"] != g["key"].strip()
        ):
            raise ValueError("gate")
        key = g["key"].casefold()
        if key in by:
            raise ValueError("duplicate gate")
        if (
            not isinstance(g.get("status"), str) or g.get("status") not in STATUSES
            or not isinstance(g.get("evidence"), str)
            or not g["evidence"].strip()
        ):
            raise ValueError("gate")
        by[key] = {**g, "key": key}
    missing = sorted(REQUIRED - set(by))
    blocking = sorted(k for k in REQUIRED if k in by and by[k].get("status") != "ready")
    slice_keys = sorted(REQUIRED - set(missing) - set(blocking))
    disabled = sorted({x.casefold() for x in features} - REQUIRED)
    go = not missing and not blocking
    lines = []
    for k in sorted(REQUIRED):
        state = (
            "missing"
            if k in missing
            else ("ready" if k in by and by[k].get("status") == "ready" else "blocking")
        )
        lines.append(f"{k}: {state}")
    return {
        "schema": OUT,
        "decision": "conditional-go-fixture-only" if go else "no-go",
        "minimum_slice": slice_keys,
        "missing_gates": missing,
        "blocking_gates": blocking,
        "disabled_until_evidence": disabled,
        "upstream_issues": upstream,
        "go_no_go_checklist": lines,
        "non_goals": ["deployment", "live orders", "live pricing changes"],
        "note": "Consumes upstream research issue evidence without duplicating it; conditional go is fixture-only and not launch authorization.",
    }


if __name__ == "__main__":
    import json
    import sys

    with open(sys.argv[1], encoding="utf-8") as source:
        o = build_go_no_go_checklist(json.load(source))
    with open(sys.argv[2], "x", encoding="utf-8") as dest:
        json.dump(o, dest, indent=2)
    print("mvp pricing gates complete: decision=" + o["decision"])
