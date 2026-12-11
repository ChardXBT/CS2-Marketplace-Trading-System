"""Exact minor-unit money, fee inversion, and conservative confidence pricing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Iterable


@dataclass(frozen=True)
class MinorMoney:
    amount_minor: int
    currency: str
    exponent: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.amount_minor, int) or isinstance(self.amount_minor, bool) or self.amount_minor < 0:
            raise ValueError("amount_minor must be a non-negative integer")
        if not _valid_currency(self.currency):
            raise ValueError("currency must be an uppercase ISO 4217 code")
        if not isinstance(self.exponent, int) or isinstance(self.exponent, bool) or not 0 <= self.exponent <= 9:
            raise ValueError("exponent must be between 0 and 9")

    @classmethod
    def from_major(cls, value: str | Decimal, currency: str, exponent: int = 2) -> "MinorMoney":
        if not isinstance(value, (str, Decimal)):
            raise ValueError("major amount must be decimal text or an exact Decimal")
        if not isinstance(exponent, int) or isinstance(exponent, bool) or not 0 <= exponent <= 9:
            raise ValueError("exponent must be between 0 and 9")
        try:
            decimal_value = value if isinstance(value, Decimal) else Decimal(value)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("major amount must be decimal text") from exc
        if not decimal_value.is_finite() or decimal_value < 0:
            raise ValueError("major amount must be finite and non-negative")
        scaled = decimal_value * (10**exponent)
        if scaled != scaled.to_integral_value():
            raise ValueError("major amount has fractional minor units")
        return cls(int(scaled), currency, exponent)


@dataclass(frozen=True)
class FeeComponent:
    component_id: str
    rate_numerator: int
    rate_denominator: int
    minimum_minor: int = 0
    cap_minor: int | None = None

    def __post_init__(self) -> None:
        integer_fields = (
            ("rate_numerator", self.rate_numerator),
            ("rate_denominator", self.rate_denominator),
            ("minimum_minor", self.minimum_minor),
        )
        if self.cap_minor is not None:
            integer_fields += (("cap_minor", self.cap_minor),)
        if not isinstance(self.component_id, str) or not self.component_id.strip():
            raise ValueError("fee component id must be a non-empty string")
        for name, value in integer_fields:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{name} must be an integer")
        if self.rate_numerator < 0 or self.rate_denominator <= 0:
            raise ValueError("invalid fee component rate")
        if self.minimum_minor < 0 or (self.cap_minor is not None and self.cap_minor < 0):
            raise ValueError("fee minimum and cap must be non-negative")

    def calculate(self, base_minor: int) -> int:
        fee = max(self.minimum_minor, (base_minor * self.rate_numerator) // self.rate_denominator)
        return min(fee, self.cap_minor) if self.cap_minor is not None else fee


@dataclass(frozen=True)
class FeeResult:
    base_minor: int
    fees_minor: dict[str, int]
    total_minor: int


@dataclass(frozen=True)
class InversionResult:
    buyer_total_minor: int
    candidate_base_minor: int
    forward_total_minor: int
    exact: bool


@dataclass(frozen=True)
class FeeSchedule:
    currency: str
    components: tuple[FeeComponent, ...]
    version: str = "unversioned"

    def __post_init__(self) -> None:
        if not _valid_currency(self.currency):
            raise ValueError("currency must be an uppercase ISO 4217 code")
        if not isinstance(self.components, tuple) or any(not isinstance(component, FeeComponent) for component in self.components):
            raise ValueError("components must be FeeComponent instances")
        component_ids = [component.component_id for component in self.components]
        if len(component_ids) != len(set(component_ids)):
            raise ValueError("fee component ids must be unique")

    def total_for(self, base_minor: int) -> FeeResult:
        if not isinstance(base_minor, int) or isinstance(base_minor, bool) or base_minor < 0:
            raise ValueError("base_minor must be a non-negative integer")
        fees = {component.component_id: component.calculate(base_minor) for component in self.components}
        return FeeResult(base_minor, fees, base_minor + sum(fees.values()))

    def invert(self, buyer_total_minor: int) -> InversionResult:
        if not isinstance(buyer_total_minor, int) or isinstance(buyer_total_minor, bool) or buyer_total_minor < 0:
            raise ValueError("buyer_total_minor must be a non-negative integer")
        low, high = 0, buyer_total_minor
        while low <= high:
            middle = (low + high) // 2
            total = self.total_for(middle).total_minor
            if total == buyer_total_minor:
                return InversionResult(buyer_total_minor, middle, total, True)
            if total < buyer_total_minor:
                low = middle + 1
            else:
                high = middle - 1
        candidate = max(0, high)
        return InversionResult(
            buyer_total_minor,
            candidate,
            self.total_for(candidate).total_minor,
            False,
        )


@dataclass(frozen=True)
class ConfidencePrice:
    accepted: bool
    gross_minor: int | None
    net_minor: int | None
    comparable_count: int
    liquidity: int
    age: timedelta
    confidence: float
    reasons: tuple[str, ...]


def confidence_price(
    prices_minor: Iterable[int],
    liquidity: int,
    observed_at: datetime,
    *,
    now: datetime | None = None,
    fee_rate_numerator: int = 0,
    fee_rate_denominator: int = 1,
    minimum_comparables: int = 5,
    max_age: timedelta = timedelta(hours=1),
) -> ConfidencePrice:
    now = now or datetime.now(timezone.utc)
    if (
        not isinstance(fee_rate_numerator, int)
        or isinstance(fee_rate_numerator, bool)
        or not isinstance(fee_rate_denominator, int)
        or isinstance(fee_rate_denominator, bool)
        or fee_rate_numerator < 0
        or fee_rate_denominator <= 0
    ):
        raise ValueError("fee rate must use a non-negative integer numerator and positive integer denominator")
    if (
        not isinstance(minimum_comparables, int)
        or isinstance(minimum_comparables, bool)
        or minimum_comparables <= 0
        or not isinstance(liquidity, int)
        or isinstance(liquidity, bool)
    ):
        raise ValueError("minimum_comparables must be a positive integer and liquidity must be an integer")
    if observed_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    values = tuple(prices_minor)
    age = now.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)
    reasons: list[str] = []
    if len(values) < minimum_comparables:
        reasons.append("thin_comparables")
    if liquidity <= 0:
        reasons.append("no_liquidity")
    if age < timedelta(0) or age > max_age:
        reasons.append("stale_source")
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values):
        reasons.append("invalid_comparable")
    if reasons:
        return ConfidencePrice(False, None, None, len(values), liquidity, age, 0.0, tuple(reasons))
    gross = int(median(values))
    net = gross - (gross * fee_rate_numerator // fee_rate_denominator)
    confidence = min(1.0, 0.5 + min(len(values), 20) / 40 + min(liquidity, 20) / 40)
    return ConfidencePrice(True, gross, net, len(values), liquidity, age, confidence, ())


def _valid_currency(currency: object) -> bool:
    return (
        isinstance(currency, str)
        and currency.isascii()
        and len(currency) == 3
        and currency.isalpha()
        and currency.upper() == currency
    )
