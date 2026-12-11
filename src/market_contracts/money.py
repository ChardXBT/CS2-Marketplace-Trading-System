"""Exact minor-unit money, fee inversion, and conservative confidence pricing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re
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
        # Decimal multiplication uses the caller's precision. Work on the
        # coefficient and exponent directly so no significant digit is lost.
        if decimal_value.is_zero():
            return cls(0, currency, exponent)
        _, digits, power = decimal_value.as_tuple()
        shift = power + exponent
        if shift < 0:
            if any(digits[shift:]):
                raise ValueError("major amount has fractional minor units")
            digits = digits[:shift]
            shift = 0
        if len(digits) + shift > 4096:
            raise ValueError("major amount exceeds the conversion limit")
        coefficient = int(Decimal((0, digits, 0)))
        return cls(coefficient * 10**shift, currency, exponent)


def _aware(value: datetime) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


@dataclass(frozen=True)
class MoneyObservation:
    """A single source field and its verified canonical amount."""

    amount: MinorMoney
    provider_interface: str
    interface_version: str
    field_name: str
    raw_value: str | int
    raw_unit: str
    price_type: str
    observed_at: datetime
    quantity_basis: str
    item_identity: str

    def __post_init__(self) -> None:
        if not isinstance(self.amount, MinorMoney) or not _aware(self.observed_at):
            raise ValueError("canonical money and a timezone-aware timestamp are required")
        for value in (self.provider_interface, self.interface_version, self.field_name, self.item_identity):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("source interface, version, field and item identity are required")
        if self.price_type not in ("ask", "bid", "completed_sale", "reference", "payout_estimate"):
            raise ValueError("unknown price type")
        if self.quantity_basis not in ("per_item", "total"):
            raise ValueError("unknown quantity basis")
        if self.raw_unit == "major_units":
            if not isinstance(self.raw_value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", self.raw_value):
                raise ValueError("major units require unsigned decimal text")
            normalized = MinorMoney.from_major(self.raw_value, self.amount.currency, self.amount.exponent)
        elif self.raw_unit == "minor_units":
            normalized = MinorMoney(self.raw_value, self.amount.currency, self.amount.exponent)
        else:
            raise ValueError("unknown raw unit")
        if normalized != self.amount:
            raise ValueError("raw units contradict canonical money")

    def comparable_amounts(
        self, other: MoneyObservation, *, now: datetime, max_age: timedelta = timedelta(hours=1)
    ) -> tuple[int, int]:
        if not isinstance(other, MoneyObservation) or not _aware(now):
            raise ValueError("comparison requires two observations and an aware clock")
        if not isinstance(max_age, timedelta) or max_age < timedelta():
            raise ValueError("max_age must be a non-negative duration")
        for item in (self, other):
            age = now.astimezone(timezone.utc) - item.observed_at.astimezone(timezone.utc)
            if not timedelta() <= age <= max_age:
                raise ValueError("stale or future observation")
        if (self.item_identity, self.price_type, self.quantity_basis, self.amount.currency, self.amount.exponent) != (
            other.item_identity, other.price_type, other.quantity_basis, other.amount.currency, other.amount.exponent
        ):
            raise ValueError("incompatible item, price type, quantity basis or currency")
        if (self.provider_interface, self.interface_version, self.field_name) == (
            other.provider_interface, other.interface_version, other.field_name
        ) and self.raw_unit != other.raw_unit:
            raise ValueError("contradictory units for the same versioned field")
        return self.amount.amount_minor, other.amount.amount_minor

    def to_dict(self) -> dict:
        return {
            "amount_minor": str(self.amount.amount_minor), "currency": self.amount.currency,
            "exponent": self.amount.exponent, "provider_interface": self.provider_interface,
            "interface_version": self.interface_version, "field_name": self.field_name,
            "raw_value": str(self.raw_value), "raw_unit": self.raw_unit, "price_type": self.price_type,
            "observed_at": self.observed_at.isoformat(), "quantity_basis": self.quantity_basis,
            "item_identity": self.item_identity,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> MoneyObservation:
        def unsigned(text: str) -> int:
            if not isinstance(text, str) or not re.fullmatch(r"0|[1-9][0-9]*", text):
                raise ValueError("minor units must be unsigned decimal strings")
            return int(text)

        if not isinstance(payload, dict):
            raise ValueError("observation must be an object")
        data = payload.copy()
        try:
            amount = MinorMoney(unsigned(data.pop("amount_minor")), data.pop("currency"), data.pop("exponent"))
            if data["raw_unit"] == "minor_units":
                data["raw_value"] = unsigned(data["raw_value"])
            data["observed_at"] = datetime.fromisoformat(data["observed_at"])
            return cls(amount=amount, **data)
        except (KeyError, TypeError) as exc:
            raise ValueError("invalid observation fields") from exc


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
    market_minimum_minor: int = 1
    price_increment_minor: int = 1

    def __post_init__(self) -> None:
        if not _valid_currency(self.currency):
            raise ValueError("currency must be an uppercase ISO 4217 code")
        if not isinstance(self.components, tuple) or any(not isinstance(component, FeeComponent) for component in self.components):
            raise ValueError("components must be FeeComponent instances")
        for value in (self.market_minimum_minor, self.price_increment_minor):
            if type(value) is not int or value <= 0:
                raise ValueError("market minimum and price increment must be positive integers")
        component_ids = [component.component_id for component in self.components]
        if len(component_ids) != len(set(component_ids)):
            raise ValueError("fee component ids must be unique")

    def _fee(self, component: FeeComponent, base_minor: int) -> int:
        # Each component rounds independently. A disabled fee stays zero.
        raw = max(component.minimum_minor, base_minor * component.rate_numerator // component.rate_denominator)
        if raw:
            step = self.price_increment_minor
            if raw <= self.market_minimum_minor:
                raw = self.market_minimum_minor
            else:
                raw = max(step, ((2 * raw + step) // (2 * step)) * step, self.market_minimum_minor)
        return min(raw, component.cap_minor) if component.cap_minor is not None else raw

    def total_for(self, base_minor: int) -> FeeResult:
        if type(base_minor) is not int or base_minor < self.market_minimum_minor:
            raise ValueError("base must meet the market minimum")
        if base_minor != self.market_minimum_minor and base_minor % self.price_increment_minor:
            raise ValueError("noncanonical base")
        fees = {component.component_id: self._fee(component, base_minor) for component in self.components}
        return FeeResult(base_minor, fees, base_minor + sum(fees.values()))

    def invert(self, buyer_total_minor: int) -> InversionResult:
        if type(buyer_total_minor) is not int or buyer_total_minor < 0:
            raise ValueError("buyer_total_minor must be a non-negative integer")
        # Search only canonical bases. The minimum is also a candidate when
        # it is not a multiple of the increment.
        candidate = self.market_minimum_minor
        step = self.price_increment_minor
        low, high = candidate // step + 1, buyer_total_minor // step
        while low <= high:
            middle = (low + high) // 2
            if self.total_for(middle * step).total_minor <= buyer_total_minor:
                candidate = middle * step
                low = middle + 1
            else:
                high = middle - 1
        forward = self.total_for(candidate).total_minor
        return InversionResult(buyer_total_minor, candidate, forward, forward == buyer_total_minor)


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
    fee_schedule: FeeSchedule | None = None,
    fee_rate_numerator: int = 0,
    fee_rate_denominator: int = 1,
    minimum_comparables: int = 5,
    max_age: timedelta = timedelta(hours=1),
) -> ConfidencePrice:
    now = datetime.now(timezone.utc) if now is None else now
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
    if fee_schedule is not None and (
        not isinstance(fee_schedule, FeeSchedule) or (fee_rate_numerator, fee_rate_denominator) != (0, 1)
    ):
        raise ValueError("use either a schedule or an integer fee ratio")
    if not isinstance(max_age, timedelta) or max_age < timedelta():
        raise ValueError("max_age must be a non-negative duration")
    if not _aware(observed_at) or not _aware(now):
        raise ValueError("timestamps must include a timezone")
    try:
        values = tuple(prices_minor)
    except TypeError as exc:
        raise ValueError("prices must be an iterable") from exc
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
    ordered = sorted(values)
    middle = len(ordered) // 2
    twice_median = ordered[middle] + ordered[(len(ordered) - 1) // 2]
    if twice_median % 2:
        return ConfidencePrice(False, None, None, len(values), liquidity, age, 0.0, ("fractional_median",))
    gross = twice_median // 2
    if fee_schedule is None:
        # The legacy ratio has no currency metadata. XXX denotes no currency.
        fee_schedule = FeeSchedule("XXX", (FeeComponent("ratio", fee_rate_numerator, fee_rate_denominator),))
    inverse = fee_schedule.invert(gross)
    if not inverse.exact:
        return ConfidencePrice(False, gross, None, len(values), liquidity, age, 0.0, ("unreachable_total",))
    net = inverse.candidate_base_minor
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
