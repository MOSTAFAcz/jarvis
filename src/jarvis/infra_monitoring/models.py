"""Data models for local server and network monitoring."""

from __future__ import annotations

from dataclasses import dataclass

KINDS = ("host", "tcp", "dns", "icmp", "service")
RESULTS = ("ok", "degraded", "failed", "unknown")
STATUSES = ("unknown", "up", "degraded", "down")
FINDING_KINDS = (
    "outage",
    "recovered",
    "threshold",
    "degraded",
    "service_down",
    "service_up",
    "dns_failure",
    "probe_unavailable",
)


@dataclass(frozen=True)
class InfraTarget:
    id: int | None
    name: str
    kind: str
    address: str
    port: int | None
    enabled: bool
    interval_seconds: int
    timeout_seconds: float
    failure_threshold: int
    thresholds_json: str
    next_run_at: str
    last_status: str
    created_at: str
    updated_at: str
    lease_until: str | None = None
    lease_owner: str | None = None


@dataclass(frozen=True)
class InfraTargetState:
    target_id: int
    last_check_at: str | None
    last_success_at: str | None
    last_failure_at: str | None
    consecutive_failures: int
    consecutive_degraded: int
    consecutive_successes: int
    last_result: str | None
    last_metrics_json: str | None
    updated_at: str


@dataclass(frozen=True)
class InfraCheck:
    id: int | None
    target_id: int
    started_at: str
    finished_at: str
    result: str
    latency_ms: int | None
    error_kind: str | None
    error_detail: str | None
    metrics_json: str
    worker_id: str | None
    attempt: int


@dataclass(frozen=True)
class InfraFinding:
    id: int | None
    target_id: int
    check_id: int | None
    kind: str
    severity_hint: str
    summary: str
    details_json: str
    dedupe_key: str
    created_at: str
    notified_at: str | None
