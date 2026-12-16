from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from jarvis.core.config import Settings, load_settings
from jarvis.infra_monitoring.bootstrap import parse_network_spec, parse_service_list


def test_infra_monitoring_disabled_by_default(settings: Settings) -> None:
    assert settings.infra_monitoring_enabled is False
    assert settings.infra_monitoring_worker_enabled is False
    assert settings.infra_monitoring_interval_seconds == 60
    assert settings.infra_monitoring_failure_threshold == 2
    assert settings.infra_monitoring_services == ""
    assert settings.infra_monitoring_network_targets == ""


def test_infra_worker_requires_enabled(settings: Settings) -> None:
    with pytest.raises(ValueError, match="requires infra_monitoring_enabled"):
        replace(settings, infra_monitoring_worker_enabled=True)


def test_infra_settings_loaded_from_env(tmp_path: Path) -> None:
    env = {
        "JARVIS_DB_PATH": str(tmp_path / "jarvis.db"),
        "JARVIS_INFRA_MONITORING_ENABLED": "true",
        "JARVIS_INFRA_MONITORING_WORKER_ENABLED": "true",
        "JARVIS_INFRA_MONITORING_INTERVAL_SECONDS": "120",
        "JARVIS_INFRA_MONITORING_TIMEOUT_SECONDS": "5",
        "JARVIS_INFRA_MONITORING_FAILURE_THRESHOLD": "3",
        "JARVIS_INFRA_MONITORING_POLL_SECONDS": "30",
        "JARVIS_INFRA_MONITORING_LEASE_SECONDS": "90",
        "JARVIS_INFRA_MONITORING_MAX_CONCURRENCY": "2",
        "JARVIS_INFRA_MONITORING_SERVICES": "jarvis.service, jarvis-discord.service",
        "JARVIS_INFRA_MONITORING_NETWORK_TARGETS": "tcp:1.1.1.1:53,dns:example.com",
    }
    loaded = load_settings(environ=env)
    assert loaded.infra_monitoring_enabled is True
    assert loaded.infra_monitoring_worker_enabled is True
    assert loaded.infra_monitoring_interval_seconds == 120
    assert loaded.infra_monitoring_timeout_seconds == 5.0
    assert loaded.infra_monitoring_failure_threshold == 3
    assert loaded.infra_monitoring_poll_seconds == 30.0
    assert loaded.infra_monitoring_lease_seconds == 90
    assert loaded.infra_monitoring_max_concurrency == 2
    assert loaded.infra_monitoring_services == "jarvis.service, jarvis-discord.service"


@pytest.mark.parametrize(
    "overrides",
    [
        {"infra_monitoring_interval_seconds": 10},
        {"infra_monitoring_timeout_seconds": 0},
        {"infra_monitoring_timeout_seconds": 301},
        {"infra_monitoring_failure_threshold": 0},
        {"infra_monitoring_failure_threshold": 11},
        {"infra_monitoring_poll_seconds": 0},
        {"infra_monitoring_lease_seconds": 10},
        {"infra_monitoring_max_concurrency": 0},
        {"infra_monitoring_max_concurrency": 5},
    ],
)
def test_infra_validation_rejects_unsafe_values(
    settings: Settings, overrides: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        replace(settings, **overrides)


def test_parse_network_spec_accepts_supported_forms() -> None:
    assert parse_network_spec("tcp:1.1.1.1:53") == ("tcp", "1.1.1.1", 53)
    assert parse_network_spec("dns:example.com") == ("dns", "example.com", None)
    assert parse_network_spec("icmp:192.168.1.1") == ("icmp", "192.168.1.1", None)
    assert parse_network_spec("tcp:[::1]:443") == ("tcp", "::1", 443)


@pytest.mark.parametrize(
    "spec",
    [
        "",
        "http:example.com",
        "tcp:example.com",
        "tcp:example.com:0",
        "tcp:example.com:70000",
        "dns:",
        "tcp:169.254.169.254:80",
        "icmp:metadata.google.internal",
    ],
)
def test_parse_network_spec_rejects_invalid_values(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_network_spec(spec)


def test_parse_service_list_validates_units() -> None:
    assert parse_service_list("jarvis.service, jarvis-discord.service,,") == [
        "jarvis.service",
        "jarvis-discord.service",
    ]
    with pytest.raises(ValueError):
        parse_service_list("bad unit")
