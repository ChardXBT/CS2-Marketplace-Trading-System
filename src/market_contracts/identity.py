"""Canonical item identity shared by CS2 and read-only cross-game adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Any, Mapping


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("observed_at must include a timezone")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class CanonicalItem:
    app_id: int
    market_hash_name: str
    asset_id: str | None = None
    variant: str | None = None
    style: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    float_value: str | None = None
    paint_index: int | None = None
    paint_seed: int | None = None
    tradable: bool = False
    giftable: bool = False
    observed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    source: str = "unknown"

    def __post_init__(self) -> None:
        if not isinstance(self.app_id, int) or isinstance(self.app_id, bool) or self.app_id <= 0:
            raise ValueError("app_id must be a positive integer")
        if not self.market_hash_name or not self.market_hash_name.strip():
            raise ValueError("market_hash_name is required")
        if not self.source or not self.source.strip():
            raise ValueError("source is required")
        object.__setattr__(self, "observed_at", _utc(self.observed_at))
        object.__setattr__(self, "attributes", dict(self.attributes))

    @property
    def identity_key(self) -> str:
        payload = {
            "app_id": self.app_id,
            "market_hash_name": self.market_hash_name,
            "asset_id": self.asset_id,
            "variant": self.variant,
            "style": self.style,
            "attributes": self.attributes,
            "float_value": self.float_value,
            "paint_index": self.paint_index,
            "paint_seed": self.paint_seed,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "market_hash_name": self.market_hash_name,
            "asset_id": self.asset_id,
            "variant": self.variant,
            "style": self.style,
            "attributes": dict(self.attributes),
            "float_value": self.float_value,
            "paint_index": self.paint_index,
            "paint_seed": self.paint_seed,
            "tradable": self.tradable,
            "giftable": self.giftable,
            "observed_at": self.observed_at.isoformat().replace("+00:00", "Z"),
            "source": self.source,
        }
