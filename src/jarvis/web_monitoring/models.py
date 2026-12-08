"""Data models for web monitoring."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WebMonitor:
    id: int | None
    name: str
    url: str
    enabled: bool
    mode: str
    selector: str | None
    interval_seconds: int
    timeout_seconds: float
    expected_status_min: int
    expected_status_max: int
    max_bytes: int
    max_redirects: int
    headers_json: str
    content_hash_algo: str
    next_run_at: str
    last_status: str
    created_at: str
    updated_at: str
    lease_until: str | None = None
    lease_owner: str | None = None


@dataclass(frozen=True)
class WebMonitorState:
    monitor_id: int
    last_check_at: str | None
    last_success_at: str | None
    last_failure_at: str | None
    consecutive_failures: int
    consecutive_successes: int
    last_http_status: int | None
    last_latency_ms: int | None
    last_error: str | None
    last_content_hash: str | None
    last_etag: str | None
    last_modified: str | None
    last_snapshot_excerpt: str | None
    updated_at: str


@dataclass(frozen=True)
class WebCheck:
    id: int | None
    monitor_id: int
    started_at: str
    finished_at: str
    result: str
    http_status: int | None
    latency_ms: int | None
    final_url: str | None
    content_hash: str | None
    content_length: int | None
    error_kind: str | None
    error_detail: str | None
    response_fingerprint: str | None
    worker_id: str | None
    attempt: int


@dataclass(frozen=True)
class WebFinding:
    id: int | None
    monitor_id: int
    check_id: int | None
    kind: str
    severity_hint: str
    summary: str
    details_json: str
    dedupe_key: str
    created_at: str
    notified_at: str | None
