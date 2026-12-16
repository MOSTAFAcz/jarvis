"""Host metric thresholds and breach evaluation."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class HostThresholds:
    """Sustained-breach thresholds for local host metrics.

    Values are percentages except ``temperature_celsius`` and ``load_per_cpu``.
    A metric is only reported when it is present and finite; missing sensors do
    not count as breaches.
    """

    cpu_percent: float = 85.0
    memory_percent: float = 90.0
    swap_percent: float = 50.0
    disk_percent: float = 90.0
    temperature_celsius: float = 80.0
    load_per_cpu: float = 2.0

    def breached(self, metrics: dict[str, Any]) -> list[str]:
        checks = (
            ("cpu_percent", self.cpu_percent),
            ("memory_percent", self.memory_percent),
            ("swap_percent", self.swap_percent),
            ("disk_percent", self.disk_percent),
            ("temperature_celsius", self.temperature_celsius),
            ("load_per_cpu", self.load_per_cpu),
        )
        hits: list[str] = []
        for name, threshold in checks:
            value = metrics.get(name)
            if _finite(value) and float(value) >= threshold:
                hits.append(name)
        return hits

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, value: str | None) -> HostThresholds:
        if not value or value.strip() in {"", "{}"}:
            return cls()
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("thresholds_json must be valid JSON") from exc
        if not isinstance(loaded, dict):
            raise ValueError("thresholds_json must be a JSON object")
        allowed = {field for field in cls.__dataclass_fields__}
        unknown = set(loaded) - allowed
        if unknown:
            raise ValueError(f"unknown threshold keys: {sorted(unknown)}")
        values: dict[str, float] = {}
        for key, raw in loaded.items():
            if isinstance(raw, bool):
                raise ValueError(f"threshold {key} must be a number")
            try:
                number = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"threshold {key} must be a number") from exc
            if not math.isfinite(number) or number <= 0:
                raise ValueError(f"threshold {key} must be a positive number")
            values[key] = number
        return cls(**values)


def _finite(value: object) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
