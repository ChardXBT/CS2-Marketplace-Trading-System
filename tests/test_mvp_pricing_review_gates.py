import json
import unittest
from pathlib import Path
from tools.mvp_pricing_review_gates import build_go_no_go_checklist


def gate(key, status="ready", evidence="fixture"):
    return {"key": key, "status": status, "evidence": evidence}


def fixture(**kw):
    d = {
        "schema": "mvp-pricing-gates/v1",
        "upstream_issues": [
            "cs2-trading-site#94",
            "cs2-trading-site#95",
            "csgo-price-checker#17",
            "market-intel#216",
        ],
        "gates": [
            gate("canonical-item-identity"),
            gate("base-price"),
            gate("sticker-aware-unknown-state"),
            gate("provenance"),
            gate("fees"),
            gate("liquidity"),
            gate("human-review"),
            gate("rollback"),
        ],
        "proposed_features": [
            "canonical-item-identity",
            "base-price",
            "sticker-aware-unknown-state",
            "provenance",
            "fees",
            "liquidity",
            "human-review",
            "rollback",
            "automatic-live-trading",
        ],
    }
    d.update(kw)
    return d


class T(unittest.TestCase):
    def test_all_ready_smallest_safe_slice(self):
        out = build_go_no_go_checklist(fixture())
        self.assertEqual(out["decision"], "conditional-go-fixture-only")
        self.assertEqual(
            set(out["minimum_slice"]),
            {
                "canonical-item-identity",
                "base-price",
                "sticker-aware-unknown-state",
                "provenance",
                "fees",
                "liquidity",
                "human-review",
                "rollback",
            },
        )

    def test_missing_gate_no_go(self):
        f = fixture()
        f["gates"] = [x for x in f["gates"] if x["key"] != "rollback"]
        out = build_go_no_go_checklist(f)
        self.assertEqual(out["decision"], "no-go")
        self.assertIn("rollback", out["missing_gates"])

    def test_unready_gate_no_go_and_no_duplicate_upstream(self):
        f = fixture()
        f["gates"][0]["status"] = "missing-evidence"
        out = build_go_no_go_checklist(f)
        self.assertEqual(out["decision"], "no-go")
        self.assertIn("canonical-item-identity", out["blocking_gates"])
        self.assertEqual(len(out["upstream_issues"]), len(set(out["upstream_issues"])))

    def test_disabled_until_evidence(self):
        out = build_go_no_go_checklist(fixture())
        self.assertIn("automatic-live-trading", out["disabled_until_evidence"])
        self.assertNotIn("automatic-live-trading", out["minimum_slice"])

    def test_gate_shape_and_controlled_status_validation(self):
        for patch in [
            {"key": ""},
            {"key": " base-price"},
            {"status": "typo"},
            {"evidence": ""},
            {"evidence": None},
        ]:
            f = fixture()
            f["gates"][1].update(patch)
            with self.assertRaises(ValueError):
                build_go_no_go_checklist(f)
        f = fixture()
        f["gates"].append(gate("BASE-PRICE"))
        with self.assertRaises(ValueError):
            build_go_no_go_checklist(f)

    def test_feature_and_upstream_shape_validation(self):
        for features in [
            [None],
            ["automatic-live-trading", "automatic-live-trading"],
            [{}],
            "not-list",
        ]:
            f = fixture()
            f["proposed_features"] = features
            with self.assertRaises((ValueError, TypeError)):
                build_go_no_go_checklist(f)
        for upstream in [[None], ["x", "X"], "not-list"]:
            f = fixture()
            f["upstream_issues"] = upstream
            with self.assertRaises((ValueError, TypeError)):
                build_go_no_go_checklist(f)

    def test_validation_and_fixture(self):
        with self.assertRaises(ValueError):
            build_go_no_go_checklist({"schema": "bad"})
        f = json.loads((Path(__file__).parent / "fixtures/mvp_pricing_gates_v1.json").read_text(encoding="utf-8"))
        out = build_go_no_go_checklist(f)
        self.assertEqual(out["schema"], "mvp-pricing-go-no-go/v1")
        self.assertIn("go_no_go_checklist", out)


if __name__ == "__main__":
    unittest.main()
