from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from jarvis.infra_monitoring.collectors import (
    CommandResult,
    DnsProbe,
    HostProbe,
    IcmpProbe,
    ProbeResult,
    ServiceProbe,
    TcpProbe,
    build_probe,
)
from jarvis.infra_monitoring.models import InfraTarget
from jarvis.infra_monitoring.safety import (
    InfraSafetyError,
    is_forbidden_ip,
    resolve_allowed,
    validate_address,
    validate_port,
)
from jarvis.infra_monitoring.thresholds import HostThresholds


def _target(kind: str = "host", **overrides: object) -> InfraTarget:
    base = InfraTarget(
        id=1,
        name="target",
        kind=kind,
        address="local",
        port=None,
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5.0,
        failure_threshold=2,
        thresholds_json="{}",
        next_run_at="2026-12-08T00:00:00.000+00:00",
        last_status="unknown",
        created_at="2026-12-08T00:00:00.000+00:00",
        updated_at="2026-12-08T00:00:00.000+00:00",
    )
    return replace(base, **overrides)


def test_host_thresholds_roundtrip_and_breaches() -> None:
    thresholds = HostThresholds(cpu_percent=50, temperature_celsius=70)
    assert HostThresholds.from_json(thresholds.to_json()) == thresholds
    assert HostThresholds.from_json("{}") == HostThresholds()
    hits = thresholds.breached(
        {"cpu_percent": 50, "memory_percent": 10, "temperature_celsius": 75}
    )
    assert hits == ["cpu_percent", "temperature_celsius"]
    assert thresholds.breached({"cpu_percent": "bad", "temperature_celsius": None}) == []


@pytest.mark.parametrize(
    "payload",
    ['{"unknown": 1}', '{"cpu_percent": -1}', '{"cpu_percent": true}', "[]", "nope"],
)
def test_host_thresholds_reject_invalid_json(payload: str) -> None:
    with pytest.raises(ValueError):
        HostThresholds.from_json(payload)


def test_host_probe_uses_defaults_when_target_json_empty() -> None:
    metrics = {"cpu_percent": 95.0, "memory_percent": 10.0}
    probe = HostProbe(collector=lambda: metrics)
    result = probe(_target())
    assert result.ok is True and result.degraded is True
    assert result.metrics["breaches"] == ["cpu_percent"]

    healthy = HostProbe(collector=lambda: {"cpu_percent": 1.0})
    assert healthy(_target()) == ProbeResult(ok=True, metrics={"cpu_percent": 1.0})


def test_host_probe_uses_target_threshold_overrides() -> None:
    target = _target(thresholds_json=HostThresholds(cpu_percent=99).to_json())
    result = HostProbe(collector=lambda: {"cpu_percent": 95.0})(target)
    assert result.ok is True and result.degraded is False


def test_host_probe_reports_unavailable_on_collector_error() -> None:
    def boom() -> dict[str, Any]:
        raise RuntimeError("sensor missing")

    result = HostProbe(collector=boom)(_target())
    assert result.unavailable is True and result.ok is False
    assert result.error_kind == "collector_error"


@pytest.mark.parametrize(
    ("command", "ok", "degraded", "unavailable", "kind"),
    [
        (CommandResult(0, "active"), True, False, False, None),
        (CommandResult(3, "inactive"), False, False, False, "service_inactive"),
        (CommandResult(3, "failed"), False, False, False, "service_inactive"),
        (CommandResult(0, "activating"), True, True, False, "service_transition"),
        (CommandResult(127, ""), False, False, True, "probe_unavailable"),
        (CommandResult(124, ""), False, False, True, "probe_timeout"),
        (CommandResult(1, "weird"), False, False, True, "probe_unavailable"),
    ],
)
def test_service_probe_maps_systemctl_outcomes(
    command: CommandResult,
    ok: bool,
    degraded: bool,
    unavailable: bool,
    kind: str | None,
) -> None:
    calls: list[list[str]] = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return command

    result = ServiceProbe(runner=runner)(
        _target("service", address="jarvis.service")
    )
    assert result.ok is ok
    assert result.degraded is degraded
    assert result.unavailable is unavailable
    assert result.error_kind == kind
    assert calls == [["systemctl", "is-active", "jarvis.service"]]


def test_tcp_probe_success_and_failure() -> None:
    attempts: list[tuple[str, int, float]] = []

    def connector(address: str, port: int, timeout: float) -> None:
        attempts.append((address, port, timeout))

    target = _target("tcp", address="gateway.lan", port=443)
    result = TcpProbe(resolver=lambda host, port: ["192.168.1.1"], connector=connector)(
        target
    )
    assert result.ok is True
    assert result.error_kind is None
    assert result.metrics == {"address": "192.168.1.1", "port": 443}
    assert attempts == [("192.168.1.1", 443, 5.0)]

    def refused(address: str, port: int, timeout: float) -> None:
        raise ConnectionRefusedError

    failed = TcpProbe(
        resolver=lambda host, port: ["192.168.1.1"], connector=refused
    )(target)
    assert failed.ok is False
    assert failed.error_kind == "network_error"
    assert "ConnectionRefusedError" in (failed.error_detail or "")


