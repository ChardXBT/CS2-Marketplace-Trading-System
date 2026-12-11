"""Sanitized provider contract-shape snapshots for drift detection."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True)
class ContractSnapshot:
    provider: str
    interface: str
    shape: Any
    shape_digest: str

    @classmethod
    def capture(cls, provider: str, interface: str, payload: Any) -> "ContractSnapshot":
        shape = _shape(payload)
        encoded = json.dumps(shape, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        return cls(provider, interface, shape, hashlib.sha256(encoded).hexdigest())

    def matches(self, payload: Any) -> bool:
        return self.shape_digest == ContractSnapshot.capture(self.provider, self.interface, payload).shape_digest

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "interface": self.interface, "shape": self.shape, "shape_digest": self.shape_digest}


def _shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _shape(child) for key, child in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, list):
        return {"type": "array", "length": len(value), "item": _shape(value[0]) if value else None}
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    return {"type": type(value).__name__}
