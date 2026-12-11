"""Signed-out, read-only inventory adapters for Rust, TF2, and Dota 2."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .identity import CanonicalItem


@dataclass(frozen=True)
class AdapterResult:
    items: tuple[CanonicalItem, ...]
    writes_supported: bool = False


class ReadOnlyGameAdapter:
    app_id: int
    source: str

    def inventory(self, payload: list[dict[str, Any]], observed_at: datetime | None = None) -> AdapterResult:
        observed_at = observed_at or datetime.now(timezone.utc)
        items = tuple(
            CanonicalItem(
                app_id=self.app_id,
                market_hash_name=str(row["market_hash_name"]),
                asset_id=str(row["asset_id"]) if row.get("asset_id") is not None else None,
                variant=row.get("variant"),
                style=row.get("style"),
                attributes=row.get("attributes") or {},
                float_value=row.get("float_value"),
                paint_index=row.get("paint_index"),
                paint_seed=row.get("paint_seed"),
                tradable=bool(row.get("tradable", False)),
                giftable=bool(row.get("giftable", False)),
                observed_at=observed_at,
                source=self.source,
            )
            for row in payload
        )
        return AdapterResult(items)


class RustReadOnlyAdapter(ReadOnlyGameAdapter):
    app_id = 252490
    source = "rust-public-inventory"


class TF2ReadOnlyAdapter(ReadOnlyGameAdapter):
    app_id = 440
    source = "tf2-public-inventory"


class DotaReadOnlyAdapter(ReadOnlyGameAdapter):
    app_id = 570
    source = "dota-public-inventory"
