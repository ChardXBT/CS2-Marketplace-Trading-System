"""Offline Valve-style no-cap inversion probes for synthetic price increments.

This module uses only integer minor units, Python IEEE-754 doubles where a
JavaScript-shaped comparison is explicitly requested, and exact rational
arithmetic elsewhere. It has no marketplace, network, credential, or runtime
pricing dependencies.
"""

from dataclasses import asdict, dataclass
from fractions import Fraction
import json
import math
import platform
import sys


MARKET_MINIMUM = 1
TOTAL_LO = 3
TOTAL_HI = 10000
SYSTEMATIC_INCREMENTS = range(2, 102)
OVERSIZE_INCREMENTS = (200, 500, 1000, 5000, 10000)

PUBLISHER_RATE = Fraction(1, 10)
PLATFORM_RATE = Fraction(1, 20)
COMBINED_RATE = 1 + PUBLISHER_RATE + PLATFORM_RATE
JS_PUBLISHER_RATE = 0.10
JS_PLATFORM_RATE = 0.05


@dataclass(frozen=True)
class InversionResult:
    total: int
    increment: int
    initial_guess: int
    candidate: int
    forward_total: int
    termination: str
    correction_steps: int
    sequence: tuple[tuple[int, int], ...]

    @property
    def exact(self):
        return self.forward_total == self.total


