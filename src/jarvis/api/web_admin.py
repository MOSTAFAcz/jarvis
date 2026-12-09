"""Read-only local web monitoring administration endpoints."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from jarvis.core.logging import get_logger
from jarvis.web_monitoring import repository as repo

from .local_only import require_local_admin

router = APIRouter(
    prefix="/web/admin",
    tags=["web-admin"],
    dependencies=[Depends(require_local_admin)],
    include_in_schema=False,
)

logger = get_logger("jarvis.web_monitoring.admin")
_RESULT_PATTERN = r"^(ok|changed|failed|blocked)$"
_KIND_PATTERN = r"^(outage|recovered|content_changed|status_changed|timeout|blocked_by_policy)$"
_STATUS_PATTERN = r"^(unknown|up|down|changed|blocked)$"


def _db_unavailable(error: BaseException, detail: str) -> HTTPException:
    logger.error(
        "event=web_monitor.admin.database_error detail=%s type=%s",
        detail,
        type(error).__name__,
    )
    return HTTPException(status_code=503, detail="web monitoring database unavailable")


def _require_schema(request: Request) -> None:
    try:
        ready = repo.web_monitoring_schema_ready(request.app.state.database)
    except (OSError, sqlite3.Error) as exc:
        raise _db_unavailable(exc, "schema_check") from None
    if not ready:
        raise HTTPException(status_code=503, detail="web monitoring schema unavailable")


def _safe_monitor(monitor: Any) -> dict[str, Any]:
    return {
        "id": monitor.id,
        "name": monitor.name,
        "url": monitor.url,
        "enabled": monitor.enabled,
        "mode": monitor.mode,
        "selector": monitor.selector,
        "interval_seconds": monitor.interval_seconds,
        "timeout_seconds": monitor.timeout_seconds,
        "expected_status_min": monitor.expected_status_min,
        "expected_status_max": monitor.expected_status_max,
        "max_bytes": monitor.max_bytes,
        "max_redirects": monitor.max_redirects,
        "headers_configured": monitor.headers_json not in ("{}", "", None),
        "content_hash_algo": monitor.content_hash_algo,
        "next_run_at": monitor.next_run_at,
        "last_status": monitor.last_status,
        "lease_until": monitor.lease_until,
        "lease_owner": monitor.lease_owner,
        "created_at": monitor.created_at,
        "updated_at": monitor.updated_at,
    }


def _safe_check(check: Any) -> dict[str, Any]:
    return {
        "id": check.id,
        "monitor_id": check.monitor_id,
        "started_at": check.started_at,
        "finished_at": check.finished_at,
        "result": check.result,
        "http_status": check.http_status,
        "latency_ms": check.latency_ms,
        "final_url": check.final_url,
        "content_hash": check.content_hash,
        "content_length": check.content_length,
        "error_kind": check.error_kind,
        "error_detail": check.error_detail,
        "worker_id": check.worker_id,
        "attempt": check.attempt,
    }


def _safe_finding(finding: Any) -> dict[str, Any]:
    return {
        "id": finding.id,
        "monitor_id": finding.monitor_id,
        "check_id": finding.check_id,
        "kind": finding.kind,
        "severity_hint": finding.severity_hint,
        "summary": finding.summary,
        "dedupe_key": finding.dedupe_key,
        "created_at": finding.created_at,
        "notified_at": finding.notified_at,
    }


@router.get("/status")
def web_admin_status(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    database = request.app.state.database
    worker = getattr(request.app.state, "web_monitor_worker", None)
    database_healthy = bool(database.check_health())
    try:
        schema_ready = database_healthy and repo.web_monitoring_schema_ready(database)
        counts = repo.web_monitoring_counts(database) if schema_ready else None
    except (OSError, sqlite3.Error) as exc:
        raise _db_unavailable(exc, "status") from None
    payload = {
        "web_monitoring_enabled": bool(settings.web_monitoring_enabled),
        "worker_enabled": bool(settings.web_monitoring_worker_enabled),
        "worker_running": bool(worker is not None and worker.running),
        "worker_id": getattr(worker, "worker_id", None),
        "database_healthy": database_healthy,
        "schema_ready": schema_ready,
        "poll_seconds": settings.web_monitoring_poll_seconds,
        "lease_seconds": settings.web_monitoring_lease_seconds,
        "max_concurrency": settings.web_monitoring_max_concurrency,
        "max_attempts": settings.web_monitoring_max_attempts,
        "metrics": counts,
    }
    if not schema_ready:
        raise HTTPException(status_code=503, detail=payload)
    return payload


@router.get("/monitors")
def web_admin_monitors(
    request: Request,
    enabled: bool | None = Query(default=None),
    status: str | None = Query(default=None, pattern=_STATUS_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_monitors(
            request.app.state.database,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail="invalid query") from None
        raise _db_unavailable(exc, "monitors") from None
    if status is not None:
        items = [m for m in items if m.last_status == status]
        # status filter is post-page for simplicity on small bounded local admin.
        # Total remains base-query total; expose filtered_count for clarity.
        return {
            "items": [_safe_monitor(m) for m in items],
            "limit": limit,
            "offset": offset,
            "total": total,
            "filtered_count": len(items),
        }
    return {
        "items": [_safe_monitor(m) for m in items],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


@router.get("/checks")
def web_admin_checks(
    request: Request,
    monitor_id: int | None = Query(default=None, ge=1),
    result: str | None = Query(default=None, pattern=_RESULT_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_checks(
            request.app.state.database,
            monitor_id=monitor_id,
            result=result,
            limit=limit,
            offset=offset,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail="invalid query") from None
        raise _db_unavailable(exc, "checks") from None
    return {
        "items": [_safe_check(c) for c in items],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


@router.get("/findings")
def web_admin_findings(
    request: Request,
    monitor_id: int | None = Query(default=None, ge=1),
    kind: str | None = Query(default=None, pattern=_KIND_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_findings(
            request.app.state.database,
            monitor_id=monitor_id,
            kind=kind,
            limit=limit,
            offset=offset,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail="invalid query") from None
        raise _db_unavailable(exc, "findings") from None
    return {
        "items": [_safe_finding(f) for f in items],
        "limit": limit,
        "offset": offset,
        "total": total,
    }
