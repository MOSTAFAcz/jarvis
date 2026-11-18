"""Tests for the command-line entry point."""

import sys
from pathlib import Path
from typing import Any

import pytest

from jarvis.main import main


@pytest.fixture
def captured_run(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    def fake_run(app: Any, **kwargs: Any) -> None:
        calls["app"] = app
        calls.update(kwargs)

    monkeypatch.setattr("jarvis.main.uvicorn.run", fake_run)
    return calls


def test_cli_uses_config_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured_run: dict[str, Any],
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[app]\nname = "from-config"\n[server]\nhost = "127.0.0.1"\nport = 9000\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["jarvis", "--config", str(config)])

    main()

    assert captured_run["host"] == "127.0.0.1"
    assert captured_run["port"] == 9000
    assert captured_run["app"].title == "from-config"


def test_cli_overrides_config_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured_run: dict[str, Any],
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[server]\nhost = "127.0.0.3"\nport = 9000\n', encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["jarvis", "--config", str(config), "--host", "127.0.0.2", "--port", "9100"],
    )

    main()

    assert captured_run["host"] == "127.0.0.2"
    assert captured_run["port"] == 9100


def test_cli_rejects_non_loopback_host_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured_run: dict[str, Any],
) -> None:
    monkeypatch.setattr(sys, "argv", ["jarvis", "--host", "0.0.0.0"])
    with pytest.raises(ValueError, match="host must be a loopback IP address"):
        main()
    assert captured_run == {}


def test_cli_without_config_uses_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured_run: dict[str, Any],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["jarvis"])

    main()

    assert captured_run["host"] == "127.0.0.1"
    assert captured_run["port"] == 8000