def to_valid_market_price_exact(price, increment, floor=MARKET_MINIMUM):
    """Integer-rational equivalent of positive-price nearest-increment rounding."""
    if price <= floor:
        return floor
    if price <= increment:
        return increment
    if increment > 1:
        return ((2 * price + increment) // (2 * increment)) * increment
    return price


def calculate_single_fee_exact(base, rate, increment):
    raw = (base * rate.numerator) // rate.denominator
    return to_valid_market_price_exact(raw, increment)


def purchase_price_exact(base, increment):
    return (
        to_valid_market_price_exact(base, increment)
        + calculate_single_fee_exact(base, PUBLISHER_RATE, increment)
        + calculate_single_fee_exact(base, PLATFORM_RATE, increment)
    )


def to_valid_market_price_javascript_shaped(price, increment, floor=MARKET_MINIMUM):
    """IEEE-754 double-shaped model of the public JavaScript normalization."""
    if price <= floor:
        return floor
    if price <= increment:
        return increment
    if increment > 1:
        amount = price / increment
        sign = -1 if amount < 0 else 1
        return int((sign * math.floor(abs(amount) + 0.5)) * increment)
    return price


def calculate_single_fee_javascript_shaped(base, rate, increment):
    raw = math.floor(base * rate)
    return to_valid_market_price_javascript_shaped(raw, increment)


def purchase_price_javascript_shaped(base, increment):
    return (
        to_valid_market_price_javascript_shaped(base, increment)
        + calculate_single_fee_javascript_shaped(base, JS_PUBLISHER_RATE, increment)
        + calculate_single_fee_javascript_shaped(base, JS_PLATFORM_RATE, increment)
    )


def inverse_with_arithmetic(
    total, increment, initial_guess, purchase_price, to_valid_market_price
):
    """Shared no-cap inversion loop; correction steps count upward increments."""
    max_base = total - (2 * MARKET_MINIMUM)
    base = to_valid_market_price(min(initial_guess, max_base), increment)

    correction_steps = 0
    termination = "loop_exhaustion"
    sequence = []
    for _ in range(3):
        calculated = purchase_price(base, increment)
        sequence.append((base, calculated))
        if calculated == total:
            termination = "exact"
            break
        if calculated < total:
            base += increment
            correction_steps += 1
        else:
            base -= increment
            termination = "overshot_break"
            break

    candidate = max(MARKET_MINIMUM, base)
    return InversionResult(
        total=total,
        increment=increment,
        initial_guess=initial_guess,
        candidate=candidate,
        forward_total=purchase_price(candidate, increment),
        termination=termination,
        correction_steps=correction_steps,
        sequence=tuple(sequence),
    )


def inverse_exact(total, increment):
    initial_guess = (total * COMBINED_RATE.denominator) // COMBINED_RATE.numerator
    return inverse_with_arithmetic(
        total,
        increment,
        initial_guess,
        purchase_price_exact,
        to_valid_market_price_exact,
    )


def inverse_javascript_shaped(total, increment):
    initial_guess = math.floor(total / (1.0 + JS_PUBLISHER_RATE + JS_PLATFORM_RATE))
    return inverse_with_arithmetic(
        total,
        increment,
        initial_guess,
        purchase_price_javascript_shaped,
        to_valid_market_price_javascript_shaped,
    )


def canonical_base_values(increment, max_total=TOTAL_HI):
    """Positive valid market prices able to participate in the bounded domain."""
    yield MARKET_MINIMUM
    yield from range(increment, max_total + 1, increment)


def forward_reachability_exact(increment, lo=TOTAL_LO, hi=TOTAL_HI):
    by_total = {}
    for base in canonical_base_values(increment, hi):
        total = purchase_price_exact(base, increment)
        if lo <= total <= hi and total not in by_total:
            by_total[total] = base
    return by_total


def result_example(result):
    return asdict(result) | {"exact": result.exact}


def evaluate_increment_exact(increment, lo=TOTAL_LO, hi=TOTAL_HI):
    reachable = forward_reachability_exact(increment, lo, hi)
    cases = hi - lo + 1
    termination = {"exact": 0, "overshot_break": 0, "loop_exhaustion": 0}
    step_distribution = {}
    inverse_verify_exact = 0
    inverse_verify_failed = 0
    reachable_but_inverse_failed = 0
    unreachable_but_inverse_exact = 0
    max_correction_steps = 0
    first_reachable_failure = None

    for total in range(lo, hi + 1):
        result = inverse_exact(total, increment)
        termination[result.termination] += 1
        step_distribution[result.correction_steps] = step_distribution.get(result.correction_steps, 0) + 1
        max_correction_steps = max(max_correction_steps, result.correction_steps)
        if result.exact:
            inverse_verify_exact += 1
            if total not in reachable:
                unreachable_but_inverse_exact += 1
        else:
            inverse_verify_failed += 1
            if total in reachable:
                reachable_but_inverse_failed += 1
                if first_reachable_failure is None:
                    first_reachable_failure = result_example(result) | {
                        "reachable_base": reachable[total],
                        "reachable_base_forward_total": purchase_price_exact(reachable[total], increment),
                    }

    forward_reachable = len(reachable)
    return {
        "increment": increment,
        "cases": cases,
        "forward_reachable": forward_reachable,
        "forward_unreachable": cases - forward_reachable,
        "inverse_verify_exact": inverse_verify_exact,
        "inverse_verify_failed": inverse_verify_failed,
        "reachable_but_inverse_failed": reachable_but_inverse_failed,
        "unreachable_but_inverse_exact": unreachable_but_inverse_exact,
        "termination": termination,
        "step_distribution": step_distribution,
        "max_correction_steps": max_correction_steps,
        "first_reachable_failure": first_reachable_failure,
    }


def summarize_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    increments = list(increments)
    summary = {
        "increments": len(increments),
        "cases": 0,
        "forward_reachable": 0,
        "forward_unreachable": 0,
        "inverse_verify_exact": 0,
        "inverse_verify_failed": 0,
        "reachable_but_inverse_failed": 0,
        "unreachable_but_inverse_exact": 0,
        "termination": {"exact": 0, "overshot_break": 0, "loop_exhaustion": 0},
        "step_distribution": {},
        "max_correction_steps": 0,
        "per_increment": {},
    }
    for increment in increments:
        result = evaluate_increment_exact(increment, lo, hi)
        summary["per_increment"][increment] = result
        for key in (
            "cases",
            "forward_reachable",
            "forward_unreachable",
            "inverse_verify_exact",
            "inverse_verify_failed",
            "reachable_but_inverse_failed",
            "unreachable_but_inverse_exact",
        ):
            summary[key] += result[key]
        for key in summary["termination"]:
            summary["termination"][key] += result["termination"][key]
        for steps, count in result["step_distribution"].items():
            summary["step_distribution"][steps] = summary["step_distribution"].get(steps, 0) + count
        summary["max_correction_steps"] = max(
            summary["max_correction_steps"], result["max_correction_steps"]
        )
    return summary


def compare_javascript_shaped_with_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    comparison = {
        "cases": 0,
        "initial_guess_differences": 0,
        "step_or_termination_differences": 0,
        "candidate_differences": 0,
        "exactness_outcome_differences": 0,
        "same_base_forward_differences": 0,
    }
    for increment in increments:
        for base in canonical_base_values(increment, hi):
            if purchase_price_javascript_shaped(base, increment) != purchase_price_exact(base, increment):
                comparison["same_base_forward_differences"] += 1
        for total in range(lo, hi + 1):
            js_result = inverse_javascript_shaped(total, increment)
            exact_result = inverse_exact(total, increment)
            comparison["cases"] += 1
            comparison["initial_guess_differences"] += js_result.initial_guess != exact_result.initial_guess
            comparison["step_or_termination_differences"] += (
                js_result.correction_steps != exact_result.correction_steps
                or js_result.termination != exact_result.termination
            )
            comparison["candidate_differences"] += js_result.candidate != exact_result.candidate
            comparison["exactness_outcome_differences"] += js_result.exact != exact_result.exact
    return comparison


def named_examples():
    examples = {}
    for increment, total in ((2, 82), (40, 120), (100, 300), (1000, 3000)):
        result = inverse_exact(total, increment)
        examples[f"increment_{increment}_total_{total}"] = result_example(result) | {
            "increment_base_forward_total": purchase_price_exact(increment, increment),
        }
    return examples


def build_report():
    exact_systematic = summarize_exact(SYSTEMATIC_INCREMENTS)
    exact_with_oversize = summarize_exact(list(SYSTEMATIC_INCREMENTS) + list(OVERSIZE_INCREMENTS))
    comparison = compare_javascript_shaped_with_exact(SYSTEMATIC_INCREMENTS)
    selected = [
        "2", "3", "4", "5", "10", "20", "39", "40",
        "50", "100", "101", "200", "500", "1000", "5000", "10000",
    ]
    return {
        "python_version": platform.python_version(),
        "domain": {
            "buyer_total_minor_units": [TOTAL_LO, TOTAL_HI],
            "systematic_increments": [2, 101],
            "oversize_increments": list(OVERSIZE_INCREMENTS),
            "market_minimum": MARKET_MINIMUM,
            "publisher_rate": "1/10",
            "platform_rate": "1/20",
            "caps": "none",
        },
        "exact_systematic": {k: v for k, v in exact_systematic.items() if k != "per_increment"},
        "exact_with_oversize": {k: v for k, v in exact_with_oversize.items() if k != "per_increment"},
        "selected_increments": {
            key: exact_with_oversize["per_increment"][int(key)] for key in selected
        },
        "javascript_shaped_vs_exact_systematic": comparison,
        "named_examples": named_examples(),
    }


def main():
    json.dump(build_report(), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
