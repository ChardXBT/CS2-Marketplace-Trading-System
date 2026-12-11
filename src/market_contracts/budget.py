"""Provider/account request budgets with fail-closed block handling."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str
    remaining: int | None


@dataclass
class ProviderBudget:
    provider: str
    account_id: str
    remaining: int | None = None
    retry_after_until: datetime | None = None
    cache_ttl_until: datetime | None = None
    circuit: str = "closed"
    last_status: int | None = None
    updated_at: datetime | None = None
    metadata: dict[str, str] = field(default_factory=dict)

    def admit(self, now: datetime, cost: int = 1) -> BudgetDecision:
        now = _utc(now)
        if cost <= 0:
            raise ValueError("cost must be positive")
        if self.circuit == "blocked":
            return BudgetDecision(False, "provider_blocked", self.remaining)
        if self.retry_after_until and now < self.retry_after_until:
            return BudgetDecision(False, "retry_after", self.remaining)
        if self.remaining is not None and self.remaining < cost:
            return BudgetDecision(False, "budget_exhausted", self.remaining)
        if self.remaining is not None:
            self.remaining -= cost
        return BudgetDecision(True, "admitted", self.remaining)

    def record_response(self, status_code: int, headers: dict[str, str], now: datetime) -> None:
        now = _utc(now)
        self.last_status = status_code
        self.updated_at = now
        remaining = _header(headers, "x-ratelimit-remaining")
        if remaining is not None and remaining.isdigit():
            self.remaining = int(remaining)
        retry_after = _header(headers, "retry-after")
        if retry_after:
            self.retry_after_until = now + _retry_after(retry_after)
        cache_control = _header(headers, "cache-control")
        if cache_control and "max-age=" in cache_control:
            max_age = cache_control.split("max-age=", 1)[1].split(",", 1)[0].strip()
            if max_age.isdigit():
                self.cache_ttl_until = now + timedelta(seconds=int(max_age))
        provider_block = _header(headers, "x-provider-block")
        if status_code in {401, 403} or provider_block or _header(headers, "captcha"):
            self.circuit = "blocked"
        elif status_code == 429:
            self.circuit = "rate_limited"
        elif 200 <= status_code < 300:
            self.circuit = "closed"

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "account_id": self.account_id,
            "remaining": self.remaining,
            "retry_after_until": _iso(self.retry_after_until),
            "cache_ttl_until": _iso(self.cache_ttl_until),
            "circuit": self.circuit,
            "last_status": self.last_status,
            "updated_at": _iso(self.updated_at),
            "metadata": dict(self.metadata),
        }


def _header(headers: dict[str, str], name: str) -> str | None:
    wanted = name.lower()
    return next((value for key, value in headers.items() if key.lower() == wanted), None)


def _retry_after(value: str) -> timedelta:
    if value.strip().isdigit():
        return timedelta(seconds=int(value.strip()))
    parsed = parsedate_to_datetime(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(timedelta(0), parsed.astimezone(timezone.utc) - datetime.now(timezone.utc))


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None
