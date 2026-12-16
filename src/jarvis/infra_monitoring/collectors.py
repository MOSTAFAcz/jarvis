"""Local host and network probes.

All probes are dependency-injected and never mutate the system. The defaults use
psutil, stdlib sockets and read-only ``systemctl is-active`` / ``ping`` commands.
Missing sensors, commands or permissions are reported as ``unavailable`` so they
do not create false outages.
"""

from __future__ import annotations

import math
import os
import socket
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import psutil

from jarvis.core.logging import get_logger

from .safety import (
    InfraSafetyError,
    Resolver,
    default_resolver,
    resolve_allowed,
    safe_target_detail,
)
from .thresholds import HostThresholds

logger = get_logger("jarvis.infra_monitoring.collectors")


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    degraded: bool = False
    unavailable: bool = False
    latency_ms: int | None = None
    error_kind: str | None = None
    error_detail: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    def __call__(self, argv: Sequence[str], timeout: float) -> CommandResult: ...


class Connector(Protocol):
    def __call__(self, address: str, port: int, timeout: float) -> None: ...


HostCollector = Callable[[], dict[str, Any]]


def run_command(argv: Sequence[str], timeout: float) -> CommandResult:
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        return CommandResult(returncode=127, stderr=type(exc).__name__)
    except subprocess.TimeoutExpired:
        return CommandResult(returncode=124, stderr="timeout")
    return CommandResult(
        returncode=int(completed.returncode),
        stdout=(completed.stdout or "").strip(),
        stderr=(completed.stderr or "").strip(),
    )


def connect_tcp(address: str, port: int, timeout: float) -> None:
    with socket.create_connection((address, port), timeout=timeout):
        return None


def _temperature(sensors: dict[str, Any]) -> float | None:
    values: list[float] = []
    for entries in sensors.values():
        for entry in entries:
            current = getattr(entry, "current", None)
            if isinstance(current, (int, float)) and math.isfinite(float(current)):
                values.append(float(current))
    return max(values) if values else None


def collect_host_metrics(*, disk_path: str = "/") -> dict[str, Any]:
    """Sample CPU, memory, swap, disk, temperature, uptime and load."""
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disk = psutil.disk_usage(disk_path)
    load_1m, load_5m, load_15m = (None, None, None)
    try:
        load_1m, load_5m, load_15m = os.getloadavg()
    except (AttributeError, OSError):
        pass
    cpu_count = psutil.cpu_count() or 1
    load_per_cpu = None if load_1m is None else round(load_1m / cpu_count, 3)
    temperature = None
    try:
        temperature = _temperature(psutil.sensors_temperatures(fahrenheit=False))
    except (AttributeError, OSError, psutil.Error):
        temperature = None
    uptime = None
    try:
        uptime = max(0.0, time.time() - psutil.boot_time())
    except (OSError, psutil.Error):
        uptime = None
    return {
        "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 1),
        "memory_percent": float(memory.percent),
        "memory_total_bytes": int(memory.total),
        "memory_used_bytes": int(memory.used),
        "swap_percent": float(swap.percent),
        "swap_total_bytes": int(swap.total),
        "swap_used_bytes": int(swap.used),
        "disk_percent": round(disk.used / disk.total * 100, 1) if disk.total else 0.0,
        "disk_total_bytes": int(disk.total),
        "disk_used_bytes": int(disk.used),
        "temperature_celsius": None if temperature is None else round(temperature, 1),
        "uptime_seconds": None if uptime is None else round(uptime, 1),
        "load_1m": load_1m,
        "load_5m": load_5m,
        "load_15m": load_15m,
        "load_per_cpu": load_per_cpu,
        "cpu_count": cpu_count,
    }


class HostProbe:
    def __init__(
        self,
        *,
        collector: HostCollector = collect_host_metrics,
        thresholds: HostThresholds | None = None,
    ) -> None:
        self._collector = collector
        self._thresholds = thresholds or HostThresholds()

    def __call__(self, target: Any) -> ProbeResult:
        try:
            raw_thresholds = str(getattr(target, "thresholds_json", "") or "")
            thresholds = (
                HostThresholds.from_json(raw_thresholds)
                if raw_thresholds.strip() not in {"", "{}"}
                else self._thresholds
            )
            metrics = self._collector()
        except Exception as exc:  # noqa: BLE001 - degrade, never crash the worker
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="collector_error",
                error_detail=safe_target_detail(type(exc).__name__),
            )
        breaches = thresholds.breached(metrics)
        if breaches:
            return ProbeResult(
                ok=True,
                degraded=True,
                error_kind="threshold",
                error_detail=safe_target_detail(", ".join(breaches)),
                metrics={**metrics, "breaches": breaches},
            )
        return ProbeResult(ok=True, metrics=metrics)


