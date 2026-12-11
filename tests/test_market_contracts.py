from __future__ import annotations

import json
import unittest
from decimal import Decimal
from datetime import datetime, timedelta, timezone

from src.market_contracts.adapters import DotaReadOnlyAdapter, RustReadOnlyAdapter, TF2ReadOnlyAdapter
from src.market_contracts.budget import ProviderBudget
from src.market_contracts.identity import CanonicalItem
from src.market_contracts.money import FeeComponent, FeeSchedule, MinorMoney, confidence_price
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

    def test_minor_money_normalizes_decimal_text_and_explicit_exponents(self):
        self.assertEqual(MinorMoney.from_major("79.03", "EUR", 2).amount_minor, 7903)
        self.assertEqual(MinorMoney.from_major(Decimal("0.001"), "USD", 3).amount_minor, 1)
        self.assertEqual(MinorMoney.from_major("1", "JPY", 0).amount_minor, 1)
        self.assertEqual(MinorMoney(7903, "EUR", 2).amount_minor, 7903)

    def test_minor_money_rejects_fractional_invalid_and_binary_float_inputs(self):
        for value in ("0.001", Decimal("-0.01"), "NaN", "Infinity", "abc", "", None, True, 0.1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    MinorMoney.from_major(value, "USD", 2)
        for kwargs in (
            {"amount_minor": -1, "currency": "USD"},
            {"amount_minor": True, "currency": "USD"},
            {"amount_minor": 1, "currency": "usd"},
            {"amount_minor": 1, "currency": "US"},
            {"amount_minor": 1, "currency": None},
            {"amount_minor": 1, "currency": "USD", "exponent": True},
            {"amount_minor": 1, "currency": "USD", "exponent": -1},
            {"amount_minor": 1, "currency": "USD", "exponent": 10},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    MinorMoney(**kwargs)

    def test_minor_money_large_integer_is_not_rescaled(self):
        large = 2**53 + 1
        self.assertEqual(MinorMoney(large, "USD", 2).amount_minor, large)

    def test_fee_components_reject_non_integer_or_duplicate_configuration(self):
        valid = {"component_id": "platform", "rate_numerator": 5, "rate_denominator": 100}
        invalid_updates = (
            {"component_id": ""},
            {"component_id": None},
            {"rate_numerator": True},
            {"rate_numerator": 0.5},
            {"rate_numerator": -1},
            {"rate_denominator": 0},
            {"rate_denominator": 1.5},
            {"minimum_minor": 0.5},
            {"minimum_minor": True},
            {"cap_minor": 1.5},
            {"cap_minor": True},
        )
        for update in invalid_updates:
            with self.subTest(update=update):
                with self.assertRaises(ValueError):
                    FeeComponent(**{**valid, **update})
        component = FeeComponent(**valid)
        with self.assertRaises(ValueError):
            FeeSchedule("USD", (component, component))

    def test_fee_schedule_valve_style_forward_vectors(self):
        schedule = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("platform", 5, 100, minimum_minor=1),
                FeeComponent("publisher", 10, 100, minimum_minor=1),
            ),
        )
        expected = {
            1: (1, 1, 3),
            8: (1, 1, 10),
            22: (1, 2, 25),
            87: (4, 8, 99),
            100: (5, 10, 115),
            870: (43, 87, 1000),
            8697: (434, 869, 10000),
        }
        for base, (platform_fee, publisher_fee, total) in expected.items():
            with self.subTest(base=base):
                result = schedule.total_for(base)
                self.assertEqual(result.fees_minor["platform"], platform_fee)
                self.assertEqual(result.fees_minor["publisher"], publisher_fee)
                self.assertEqual(result.total_minor, total)

    def test_fee_schedule_cap_branches_zero_fee_and_full_breakdown(self):
        schedule = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("zero", 0, 100),
                FeeComponent("minimum", 0, 100, minimum_minor=1),
                FeeComponent("publisher", 50, 100, cap_minor=10),
                FeeComponent("platform", 5, 100),
            ),
        )
        result = schedule.total_for(100)
        self.assertEqual(
            result.fees_minor,
            {"zero": 0, "minimum": 1, "publisher": 10, "platform": 5},
        )
        self.assertEqual(result.total_minor, 116)
        publisher_only = FeeSchedule(
            currency="USD",
            components=(FeeComponent("publisher", 50, 100, cap_minor=10), FeeComponent("platform", 5, 100)),
        )
        platform_only = FeeSchedule(
            currency="USD",
            components=(FeeComponent("publisher", 50, 100), FeeComponent("platform", 50, 100, cap_minor=20)),
        )
        both_capped = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("publisher", 50, 100, cap_minor=10),
                FeeComponent("platform", 50, 100, cap_minor=20),
            ),
        )
        uncapped = FeeSchedule(
            currency="USD",
            components=(FeeComponent("publisher", 50, 100), FeeComponent("platform", 50, 100)),
        )
        self.assertEqual(publisher_only.total_for(100).fees_minor, {"publisher": 10, "platform": 5})
        self.assertEqual(platform_only.total_for(100).fees_minor, {"publisher": 50, "platform": 20})
        self.assertEqual(both_capped.total_for(100).fees_minor, {"publisher": 10, "platform": 20})
        self.assertEqual(uncapped.total_for(100).fees_minor, {"publisher": 50, "platform": 50})

    def test_fee_schedule_exact_inversion_vectors_and_unreachable_targets(self):
        schedule = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("platform", 5, 100, minimum_minor=1),
                FeeComponent("publisher", 10, 100, minimum_minor=1),
            ),
        )
        for target in (3, 21, 23, 100, 115, 1000, 1998, 2001, 10000):
            with self.subTest(target=target):
                result = schedule.invert(target)
                self.assertTrue(result.exact)
                self.assertEqual(result.forward_total_minor, target)
        for target in (22, 1999, 2000):
            with self.subTest(target=target):
                result = schedule.invert(target)
                self.assertFalse(result.exact)
                self.assertNotEqual(result.forward_total_minor, target)
                self.assertEqual(result.forward_total_minor, schedule.total_for(result.candidate_base_minor).total_minor)

    def test_fee_schedule_inversion_rejects_invalid_totals_and_forward_verifies_caps(self):
        schedule = FeeSchedule(
            currency="USD",
            components=(
                FeeComponent("platform", 5, 100, minimum_minor=1, cap_minor=10),
                FeeComponent("publisher", 10, 100, minimum_minor=1, cap_minor=8),
            ),
        )
        capped = schedule.invert(1018)
        self.assertTrue(capped.exact)
        self.assertEqual(capped.candidate_base_minor, 1000)
        self.assertEqual(capped.forward_total_minor, 1018)
        self.assertFalse(schedule.invert(22).exact)
        for invalid in (-1, True, 1.5, None, "100"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    schedule.invert(invalid)
        for below_minimum in (0, 1):
            with self.subTest(below_minimum=below_minimum):
                self.assertFalse(schedule.invert(below_minimum).exact)


    def test_confidence_price_rejects_non_integer_or_invalid_fee_rate_configuration(self):
        now = datetime(2026, 12, 2, tzinfo=UTC)
        prices = (1000, 1000, 1000, 1000, 1000)
        for numerator, denominator in ((-1, 100), (True, 100), (0.1, 100), (10, 0), (10, 1.5), (10, True)):
            with self.subTest(numerator=numerator, denominator=denominator):
                with self.assertRaises(ValueError):
                    confidence_price(prices, 5, now, now=now, fee_rate_numerator=numerator, fee_rate_denominator=denominator)


    def test_cross_provider_unit_examples_require_explicit_units(self):
        rest_major_units = MinorMoney.from_major("79.03", "EUR", 2)
        feed_minor_units = MinorMoney(7903, "EUR", 2)
        csfloat_integer_cents = MinorMoney(260000, "USD", 2)
        self.assertEqual(rest_major_units, feed_minor_units)
        self.assertEqual(csfloat_integer_cents.amount_minor, 260000)
        self.assertNotEqual(feed_minor_units.amount_minor, 79)


    def test_money_contracts_reject_unicode_currency_whitespace_ids_and_bad_runtime_config(self):
        with self.assertRaises(ValueError):
            MinorMoney(1, "USÄ", 2)
        with self.assertRaises(ValueError):
            MinorMoney.from_major("1.00", "USD", "2")
        with self.assertRaises(ValueError):
            FeeComponent("   ", 5, 100)
        now = datetime(2026, 12, 2, tzinfo=UTC)
        for kwargs in (
            {"minimum_comparables": 0},
            {"minimum_comparables": True},
            {"liquidity": True},
            {"liquidity": 1.5},
        ):
            with self.subTest(kwargs=kwargs):
                liquidity = kwargs.pop("liquidity", 5)
                with self.assertRaises(ValueError):
                    confidence_price((1000,) * 5, liquidity, now, now=now, **kwargs)

    def test_confidence_price_handles_empty_duplicate_and_out_of_order_comparables(self):
        now = datetime(2026, 12, 2, tzinfo=UTC)
        empty = confidence_price((), 5, now, now=now)
        self.assertFalse(empty.accepted)
        self.assertIn("thin_comparables", empty.reasons)
        result = confidence_price((1200, 1000, 1000, 1100, 1000), 5, now, now=now)
        self.assertTrue(result.accepted)
        self.assertEqual(result.gross_minor, 1000)



if __name__ == "__main__":
    unittest.main()