def test_tcp_probe_blocks_metadata_target() -> None:
    result = TcpProbe(
        resolver=lambda host, port: ["169.254.169.254"],
        connector=lambda a, p, t: None,
    )(_target("tcp", address="metadata.lan", port=80))
    assert result.ok is False and result.unavailable is True
    assert result.error_kind == "blocked_target"


def test_dns_probe_success_and_failure() -> None:
    target = _target("dns", address="example.com")
    good = DnsProbe(resolver=lambda host, port: ["93.184.216.34", "1.1.1.1"])(target)
    assert good.ok is True
    assert good.metrics["address_count"] == 2

    def broken(host: str, port: int) -> list[str]:
        raise OSError("nxdomain")

    bad = DnsProbe(resolver=broken)(target)
    assert bad.ok is False and bad.unavailable is False
    assert bad.error_kind == "dns_error"


@pytest.mark.parametrize(
    ("command", "ok", "unavailable", "kind"),
    [
        (CommandResult(0), True, False, None),
        (CommandResult(1), False, False, "network_error"),
        (CommandResult(127), False, True, "probe_unavailable"),
        (CommandResult(124), False, True, "probe_timeout"),
        (CommandResult(2, stderr="bad option"), False, True, "probe_unavailable"),
    ],
)
def test_icmp_probe_maps_ping_outcomes(
    command: CommandResult, ok: bool, unavailable: bool, kind: str | None
) -> None:
    calls: list[list[str]] = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return command

    result = IcmpProbe(runner=runner)(
        _target("icmp", address="192.168.1.1", timeout_seconds=2.0)
    )
    assert result.ok is ok
    assert result.unavailable is unavailable
    assert result.error_kind == kind
    assert calls == [["ping", "-c", "1", "-W", "2", "192.168.1.1"]]


def test_build_probe_selects_kind() -> None:
    assert isinstance(build_probe(_target("host")), HostProbe)
    assert isinstance(build_probe(_target("tcp", port=80)), TcpProbe)
    assert isinstance(build_probe(_target("dns", address="example.com")), DnsProbe)
    assert isinstance(build_probe(_target("icmp", address="1.1.1.1")), IcmpProbe)
    assert isinstance(build_probe(_target("service", address="jarvis.service")), ServiceProbe)
    with pytest.raises(ValueError):
        build_probe(_target("unknown"))


@pytest.mark.parametrize(
    ("kind", "address", "port", "expected"),
    [
        ("host", "localhost", None, "localhost"),
        ("tcp", "192.168.1.1", 22, "192.168.1.1"),
        ("tcp", "::1", 443, "::1"),
        ("dns", "example.com", None, "example.com"),
        ("service", "jarvis.service", None, "jarvis.service"),
    ],
)
def test_validate_address_and_port_accept_local_targets(
    kind: str, address: str, port: int | None, expected: str
) -> None:
    assert validate_address(kind, f" {address} ") == expected
    assert validate_port(kind, port) == port


@pytest.mark.parametrize(
    ("kind", "address", "port"),
    [
        ("tcp", "169.254.169.254", 80),
        ("tcp", "metadata.google.internal", 80),
        ("dns", "metadata", None),
        ("icmp", "fd00:ec2::254", None),
        ("tcp", "http://example.com", 80),
        ("tcp", "user@example.com", 80),
        ("service", "bad unit", None),
        ("tcp", "example.com", None),
        ("tcp", "example.com", 0),
        ("host", "localhost", 22),
    ],
)
def test_validate_rejects_forbidden_or_malformed_targets(
    kind: str, address: str, port: int | None
) -> None:
    with pytest.raises(InfraSafetyError):
        validate_address(kind, address)
        validate_port(kind, port)


def test_forbidden_ip_helpers() -> None:
    assert is_forbidden_ip("169.254.169.254") is True
    assert is_forbidden_ip("::ffff:169.254.169.254") is True
    assert is_forbidden_ip("192.168.1.1") is False
    with pytest.raises(InfraSafetyError):
        resolve_allowed(
            "metadata.lan", resolver=lambda host, port: ["169.254.169.254"]
        )
    assert resolve_allowed(
        "gateway.lan", resolver=lambda host, port: ["192.168.1.1"]
    ) == ["192.168.1.1"]
