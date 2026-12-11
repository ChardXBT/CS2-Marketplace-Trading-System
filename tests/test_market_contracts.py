from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from src.market_contracts.adapters import DotaReadOnlyAdapter, RustReadOnlyAdapter, TF2ReadOnlyAdapter
from src.market_contracts.budget import ProviderBudget
from src.market_contracts.identity import CanonicalItem
from src.market_contracts.money import FeeComponent, FeeSchedule, confidence_price
from src.market_contracts.operations import OperationLedger, OperationState
from src.market_contracts.snapshots import ContractSnapshot


UTC = timezone.utc


class MarketContractsTests(unittest.TestCase):
    def test_canonical_item_key_keeps_variant_and_sorted_attributes(self):
        item = CanonicalItem(
            app_id=570,
            market_hash_name="Fancy Item",
            asset_id="42",
            variant="style-2",
            attributes={"gem": "blue", "slot": 1},
            tradable=True,
            giftable=False,
            observed_at=datetime(2026, 12, 2, tzinfo=UTC),
            source="dota-public-inventory",
        )
        same = CanonicalItem(
            app_id=570,
            market_hash_name="Fancy Item",
            asset_id="42",
            variant="style-2",
            attributes={"slot": 1, "gem": "blue"},
            tradable=True,
            giftable=False,
            observed_at=datetime(2026, 12, 2, tzinfo=UTC),
            source="dota-public-inventory",
        )
        self.assertEqual(item.identity_key, same.identity_key)
        self.assertIn("style-2", item.identity_key)

    def test_fee_schedule_uses_integer_rounding_and_reports_unreachable(self):
        schedule = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("platform", 5, 100, minimum_minor=1),
                FeeComponent("publisher", 10, 100, minimum_minor=1),
            ),
        )
        self.assertEqual(schedule.total_for(22).total_minor, 25)
        self.assertEqual(schedule.total_for(100).total_minor, 115)
        self.assertTrue(schedule.invert(115).exact)
        self.assertFalse(schedule.invert(22).exact)

    def test_confidence_price_rejects_thin_or_stale_comparables(self):
        now = datetime(2026, 12, 2, tzinfo=UTC)
        result = confidence_price(
            prices_minor=(1000, 1010, 990, 1005, 995),
            liquidity=6,
            observed_at=now - timedelta(minutes=10),
            now=now,
            fee_rate_numerator=10,
            fee_rate_denominator=100,
            minimum_comparables=5,
            max_age=timedelta(hours=1),
        )
        self.assertTrue(result.accepted)
        self.assertEqual(result.net_minor, 900)
        stale = confidence_price((1000,) * 5, 5, now - timedelta(hours=2), now=now)
        self.assertFalse(stale.accepted)

    def test_budget_stops_after_retry_after_and_provider_block(self):
        now = datetime(2026, 12, 2, tzinfo=UTC)
        budget = ProviderBudget("csfloat", "account-a", remaining=2)
        self.assertTrue(budget.admit(now).allowed)
        budget.record_response(429, {"Retry-After": "30"}, now)
        self.assertFalse(budget.admit(now + timedelta(seconds=1)).allowed)
        budget.record_response(403, {"X-Provider-Block": "captcha"}, now)
        self.assertEqual(budget.circuit, "blocked")
        self.assertFalse(budget.admit(now + timedelta(days=1)).allowed)

    def test_operation_ledger_reconciles_ambiguous_without_duplicate_retry(self):
        ledger = OperationLedger()
        operation = ledger.begin(
            operation_id="op-1",
            provider="csfloat",
            account_id="account-a",
            action="update_bid",
            request={"price_minor": 100},
            item_identity="730:item:1",
            identity_observed_at="2026-12-02T00:00:00Z",
            pricing_observed_at="2026-12-02T00:00:00Z",
            fee_schedule="synthetic-v1",
            expected_direction="increase",
            reconciliation_deadline="2026-12-02T00:05:00Z",
            dry_run=False,
        )
        ledger.record_response("op-1", status_code=None, error="timeout")
        self.assertEqual(operation.state, OperationState.AMBIGUOUS)
        self.assertFalse(ledger.can_submit("op-1"))
        ledger.reconcile("op-1", provider_state="confirmed", provider_operation_id="remote-1")
        self.assertEqual(operation.state, OperationState.CONFIRMED)

    def test_contract_snapshot_detects_shape_drift_without_storing_values(self):
        first = ContractSnapshot.capture("csfloat", "listings-v1", {"data": [{"id": "a", "price": 1}]})
        second = ContractSnapshot.capture("csfloat", "listings-v1", {"data": [{"id": "b", "price": 2, "float": 0.1}]})
        self.assertNotEqual(first.shape_digest, second.shape_digest)
        self.assertNotIn('"a"', json.dumps(first.shape))

    def test_cross_game_adapters_are_read_only_and_preserve_variant_fields(self):
        payload = [{"app_id": 440, "market_hash_name": "Hat", "asset_id": "7", "attributes": {"quality": "unusual"}}]
        result = TF2ReadOnlyAdapter().inventory(payload)
        self.assertFalse(result.writes_supported)
        self.assertEqual(result.items[0].attributes["quality"], "unusual")
        self.assertEqual(RustReadOnlyAdapter().app_id, 252490)
        self.assertEqual(DotaReadOnlyAdapter().app_id, 570)


if __name__ == "__main__":
    unittest.main()
