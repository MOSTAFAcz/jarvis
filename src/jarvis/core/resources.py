"""Lightweight CPU, memory and disk sampling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psutil


def sample_resources(path: Path | str | None = None) -> dict[str, Any]:
    """Return current CPU, memory and disk usage for the given path."""
    target = Path(path) if path is not None else Path.cwd()
    try:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(target))
        disk_percent = round(disk.used / disk.total * 100, 1) if disk.total else 0.0
        return {
            "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
            "memory": {
                "total_bytes": memory.total,
                "used_bytes": memory.used,
                "percent": memory.percent,
            },
            "disk": {
                "total_bytes": disk.total,
                "used_bytes": disk.used,
                "percent": disk_percent,
            },
        }
    except (OSError, psutil.Error) as exc:
        return {"cpu_percent": None, "memory": None, "disk": None, "error": str(exc)}