class ServiceProbe:
    def __init__(
        self,
        *,
        runner: CommandRunner = run_command,
        systemctl: str = "systemctl",
    ) -> None:
        self._runner = runner
        self._systemctl = systemctl

    def __call__(self, target: Any) -> ProbeResult:
        unit = str(target.address)
        outcome = self._runner([self._systemctl, "is-active", unit], float(target.timeout_seconds))
        state = (outcome.stdout or "").strip().lower()
        metrics = {"service": unit, "state": state or None, "returncode": outcome.returncode}
        if outcome.returncode == 127:
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="probe_unavailable",
                error_detail="systemctl unavailable",
                metrics=metrics,
            )
        if outcome.returncode == 124:
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="probe_timeout",
                error_detail="systemctl timed out",
                metrics=metrics,
            )
        if state in {"activating", "reloading", "deactivating"}:
            return ProbeResult(
                ok=True,
                degraded=True,
                error_kind="service_transition",
                error_detail=state,
                metrics=metrics,
            )
        if outcome.returncode == 0 or state == "active":
            return ProbeResult(ok=True, metrics=metrics)
        if state in {"inactive", "failed"} or outcome.returncode == 3:
            return ProbeResult(
                ok=False,
                error_kind="service_inactive",
                error_detail=state or "inactive",
                metrics=metrics,
            )
        return ProbeResult(
            ok=False,
            unavailable=True,
            error_kind="probe_unavailable",
            error_detail=safe_target_detail(outcome.stderr or state or "unknown state"),
            metrics=metrics,
        )


class TcpProbe:
    def __init__(
        self,
        *,
        resolver: Resolver = default_resolver,
        connector: Connector = connect_tcp,
    ) -> None:
        self._resolver = resolver
        self._connector = connector

    def __call__(self, target: Any) -> ProbeResult:
        port = int(target.port)
        timeout = float(target.timeout_seconds)
        try:
            addresses = resolve_allowed(str(target.address), resolver=self._resolver)[:3]
        except InfraSafetyError as exc:
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="blocked_target",
                error_detail=safe_target_detail(exc),
            )
        errors: list[str] = []
        started = time.monotonic()
        for address in addresses:
            try:
                self._connector(address, port, timeout)
            except TimeoutError:
                errors.append("timeout")
                continue
            except OSError as exc:
                errors.append(type(exc).__name__)
                continue
            elapsed = int((time.monotonic() - started) * 1000)
            return ProbeResult(
                ok=True,
                latency_ms=elapsed,
                metrics={"address": address, "port": port},
            )
        return ProbeResult(
            ok=False,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_kind="network_error",
            error_detail=safe_target_detail(",".join(errors) or "connection failed"),
            metrics={"port": port, "attempts": len(addresses)},
        )


class DnsProbe:
    def __init__(self, *, resolver: Resolver = default_resolver) -> None:
        self._resolver = resolver

    def __call__(self, target: Any) -> ProbeResult:
        started = time.monotonic()
        try:
            addresses = resolve_allowed(str(target.address), resolver=self._resolver)
        except InfraSafetyError as exc:
            detail = safe_target_detail(exc)
            kind = "blocked_target" if "forbidden" in detail else "dns_error"
            return ProbeResult(
                ok=False,
                unavailable=kind == "blocked_target",
                latency_ms=int((time.monotonic() - started) * 1000),
                error_kind=kind,
                error_detail=detail,
            )
        return ProbeResult(
            ok=True,
            latency_ms=int((time.monotonic() - started) * 1000),
            metrics={"addresses": addresses[:5], "address_count": len(addresses)},
        )


class IcmpProbe:
    def __init__(self, *, runner: CommandRunner = run_command, ping: str = "ping") -> None:
        self._runner = runner
        self._ping = ping

    def __call__(self, target: Any) -> ProbeResult:
        timeout = float(target.timeout_seconds)
        wait = max(1, math.ceil(timeout))
        outcome = self._runner(
            [self._ping, "-c", "1", "-W", str(wait), str(target.address)],
            timeout + 1.0,
        )
        if outcome.returncode == 127:
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="probe_unavailable",
                error_detail="ping unavailable",
            )
        if outcome.returncode == 124:
            return ProbeResult(
                ok=False,
                unavailable=True,
                error_kind="probe_timeout",
                error_detail="ping timed out",
            )
        if outcome.returncode == 0:
            return ProbeResult(ok=True, metrics={"address": str(target.address)})
        if outcome.returncode == 1:
            return ProbeResult(
                ok=False,
                error_kind="network_error",
                error_detail="unreachable",
                metrics={"address": str(target.address)},
            )
        return ProbeResult(
            ok=False,
            unavailable=True,
            error_kind="probe_unavailable",
            error_detail=safe_target_detail(outcome.stderr or f"ping rc={outcome.returncode}"),
        )


def build_probe(target: Any, *, runner: CommandRunner = run_command) -> Any:
    kind = str(target.kind)
    if kind == "host":
        return HostProbe()
    if kind == "service":
        return ServiceProbe(runner=runner)
    if kind == "tcp":
        return TcpProbe()
    if kind == "dns":
        return DnsProbe()
    if kind == "icmp":
        return IcmpProbe(runner=runner)
    raise ValueError(f"unsupported target kind: {kind}")
