"""Tests for resource sampling."""

from pathlib import Path

import psutil
import pytest

from jarvis.core.resources import sample_resources


def test_sample_resources_structure() -> None:
    data = sample_resources()
    assert set(data) == {"cpu_percent", "memory", "disk"}
    assert 0 <= data["cpu_percent"] <= 100
    for key in ("memory", "disk"):
        assert 0 <= data[key]["percent"] <= 100
        assert data[key]["total_bytes"] >= 0


def test_sample_resources_uses_given_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real_disk_usage = psutil.disk_usage

    def record(path: str) -> object:
        seen.append(path)
        return real_disk_usage(path)

    monkeypatch.setattr(psutil, "disk_usage", record)
    sample_resources(tmp_path)
    assert seen == [str(tmp_path)]


def test_sample_resources_reports_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable() -> object:
        raise OSError("unavailable")

    monkeypatch.setattr(psutil, "virtual_memory", unavailable)
    data = sample_resources()
    assert data["error"] == "unavailable"
    assert data["cpu_percent"] is None
