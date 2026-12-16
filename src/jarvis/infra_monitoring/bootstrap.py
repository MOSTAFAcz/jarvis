"""Idempotent bootstrap of default host, service and network targets."""

from __future__ import annotations

from datetime import UTC, datetime

from jarvis.core.config import Settings
from jarvis.database.database import Database

from . import repository as repo
from .models import InfraTarget
from .safety import InfraSafetyError, validate_address, validate_port
from .thresholds import HostThresholds


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def parse_network_spec(spec: str) -> tuple[str, str, int | None]:
    """Parse ``tcp:host:port``, ``dns:host`` or ``icmp:host`` into a target."""
    text = spec.strip()
    if not text:
        raise ValueError("empty network target spec")
    kind, sep, remainder = text.partition(":")
    kind = kind.strip().lower()
    if not sep or kind not in {"tcp", "dns", "icmp"}:
        raise ValueError(f"invalid network target spec: {spec!r}")
    remainder = remainder.strip()
    port: int | None = None
    if kind == "tcp":
        host, port_text = _split_host_port(remainder, spec)
        try:
            port = int(port_text)
        except ValueError as exc:
            raise ValueError(f"invalid tcp port in {spec!r}") from exc
    else:
        host = remainder
    try:
        validate_address(kind, host)
        validate_port(kind, port)
    except InfraSafetyError as exc:
        raise ValueError(f"invalid network target {spec!r}: {exc}") from exc
    return kind, host, port


def _split_host_port(value: str, spec: str) -> tuple[str, str]:
    if value.startswith("["):
        closing = value.find("]")
        if closing < 0 or not value[closing + 1 :].startswith(":"):
            raise ValueError(f"invalid IPv6 tcp target: {spec!r}")
        return value[1:closing], value[closing + 2 :]
    host, sep, port = value.rpartition(":")
    if not sep or not host:
        raise ValueError(f"tcp target requires host and port: {spec!r}")
    return host, port


def parse_service_list(value: str) -> list[str]:
    units: list[str] = []
    for item in value.split(","):
        unit = item.strip()
        if not unit:
            continue
        try:
            validate_address("service", unit)
        except InfraSafetyError as exc:
            raise ValueError(f"invalid service target {unit!r}: {exc}") from exc
        if unit not in units:
            units.append(unit)
    return units


def bootstrap_targets(database: Database, settings: Settings) -> list[InfraTarget]:
    """Create the configured targets if missing; never delete existing rows."""
    now = _now()
    interval = settings.infra_monitoring_interval_seconds
    timeout = settings.infra_monitoring_timeout_seconds
    threshold = settings.infra_monitoring_failure_threshold
    ensured: list[InfraTarget] = [
        repo.ensure_target(
            database,
            InfraTarget(
                id=None,
                name="local-host",
                kind="host",
                address="local",
                port=None,
                enabled=True,
                interval_seconds=interval,
                timeout_seconds=timeout,
                failure_threshold=threshold,
                thresholds_json=HostThresholds().to_json(),
                next_run_at=now,
                last_status="unknown",
                created_at=now,
                updated_at=now,
            ),
        )
    ]
    for unit in parse_service_list(settings.infra_monitoring_services):
        ensured.append(
            repo.ensure_target(
                database,
                InfraTarget(
                    id=None,
                    name=f"service:{unit}",
                    kind="service",
                    address=unit,
                    port=None,
                    enabled=True,
                    interval_seconds=interval,
                    timeout_seconds=min(timeout, 10.0),
                    failure_threshold=threshold,
                    thresholds_json="{}",
                    next_run_at=now,
                    last_status="unknown",
                    created_at=now,
                    updated_at=now,
                ),
            )
        )
    for spec in settings.infra_monitoring_network_targets.split(","):
        spec = spec.strip()
        if not spec:
            continue
        kind, host, port = parse_network_spec(spec)
        label = host if port is None else f"{host}:{port}"
        ensured.append(
            repo.ensure_target(
                database,
                InfraTarget(
                    id=None,
                    name=f"{kind}:{label}",
                    kind=kind,
                    address=host,
                    port=port,
                    enabled=True,
                    interval_seconds=interval,
                    timeout_seconds=min(timeout, 10.0),
                    failure_threshold=threshold,
                    thresholds_json="{}",
                    next_run_at=now,
                    last_status="unknown",
                    created_at=now,
                    updated_at=now,
                ),
            )
        )
    return ensured
