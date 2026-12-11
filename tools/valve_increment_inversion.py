"""Offline Valve-style inversion probes for synthetic price increments and caps.

This module uses only integer minor units, Python IEEE-754 doubles where a
JavaScript-shaped comparison is explicitly requested, and exact rational
arithmetic elsewhere. It has no marketplace, network, credential, or runtime
pricing dependencies. Cap values in this module are synthetic fixtures; they do
not represent or imply real provider cap values.
"""

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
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
CAP_ANALYSIS_INCREMENTS = tuple(SYSTEMATIC_INCREMENTS) + OVERSIZE_INCREMENTS

PUBLISHER_RATE = Fraction(1, 10)
PLATFORM_RATE = Fraction(1, 20)
COMBINED_RATE = 1 + PUBLISHER_RATE + PLATFORM_RATE
JS_PUBLISHER_RATE = 0.10
JS_PLATFORM_RATE = 0.05

BRANCH_NAMES = ("uncapped", "publisher_only", "platform_only", "both_capped")


@dataclass(frozen=True)
class CapScenario:
    name: str
    publisher_cap: int
    platform_cap: int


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
    publisher_cap: int = 0
    platform_cap: int = 0
    initial_branch: str = "uncapped"

    @property
    def exact(self):
        return self.forward_total == self.total


def empty_branch_counts():
    return {name: 0 for name in BRANCH_NAMES}


def cap_branch(publisher_capped, platform_capped):
    if publisher_capped and platform_capped:
        return "both_capped"
    if publisher_capped:
        return "publisher_only"
    if platform_capped:
        return "platform_only"
    return "uncapped"


def cap_scenarios(increment):
    """Synthetic positive-cap fixtures resolved relative to one increment."""
    return (
        CapScenario("uncapped-control", 0, 0),
        CapScenario("publisher-cap-1", 1, 0),
        CapScenario("platform-cap-1", 0, 1),
        CapScenario("both-caps-1", 1, 1),
        CapScenario("publisher-cap-increment", increment, 0),
        CapScenario("platform-cap-increment", 0, increment),
        CapScenario("both-caps-increment", increment, increment),
        CapScenario("publisher-cap-i-platform-cap-i-plus-1", increment, increment + 1),
        CapScenario("publisher-cap-i-plus-1-platform-cap-i", increment + 1, increment),
    )


def to_valid_market_price_exact(price, increment, floor=MARKET_MINIMUM):
    """Integer-rational equivalent of positive-price nearest-increment rounding."""
    if price <= floor:
        return floor
    if price <= increment:
        return increment
    if increment > 1:
        return ((2 * price + increment) // (2 * increment)) * increment
    return price


def calculate_single_fee_exact(base, rate, increment, cap=0):
    raw = (base * rate.numerator) // rate.denominator
    fee = to_valid_market_price_exact(raw, increment)
    if cap > 0:
        return min(cap, fee)
    return fee


def purchase_price_exact(base, increment, publisher_cap=0, platform_cap=0):
    return (
        to_valid_market_price_exact(base, increment)
        + calculate_single_fee_exact(base, PUBLISHER_RATE, increment, publisher_cap)
        + calculate_single_fee_exact(base, PLATFORM_RATE, increment, platform_cap)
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


def calculate_single_fee_javascript_shaped(base, rate, increment, cap=0):
    raw = math.floor(base * rate)
    fee = to_valid_market_price_javascript_shaped(raw, increment)
    if cap > 0:
        return min(cap, fee)
    return fee


def purchase_price_javascript_shaped(base, increment, publisher_cap=0, platform_cap=0):
    return (
        to_valid_market_price_javascript_shaped(base, increment)
        + calculate_single_fee_javascript_shaped(base, JS_PUBLISHER_RATE, increment, publisher_cap)
        + calculate_single_fee_javascript_shaped(base, JS_PLATFORM_RATE, increment, platform_cap)
    )


def inverse_with_arithmetic(
    total,
    increment,
    initial_guess,
    purchase_price,
    to_valid_market_price,
    calculate_single_fee,
    publisher_rate,
    platform_rate,
    publisher_inverse_divide,
    platform_inverse_divide,
    publisher_cap=0,
    platform_cap=0,
):
    """Shared public-shape inversion loop for exact or JavaScript-shaped arithmetic."""
    max_base = total - (2 * MARKET_MINIMUM)
    base = to_valid_market_price(min(initial_guess, max_base), increment)

    platform_fee = calculate_single_fee(base, platform_rate, increment, platform_cap)
    platform_capped = platform_cap > 0 and platform_fee >= platform_cap
    publisher_fee = calculate_single_fee(base, publisher_rate, increment, publisher_cap)
    publisher_capped = publisher_cap > 0 and publisher_fee >= publisher_cap
    initial_branch = cap_branch(publisher_capped, platform_capped)

    if platform_capped != publisher_capped:
        if platform_capped:
            base = publisher_inverse_divide(total - platform_fee)
            publisher_fee = calculate_single_fee(base, publisher_rate, increment, publisher_cap)
            publisher_capped = publisher_cap > 0 and publisher_fee >= publisher_cap
        if publisher_capped:
            base = platform_inverse_divide(total - publisher_fee)
            platform_fee = calculate_single_fee(base, platform_rate, increment, platform_cap)
            platform_capped = platform_cap > 0 and platform_fee >= platform_cap
    if publisher_capped and platform_capped:
        base = total - (platform_fee + publisher_fee)

    correction_steps = 0
    termination = "loop_exhaustion"
    sequence = []
    for _ in range(3):
        calculated = purchase_price(base, increment, publisher_cap, platform_cap)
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
        forward_total=purchase_price(candidate, increment, publisher_cap, platform_cap),
        termination=termination,
        correction_steps=correction_steps,
        sequence=tuple(sequence),
        publisher_cap=publisher_cap,
        platform_cap=platform_cap,
        initial_branch=initial_branch,
    )


def exact_inverse_divide(remainder, rate):
    return (remainder * rate.denominator) // (rate.denominator + rate.numerator)


def inverse_exact(total, increment, publisher_cap=0, platform_cap=0):
    initial_guess = (total * COMBINED_RATE.denominator) // COMBINED_RATE.numerator
    return inverse_with_arithmetic(
        total,
        increment,
        initial_guess,
        purchase_price_exact,
        to_valid_market_price_exact,
        calculate_single_fee_exact,
        PUBLISHER_RATE,
        PLATFORM_RATE,
        lambda remainder: exact_inverse_divide(remainder, PUBLISHER_RATE),
        lambda remainder: exact_inverse_divide(remainder, PLATFORM_RATE),
        publisher_cap,
        platform_cap,
    )


def inverse_javascript_shaped(total, increment, publisher_cap=0, platform_cap=0):
    initial_guess = math.floor(total / (1.0 + JS_PUBLISHER_RATE + JS_PLATFORM_RATE))
    return inverse_with_arithmetic(
        total,
        increment,
        initial_guess,
        purchase_price_javascript_shaped,
        to_valid_market_price_javascript_shaped,
        calculate_single_fee_javascript_shaped,
        JS_PUBLISHER_RATE,
        JS_PLATFORM_RATE,
        lambda remainder: math.floor(remainder / (1.0 + JS_PUBLISHER_RATE)),
        lambda remainder: math.floor(remainder / (1.0 + JS_PLATFORM_RATE)),
        publisher_cap,
        platform_cap,
    )


def canonical_base_values(increment, max_total=TOTAL_HI):
    """Positive valid market prices able to participate in the bounded domain."""
    yield MARKET_MINIMUM
    yield from range(increment, max_total + 1, increment)


def arbitrary_positive_base_values(max_total=TOTAL_HI):
    """Every positive integer base_amt input in the bounded synthetic domain."""
    yield from range(MARKET_MINIMUM, max_total + 1)


def forward_reachability_for_bases(
    purchase_price,
    base_values,
    increment,
    lo=TOTAL_LO,
    hi=TOTAL_HI,
    publisher_cap=0,
    platform_cap=0,
):
    by_total = {}
    for base in base_values:
        total = purchase_price(base, increment, publisher_cap, platform_cap)
        if lo <= total <= hi and total not in by_total:
            by_total[total] = base
    return by_total


def forward_reachability_exact(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    return forward_reachability_for_bases(
        purchase_price_exact,
        canonical_base_values(increment, hi),
        increment,
        lo,
        hi,
        publisher_cap,
        platform_cap,
    )


def forward_reachability_arbitrary_exact(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    return forward_reachability_for_bases(
        purchase_price_exact,
        arbitrary_positive_base_values(hi),
        increment,
        lo,
        hi,
        publisher_cap,
        platform_cap,
    )


def forward_reachability_javascript_shaped(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    return forward_reachability_for_bases(
        purchase_price_javascript_shaped,
        canonical_base_values(increment, hi),
        increment,
        lo,
        hi,
        publisher_cap,
        platform_cap,
    )


def forward_reachability_arbitrary_javascript_shaped(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    return forward_reachability_for_bases(
        purchase_price_javascript_shaped,
        arbitrary_positive_base_values(hi),
        increment,
        lo,
        hi,
        publisher_cap,
        platform_cap,
    )


def compare_reachability_models(canonical, arbitrary, lo=TOTAL_LO, hi=TOTAL_HI):
    """Compare canonical-valid and arbitrary-positive forward reachability."""
    canonical_totals = set(canonical)
    arbitrary_totals = set(arbitrary)
    both = canonical_totals & arbitrary_totals
    canonical_only = canonical_totals - arbitrary_totals
    arbitrary_only = arbitrary_totals - canonical_totals
    totals = set(range(lo, hi + 1))
    unreachable = totals - arbitrary_totals
    first_arbitrary_only = None
    if arbitrary_only:
        total = min(arbitrary_only)
        first_arbitrary_only = {
            "total": total,
            "arbitrary_base": arbitrary[total],
            "arbitrary_base_forward_total": total,
        }
    first_canonical_only = None
    if canonical_only:
        total = min(canonical_only)
        first_canonical_only = {
            "total": total,
            "canonical_base": canonical[total],
            "canonical_base_forward_total": total,
        }
    return {
        "cases": hi - lo + 1,
        "canonical_reachable": len(canonical_totals),
        "arbitrary_reachable": len(arbitrary_totals),
        "canonical_and_arbitrary_reachable": len(both),
        "canonical_only_reachable": len(canonical_only),
        "arbitrary_only_reachable": len(arbitrary_only),
        "unreachable_either_way": len(unreachable),
        "first_arbitrary_only": first_arbitrary_only,
        "first_canonical_only": first_canonical_only,
        "first_unreachable_either_way": {"total": min(unreachable)} if unreachable else None,
    }


def compare_reachability_models_exact(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    return compare_reachability_models(
        forward_reachability_exact(increment, lo, hi, publisher_cap, platform_cap),
        forward_reachability_arbitrary_exact(increment, lo, hi, publisher_cap, platform_cap),
        lo,
        hi,
    )


def empty_reachability_summary():
    return {
        "cases": 0,
        "canonical_reachable": 0,
        "arbitrary_reachable": 0,
        "canonical_and_arbitrary_reachable": 0,
        "canonical_only_reachable": 0,
        "arbitrary_only_reachable": 0,
        "unreachable_either_way": 0,
        "first_arbitrary_only": None,
        "first_canonical_only": None,
        "first_unreachable_either_way": None,
    }


def add_reachability_result(summary, result):
    for key in (
        "cases",
        "canonical_reachable",
        "arbitrary_reachable",
        "canonical_and_arbitrary_reachable",
        "canonical_only_reachable",
        "arbitrary_only_reachable",
        "unreachable_either_way",
    ):
        summary[key] += result[key]
    for key in ("first_arbitrary_only", "first_canonical_only", "first_unreachable_either_way"):
        if summary[key] is None and result[key] is not None:
            summary[key] = result[key] | {
                "increment": result["increment"],
                "scenario": result["scenario"],
            }


def summarize_reachability_models_cap_scenarios_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    increments = list(increments)
    summary = empty_reachability_summary() | {
        "increments": len(increments),
        "scenarios_per_increment": len(cap_scenarios(increments[0])) if increments else 0,
        "per_scenario": {},
    }
    for increment in increments:
        for scenario in cap_scenarios(increment):
            result = compare_reachability_models_exact(
                increment,
                lo,
                hi,
                publisher_cap=scenario.publisher_cap,
                platform_cap=scenario.platform_cap,
            ) | {
                "increment": increment,
                "scenario": scenario.name,
                "publisher_cap": scenario.publisher_cap,
                "platform_cap": scenario.platform_cap,
            }
            summary["per_scenario"][f"{increment}:{scenario.name}"] = result
            add_reachability_result(summary, result)
    return summary


def forward_reachability_exact_and_javascript_for_bases(
    base_values,
    increment,
    lo=TOTAL_LO,
    hi=TOTAL_HI,
    publisher_cap=0,
    platform_cap=0,
):
    exact_by_total = {}
    javascript_by_total = {}
    forward_differences = 0
    first_forward_difference = None
    for base in base_values:
        exact_total = purchase_price_exact(base, increment, publisher_cap, platform_cap)
        javascript_total = purchase_price_javascript_shaped(
            base, increment, publisher_cap, platform_cap
        )
        if exact_total != javascript_total:
            forward_differences += 1
            if first_forward_difference is None:
                first_forward_difference = {
                    "base": base,
                    "exact_total": exact_total,
                    "javascript_shaped_total": javascript_total,
                }
        if lo <= exact_total <= hi and exact_total not in exact_by_total:
            exact_by_total[exact_total] = base
        if lo <= javascript_total <= hi and javascript_total not in javascript_by_total:
            javascript_by_total[javascript_total] = base
    return exact_by_total, javascript_by_total, forward_differences, first_forward_difference


def reachability_classification(total, canonical, arbitrary):
    in_canonical = total in canonical
    in_arbitrary = total in arbitrary
    if in_canonical and in_arbitrary:
        return "canonical_and_arbitrary"
    if in_canonical:
        return "canonical_only"
    if in_arbitrary:
        return "arbitrary_only"
    return "unreachable_either_way"


def compare_reachability_models_javascript_shaped_with_exact(
    increments, lo=TOTAL_LO, hi=TOTAL_HI
):
    increments = list(increments)
    comparison = {
        "increments": len(increments),
        "scenarios_per_increment": len(cap_scenarios(increments[0])) if increments else 0,
        "cases": 0,
        "base_input_cases": 0,
        "same_base_forward_differences": 0,
        "canonical_reachability_differences": 0,
        "arbitrary_reachability_differences": 0,
        "classification_differences": 0,
        "first_forward_difference": None,
        "first_classification_difference": None,
    }
    for increment in increments:
        for scenario in cap_scenarios(increment):
            exact_canonical, javascript_canonical, _, _ = (
                forward_reachability_exact_and_javascript_for_bases(
                    canonical_base_values(increment, hi),
                    increment,
                    lo,
                    hi,
                    scenario.publisher_cap,
                    scenario.platform_cap,
                )
            )
            (
                exact_arbitrary,
                javascript_arbitrary,
                forward_differences,
                first_forward_difference,
            ) = forward_reachability_exact_and_javascript_for_bases(
                arbitrary_positive_base_values(hi),
                increment,
                lo,
                hi,
                scenario.publisher_cap,
                scenario.platform_cap,
            )
            comparison["base_input_cases"] += hi - MARKET_MINIMUM + 1
            comparison["same_base_forward_differences"] += forward_differences
            if (
                comparison["first_forward_difference"] is None
                and first_forward_difference is not None
            ):
                comparison["first_forward_difference"] = first_forward_difference | {
                    "increment": increment,
                    "scenario": scenario.name,
                }
            for total in range(lo, hi + 1):
                exact_class = reachability_classification(total, exact_canonical, exact_arbitrary)
                javascript_class = reachability_classification(
                    total, javascript_canonical, javascript_arbitrary
                )
                comparison["cases"] += 1
                comparison["canonical_reachability_differences"] += (
                    total in exact_canonical
                ) != (total in javascript_canonical)
                comparison["arbitrary_reachability_differences"] += (
                    total in exact_arbitrary
                ) != (total in javascript_arbitrary)
                if exact_class != javascript_class:
                    comparison["classification_differences"] += 1
                    if comparison["first_classification_difference"] is None:
                        comparison["first_classification_difference"] = {
                            "increment": increment,
                            "scenario": scenario.name,
                            "total": total,
                            "exact_classification": exact_class,
                            "javascript_shaped_classification": javascript_class,
                            "exact_arbitrary_base": exact_arbitrary.get(total),
                            "javascript_shaped_arbitrary_base": javascript_arbitrary.get(total),
                        }
    return comparison


def result_example(result):
    return asdict(result) | {"exact": result.exact}


def evaluate_increment_exact(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    reachable = forward_reachability_exact(increment, lo, hi, publisher_cap, platform_cap)
    arbitrary_reachable = forward_reachability_arbitrary_exact(
        increment, lo, hi, publisher_cap, platform_cap
    )
    cases = hi - lo + 1
    termination = {"exact": 0, "overshot_break": 0, "loop_exhaustion": 0}
    initial_branches = empty_branch_counts()
    step_distribution = {}
    inverse_verify_exact = 0
    inverse_verify_failed = 0
    reachable_but_inverse_failed = 0
    unreachable_but_inverse_exact = 0
    unreachable_but_inverse_exact_arbitrary_reachable = 0
    unreachable_but_inverse_exact_not_arbitrary_reachable = 0
    noncanonical_exact_candidates = 0
    max_correction_steps = 0
    first_reachable_failure = None
    first_unreachable_inverse_exact = None

    for total in range(lo, hi + 1):
        result = inverse_exact(total, increment, publisher_cap, platform_cap)
        termination[result.termination] += 1
        initial_branches[result.initial_branch] += 1
        step_distribution[result.correction_steps] = step_distribution.get(result.correction_steps, 0) + 1
        max_correction_steps = max(max_correction_steps, result.correction_steps)
        if result.exact:
            inverse_verify_exact += 1
            if result.candidate != MARKET_MINIMUM and result.candidate % increment != 0:
                noncanonical_exact_candidates += 1
            if total not in reachable:
                unreachable_but_inverse_exact += 1
                if total in arbitrary_reachable:
                    unreachable_but_inverse_exact_arbitrary_reachable += 1
                else:
                    unreachable_but_inverse_exact_not_arbitrary_reachable += 1
                if first_unreachable_inverse_exact is None:
                    first_unreachable_inverse_exact = result_example(result)
        else:
            inverse_verify_failed += 1
            if total in reachable:
                reachable_but_inverse_failed += 1
                if first_reachable_failure is None:
                    first_reachable_failure = result_example(result) | {
                        "reachable_base": reachable[total],
                        "reachable_base_forward_total": purchase_price_exact(
                            reachable[total], increment, publisher_cap, platform_cap
                        ),
                    }

    forward_reachable = len(reachable)
    return {
        "increment": increment,
        "publisher_cap": publisher_cap,
        "platform_cap": platform_cap,
        "cases": cases,
        "forward_reachable": forward_reachable,
        "forward_unreachable": cases - forward_reachable,
        "inverse_verify_exact": inverse_verify_exact,
        "inverse_verify_failed": inverse_verify_failed,
        "reachable_but_inverse_failed": reachable_but_inverse_failed,
        "unreachable_but_inverse_exact": unreachable_but_inverse_exact,
        "unreachable_but_inverse_exact_arbitrary_reachable": (
            unreachable_but_inverse_exact_arbitrary_reachable
        ),
        "unreachable_but_inverse_exact_not_arbitrary_reachable": (
            unreachable_but_inverse_exact_not_arbitrary_reachable
        ),
        "noncanonical_exact_candidates": noncanonical_exact_candidates,
        "termination": termination,
        "initial_branches": initial_branches,
        "step_distribution": step_distribution,
        "max_correction_steps": max_correction_steps,
        "first_reachable_failure": first_reachable_failure,
        "first_unreachable_inverse_exact": first_unreachable_inverse_exact,
    }


def empty_exact_summary():
    return {
        "cases": 0,
        "forward_reachable": 0,
        "forward_unreachable": 0,
        "inverse_verify_exact": 0,
        "inverse_verify_failed": 0,
        "reachable_but_inverse_failed": 0,
        "unreachable_but_inverse_exact": 0,
        "unreachable_but_inverse_exact_arbitrary_reachable": 0,
        "unreachable_but_inverse_exact_not_arbitrary_reachable": 0,
        "noncanonical_exact_candidates": 0,
        "termination": {"exact": 0, "overshot_break": 0, "loop_exhaustion": 0},
        "initial_branches": empty_branch_counts(),
        "step_distribution": {},
        "max_correction_steps": 0,
    }


def add_exact_result(summary, result):
    for key in (
        "cases",
        "forward_reachable",
        "forward_unreachable",
        "inverse_verify_exact",
        "inverse_verify_failed",
        "reachable_but_inverse_failed",
        "unreachable_but_inverse_exact",
        "unreachable_but_inverse_exact_arbitrary_reachable",
        "unreachable_but_inverse_exact_not_arbitrary_reachable",
        "noncanonical_exact_candidates",
    ):
        summary[key] += result[key]
    for key in summary["termination"]:
        summary["termination"][key] += result["termination"][key]
    for key in summary["initial_branches"]:
        summary["initial_branches"][key] += result["initial_branches"][key]
    for steps, count in result["step_distribution"].items():
        summary["step_distribution"][steps] = summary["step_distribution"].get(steps, 0) + count
    summary["max_correction_steps"] = max(
        summary["max_correction_steps"], result["max_correction_steps"]
    )


def summarize_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    increments = list(increments)
    summary = empty_exact_summary() | {"increments": len(increments), "per_increment": {}}
    for increment in increments:
        result = evaluate_increment_exact(increment, lo, hi)
        summary["per_increment"][increment] = result
        add_exact_result(summary, result)
    return summary


def summarize_cap_scenarios_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    increments = list(increments)
    summary = empty_exact_summary() | {
        "increments": len(increments),
        "scenarios_per_increment": len(cap_scenarios(increments[0])) if increments else 0,
        "per_scenario": {},
    }
    for increment in increments:
        for scenario in cap_scenarios(increment):
            result = evaluate_increment_exact(
                increment,
                lo,
                hi,
                publisher_cap=scenario.publisher_cap,
                platform_cap=scenario.platform_cap,
            )
            result = result | {"scenario": scenario.name}
            summary["per_scenario"][f"{increment}:{scenario.name}"] = result
            add_exact_result(summary, result)
    return summary


def compare_javascript_shaped_with_exact(
    increments, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    comparison = {
        "cases": 0,
        "initial_guess_differences": 0,
        "step_or_termination_differences": 0,
        "candidate_differences": 0,
        "exactness_outcome_differences": 0,
        "same_base_forward_differences": 0,
        "first_exactness_outcome_difference": None,
    }
    for increment in increments:
        for base in canonical_base_values(increment, hi):
            if purchase_price_javascript_shaped(base, increment, publisher_cap, platform_cap) != purchase_price_exact(
                base, increment, publisher_cap, platform_cap
            ):
                comparison["same_base_forward_differences"] += 1
        for total in range(lo, hi + 1):
            js_result = inverse_javascript_shaped(total, increment, publisher_cap, platform_cap)
            exact_result = inverse_exact(total, increment, publisher_cap, platform_cap)
            comparison["cases"] += 1
            comparison["initial_guess_differences"] += js_result.initial_guess != exact_result.initial_guess
            comparison["step_or_termination_differences"] += (
                js_result.correction_steps != exact_result.correction_steps
                or js_result.termination != exact_result.termination
            )
            comparison["candidate_differences"] += js_result.candidate != exact_result.candidate
            exactness_differs = js_result.exact != exact_result.exact
            comparison["exactness_outcome_differences"] += exactness_differs
            if exactness_differs and comparison["first_exactness_outcome_difference"] is None:
                comparison["first_exactness_outcome_difference"] = {
                    "exact": result_example(exact_result),
                    "javascript_shaped": result_example(js_result),
                }
    return comparison


def compare_cap_scenarios_with_exact(increments, lo=TOTAL_LO, hi=TOTAL_HI):
    increments = list(increments)
    comparison = {
        "increments": len(increments),
        "scenarios_per_increment": len(cap_scenarios(increments[0])) if increments else 0,
        "cases": 0,
        "initial_guess_differences": 0,
        "step_or_termination_differences": 0,
        "candidate_differences": 0,
        "exactness_outcome_differences": 0,
        "same_base_forward_differences": 0,
        "first_exactness_outcome_difference": None,
    }
    for increment in increments:
        for scenario in cap_scenarios(increment):
            part = compare_javascript_shaped_with_exact(
                (increment,),
                lo,
                hi,
                publisher_cap=scenario.publisher_cap,
                platform_cap=scenario.platform_cap,
            )
            for key in (
                "cases",
                "initial_guess_differences",
                "step_or_termination_differences",
                "candidate_differences",
                "exactness_outcome_differences",
                "same_base_forward_differences",
            ):
                comparison[key] += part[key]
            if (
                comparison["first_exactness_outcome_difference"] is None
                and part["first_exactness_outcome_difference"] is not None
            ):
                comparison["first_exactness_outcome_difference"] = part[
                    "first_exactness_outcome_difference"
                ] | {"scenario": scenario.name, "increment": increment}
    return comparison


def empty_javascript_comparison():
    return {
        "cases": 0,
        "initial_guess_differences": 0,
        "step_or_termination_differences": 0,
        "candidate_differences": 0,
        "exactness_outcome_differences": 0,
        "same_base_forward_differences": 0,
        "first_exactness_outcome_difference": None,
    }


def add_javascript_comparison(summary, result):
    for key in (
        "cases",
        "initial_guess_differences",
        "step_or_termination_differences",
        "candidate_differences",
        "exactness_outcome_differences",
        "same_base_forward_differences",
    ):
        summary[key] += result[key]
    if (
        summary["first_exactness_outcome_difference"] is None
        and result["first_exactness_outcome_difference"] is not None
    ):
        summary["first_exactness_outcome_difference"] = result[
            "first_exactness_outcome_difference"
        ]


def evaluate_increment_exact_with_javascript_comparison(
    increment, lo=TOTAL_LO, hi=TOTAL_HI, publisher_cap=0, platform_cap=0
):
    """Evaluate exact and JavaScript-shaped inversion once per synthetic case."""
    reachable = forward_reachability_exact(increment, lo, hi, publisher_cap, platform_cap)
    arbitrary_reachable = forward_reachability_arbitrary_exact(
        increment, lo, hi, publisher_cap, platform_cap
    )
    cases = hi - lo + 1
    termination = {"exact": 0, "overshot_break": 0, "loop_exhaustion": 0}
    initial_branches = empty_branch_counts()
    step_distribution = {}
    inverse_verify_exact = 0
    inverse_verify_failed = 0
    reachable_but_inverse_failed = 0
    unreachable_but_inverse_exact = 0
    unreachable_but_inverse_exact_arbitrary_reachable = 0
    unreachable_but_inverse_exact_not_arbitrary_reachable = 0
    noncanonical_exact_candidates = 0
    max_correction_steps = 0
    first_reachable_failure = None
    first_unreachable_inverse_exact = None
    comparison = empty_javascript_comparison()

    for base in canonical_base_values(increment, hi):
        if purchase_price_javascript_shaped(base, increment, publisher_cap, platform_cap) != purchase_price_exact(
            base, increment, publisher_cap, platform_cap
        ):
            comparison["same_base_forward_differences"] += 1

    for total in range(lo, hi + 1):
        exact_result = inverse_exact(total, increment, publisher_cap, platform_cap)
        js_result = inverse_javascript_shaped(total, increment, publisher_cap, platform_cap)

        termination[exact_result.termination] += 1
        initial_branches[exact_result.initial_branch] += 1
        step_distribution[exact_result.correction_steps] = (
            step_distribution.get(exact_result.correction_steps, 0) + 1
        )
        max_correction_steps = max(max_correction_steps, exact_result.correction_steps)
        if exact_result.exact:
            inverse_verify_exact += 1
            if exact_result.candidate != MARKET_MINIMUM and exact_result.candidate % increment != 0:
                noncanonical_exact_candidates += 1
            if total not in reachable:
                unreachable_but_inverse_exact += 1
                if total in arbitrary_reachable:
                    unreachable_but_inverse_exact_arbitrary_reachable += 1
                else:
                    unreachable_but_inverse_exact_not_arbitrary_reachable += 1
                if first_unreachable_inverse_exact is None:
                    first_unreachable_inverse_exact = result_example(exact_result)
        else:
            inverse_verify_failed += 1
            if total in reachable:
                reachable_but_inverse_failed += 1
                if first_reachable_failure is None:
                    first_reachable_failure = result_example(exact_result) | {
                        "reachable_base": reachable[total],
                        "reachable_base_forward_total": purchase_price_exact(
                            reachable[total], increment, publisher_cap, platform_cap
                        ),
                    }

        comparison["cases"] += 1
        comparison["initial_guess_differences"] += js_result.initial_guess != exact_result.initial_guess
        comparison["step_or_termination_differences"] += (
            js_result.correction_steps != exact_result.correction_steps
            or js_result.termination != exact_result.termination
        )
        comparison["candidate_differences"] += js_result.candidate != exact_result.candidate
        exactness_differs = js_result.exact != exact_result.exact
        comparison["exactness_outcome_differences"] += exactness_differs
        if exactness_differs and comparison["first_exactness_outcome_difference"] is None:
            comparison["first_exactness_outcome_difference"] = {
                "exact": result_example(exact_result),
                "javascript_shaped": result_example(js_result),
            }

    forward_reachable = len(reachable)
    exact_summary = {
        "increment": increment,
        "publisher_cap": publisher_cap,
        "platform_cap": platform_cap,
        "cases": cases,
        "forward_reachable": forward_reachable,
        "forward_unreachable": cases - forward_reachable,
        "inverse_verify_exact": inverse_verify_exact,
        "inverse_verify_failed": inverse_verify_failed,
        "reachable_but_inverse_failed": reachable_but_inverse_failed,
        "unreachable_but_inverse_exact": unreachable_but_inverse_exact,
        "unreachable_but_inverse_exact_arbitrary_reachable": (
            unreachable_but_inverse_exact_arbitrary_reachable
        ),
        "unreachable_but_inverse_exact_not_arbitrary_reachable": (
            unreachable_but_inverse_exact_not_arbitrary_reachable
        ),
        "noncanonical_exact_candidates": noncanonical_exact_candidates,
        "termination": termination,
        "initial_branches": initial_branches,
        "step_distribution": step_distribution,
        "max_correction_steps": max_correction_steps,
        "first_reachable_failure": first_reachable_failure,
        "first_unreachable_inverse_exact": first_unreachable_inverse_exact,
    }
    return exact_summary, comparison


def _analyze_uncapped_increment_worker(task):
    increment, lo, hi = task
    return evaluate_increment_exact_with_javascript_comparison(increment, lo, hi)


def _analyze_cap_scenario_worker(task):
    increment, lo, hi, publisher_cap, platform_cap = task
    return evaluate_increment_exact_with_javascript_comparison(
        increment, lo, hi, publisher_cap, platform_cap
    )


def resolve_worker_count(task_count, workers=None):
    if workers is None:
        workers = min(8, os.cpu_count() or 1)
    workers = int(workers)
    if workers < 1:
        raise ValueError("workers must be a positive integer")
    if task_count == 0:
        return 1
    return max(1, min(workers, task_count))


def run_analysis_tasks(worker, tasks, workers=None):
    tasks = list(tasks)
    worker_count = resolve_worker_count(len(tasks), workers)
    if worker_count == 1:
        return [worker(task) for task in tasks]
    with ProcessPoolExecutor(max_workers=worker_count) as executor:
        return list(executor.map(worker, tasks, chunksize=1))


def analyze_uncapped_increments(increments, lo=TOTAL_LO, hi=TOTAL_HI, workers=None):
    """Analyze increments in input order, optionally with deterministic process shards."""
    increments = list(increments)
    tasks = [(increment, lo, hi) for increment in increments]
    parts = run_analysis_tasks(_analyze_uncapped_increment_worker, tasks, workers)
    exact_summary = empty_exact_summary() | {
        "increments": len(increments),
        "per_increment": {},
    }
    comparison = empty_javascript_comparison()
    for increment, (exact_result, comparison_part) in zip(increments, parts):
        exact_summary["per_increment"][increment] = exact_result
        add_exact_result(exact_summary, exact_result)
        add_javascript_comparison(comparison, comparison_part)
    return {"exact": exact_summary, "comparison": comparison}


def analyze_cap_scenarios(increments, lo=TOTAL_LO, hi=TOTAL_HI, workers=None):
    """Analyze increment/cap tasks in enumeration order with deterministic merging."""
    increments = list(increments)
    tasks = []
    for increment in increments:
        for scenario in cap_scenarios(increment):
            tasks.append((increment, lo, hi, scenario.publisher_cap, scenario.platform_cap))
    parts = run_analysis_tasks(_analyze_cap_scenario_worker, tasks, workers)
    scenario_count = len(cap_scenarios(increments[0])) if increments else 0
    exact_summary = empty_exact_summary() | {
        "increments": len(increments),
        "scenarios_per_increment": scenario_count,
        "per_scenario": {},
    }
    comparison = {
        "increments": len(increments),
        "scenarios_per_increment": scenario_count,
    } | empty_javascript_comparison()

    task_index = 0
    for increment in increments:
        for scenario in cap_scenarios(increment):
            exact_result, comparison_part = parts[task_index]
            task_index += 1
            exact_result = exact_result | {"scenario": scenario.name}
            exact_summary["per_scenario"][f"{increment}:{scenario.name}"] = exact_result
            add_exact_result(exact_summary, exact_result)
            add_javascript_comparison(comparison, comparison_part)
            if (
                comparison["first_exactness_outcome_difference"] is not None
                and "scenario" not in comparison["first_exactness_outcome_difference"]
            ):
                comparison["first_exactness_outcome_difference"] = comparison[
                    "first_exactness_outcome_difference"
                ] | {"scenario": scenario.name, "increment": increment}
    return {"exact": exact_summary, "comparison": comparison}


def combine_uncapped_exact_summaries(increments, systematic_analysis, oversize_analysis):
    increments = list(increments)
    summary = empty_exact_summary() | {"increments": len(increments), "per_increment": {}}
    oversize = set(OVERSIZE_INCREMENTS)
    for increment in increments:
        source = oversize_analysis if increment in oversize else systematic_analysis
        result = source["exact"]["per_increment"][increment]
        summary["per_increment"][increment] = result
        add_exact_result(summary, result)
    return summary


def positive_base_named_example(total, increment, publisher_cap=0, platform_cap=0):
    canonical = forward_reachability_exact(
        increment, publisher_cap=publisher_cap, platform_cap=platform_cap
    )
    arbitrary = forward_reachability_arbitrary_exact(
        increment, publisher_cap=publisher_cap, platform_cap=platform_cap
    )
    result = inverse_exact(total, increment, publisher_cap, platform_cap)
    return {
        "total": total,
        "increment": increment,
        "publisher_cap": publisher_cap,
        "platform_cap": platform_cap,
        "classification": reachability_classification(total, canonical, arbitrary),
        "canonical_reachable": total in canonical,
        "arbitrary_reachable": total in arbitrary,
        "arbitrary_base": arbitrary.get(total),
        "arbitrary_base_forward_total": (
            purchase_price_exact(arbitrary[total], increment, publisher_cap, platform_cap)
            if total in arbitrary
            else None
        ),
        "inverse": result_example(result),
        "inverse_candidate_is_canonical": (
            result.candidate == MARKET_MINIMUM or result.candidate % increment == 0
        ),
    }


def named_examples():
    examples = {}
    for increment, total in ((2, 82), (40, 120), (100, 300), (1000, 3000)):
        result = inverse_exact(total, increment)
        examples[f"uncapped_increment_{increment}_total_{total}"] = result_example(result) | {
            "increment_base_forward_total": purchase_price_exact(increment, increment),
        }
    capped_examples = (
        (10, 31, 0, 1, "platform_only_reachable_miss"),
        (10, 51, 1, 0, "publisher_only_reachable_miss"),
        (10, 32, 1, 1, "both_capped_exact"),
        (2, 42, 1, 0, "publisher_only_noncanonical_exact"),
        (2, 34, 3, 2, "mixed_caps_reachable_miss"),
        (39, 79, 39, 39, "both_capped_low_base_miss"),
        (40, 42, 40, 40, "both_capped_negative_intermediate_exact"),
    )
    for increment, total, publisher_cap, platform_cap, label in capped_examples:
        result = inverse_exact(total, increment, publisher_cap, platform_cap)
        examples[label] = result_example(result)
    exact_float = inverse_exact(419, 11, publisher_cap=0, platform_cap=1)
    js_float = inverse_javascript_shaped(419, 11, publisher_cap=0, platform_cap=1)
    examples["platform_cap_float_exactness_difference"] = {
        "exact": result_example(exact_float),
        "javascript_shaped": result_example(js_float),
    }
    examples["uncapped_increment_2_total_22_arbitrary_only"] = positive_base_named_example(22, 2)
    examples["uncapped_increment_2_total_5_unreachable_either_way"] = positive_base_named_example(5, 2)
    examples["publisher_only_increment_2_total_42_noncanonical_inverse_candidate"] = (
        positive_base_named_example(42, 2, publisher_cap=1, platform_cap=0)
    )
    return examples


def selected_cap_scenario_rows(cap_summary):
    selected_increments = (2, 3, 10, 20, 39, 40, 100, 1000)
    return {
        key: cap_summary["per_scenario"][key]
        for key in cap_summary["per_scenario"]
        if int(key.split(":", 1)[0]) in selected_increments
    }


def build_report(workers=None, *, exhaustive=False):
    systematic = SYSTEMATIC_INCREMENTS if exhaustive else range(2, 5)
    oversize = OVERSIZE_INCREMENTS if exhaustive else ()
    hi = TOTAL_HI if exhaustive else 200
    increments = tuple(systematic) + oversize
    systematic_analysis = analyze_uncapped_increments(systematic, hi=hi, workers=workers)
    oversize_analysis = analyze_uncapped_increments(oversize, hi=hi, workers=workers)
    exact_systematic = systematic_analysis["exact"]
    exact_with_oversize = combine_uncapped_exact_summaries(
        increments,
        systematic_analysis,
        oversize_analysis,
    )
    comparison = systematic_analysis["comparison"]
    cap_analysis = analyze_cap_scenarios(increments, hi=hi, workers=workers)
    cap_summary = cap_analysis["exact"]
    cap_comparison = cap_analysis["comparison"]
    positive_base_reachability = summarize_reachability_models_cap_scenarios_exact(
        increments, hi=hi
    )
    positive_base_comparison = compare_reachability_models_javascript_shaped_with_exact(
        increments, hi=hi
    )
    selected = [
        "2", "3", "4", "5", "10", "20", "39", "40",
        "50", "100", "101", "200", "500", "1000", "5000", "10000",
    ]
    return {
        "python_version": platform.python_version(),
        "domain": {
            "buyer_total_minor_units": [TOTAL_LO, hi],
            "systematic_increments": [systematic.start, systematic.stop - 1],
            "oversize_increments": list(oversize),
            "market_minimum": MARKET_MINIMUM,
            "publisher_rate": "1/10",
            "platform_rate": "1/20",
            "cap_scenarios": [scenario.name for scenario in cap_scenarios(2)],
            "caps": "synthetic positive fixtures plus uncapped control; no real provider values",
        },
        "exact_systematic": {k: v for k, v in exact_systematic.items() if k != "per_increment"},
        "exact_with_oversize": {k: v for k, v in exact_with_oversize.items() if k != "per_increment"},
        "selected_increments": {
            key: exact_with_oversize["per_increment"][int(key)] for key in selected if int(key) in increments
        },
        "javascript_shaped_vs_exact_systematic": comparison,
        "cap_branch_exact": {
            key: value for key, value in cap_summary.items() if key != "per_scenario"
        },
        "selected_cap_scenarios": selected_cap_scenario_rows(cap_summary),
        "cap_branch_javascript_shaped_vs_exact": cap_comparison,
        "positive_base_reachability_exact": {
            key: value
            for key, value in positive_base_reachability.items()
            if key != "per_scenario"
        },
        "selected_positive_base_reachability": selected_cap_scenario_rows(
            positive_base_reachability
        ),
        "positive_base_reachability_javascript_shaped_vs_exact": positive_base_comparison,
        "named_examples": named_examples(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exhaustive", action="store_true", help="run the full finite matrix")
    parser.add_argument("--workers", type=int, help="positive worker count")
    args = parser.parse_args()
    if args.workers is not None and args.workers < 1:
        parser.error("--workers must be positive")
    workers = args.workers if args.workers is not None else (None if args.exhaustive else 1)
    json.dump(build_report(workers, exhaustive=args.exhaustive), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
