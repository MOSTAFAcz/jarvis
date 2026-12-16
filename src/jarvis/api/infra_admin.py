"""Read-only local server/network monitoring administration endpoints."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from jarvis.core.logging import get_logger
from jarvis.infra_monitoring import repository as repo

from .local_only import require_local_admin

router = APIRouter(
    prefix="/infra/admin",
    tags=["infra-admin"],
    dependencies=[Depends(require_local_admin)],
    include_in_schema=False,
)

logger = get_logger("jarvis.infra_monitoring.admin")
_RESULT_PATTERN = r"^(ok|degraded|failed|unknown)$"
_KIND_PATTERN = r"^(host|tcp|dns|icmp|service)$"
_STATUS_PATTERN = r"^(unknown|up|degraded|down)$"
_FINDING_PATTERN = (
    r"^(outage|recovered|threshold|degraded|service_down|service_up|dns_failure|probe_unavailable)$"
)


def _db_unavailable(error: BaseException, detail: str) -> HTTPException:
    logger.error(
        "event=infra_monitor.admin.database_error detail=%s type=%s",
        detail,
        type(error).__name__,
    )
    return HTTPException(status_code=503, detail="infra monitoring database unavailable")


def _require_schema(request: Request) -> None:
    try:
        ready = repo.infra_schema_ready(request.app.state.database)
    except (OSError, sqlite3.Error) as exc:
        raise _db_unavailable(exc, "schema_check") from None
    if not ready:
        raise HTTPException(status_code=503, detail="infra monitoring schema unavailable")


def _safe_target(target: Any) -> dict[str, Any]:
    return {
        "id": target.id,
        "name": target.name,
        "kind": target.kind,
        "address": target.address,
        "port": target.port,
        "enabled": target.enabled,
        "interval_seconds": target.interval_seconds,
        "timeout_seconds": target.timeout_seconds,
        "failure_threshold": target.failure_threshold,
        "next_run_at": target.next_run_at,
        "last_status": target.last_status,
        "lease_until": target.lease_until,
        "lease_owner": target.lease_owner,
        "created_at": target.created_at,
        "updated_at": target.updated_at,
    }


def _safe_check(check: Any) -> dict[str, Any]:
    return {
        "id": check.id,
        "target_id": check.target_id,
        "started_at": check.started_at,
        "finished_at": check.finished_at,
        "result": check.result,
        "latency_ms": check.latency_ms,
        "error_kind": check.error_kind,
        "error_detail": check.error_detail,
        "worker_id": check.worker_id,
        "attempt": check.attempt,
    }


def _safe_finding(finding: Any) -> dict[str, Any]:
    return {
        "id": finding.id,
        "target_id": finding.target_id,
        "check_id": finding.check_id,
        "kind": finding.kind,
        "severity_hint": finding.severity_hint,
        "summary": finding.summary,
        "dedupe_key": finding.dedupe_key,
        "created_at": finding.created_at,
        "notified_at": finding.notified_at,
    }


@router.get("/status")
def infra_admin_status(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    database = request.app.state.database
    worker = getattr(request.app.state, "infra_monitor_worker", None)
    database_healthy = bool(database.check_health())
    try:
        schema_ready = database_healthy and repo.infra_schema_ready(database)
        counts = repo.infra_counts(database) if schema_ready else None
    except (OSError, sqlite3.Error) as exc:
        raise _db_unavailable(exc, "status") from None
    payload = {
        "infra_monitoring_enabled": bool(settings.infra_monitoring_enabled),
        "worker_enabled": bool(settings.infra_monitoring_worker_enabled),
        "worker_running": bool(worker is not None and worker.running),
        "worker_id": getattr(worker, "worker_id", None),
        "database_healthy": database_healthy,
        "schema_ready": schema_ready,
        "poll_seconds": settings.infra_monitoring_poll_seconds,
        "lease_seconds": settings.infra_monitoring_lease_seconds,
        "max_concurrency": settings.infra_monitoring_max_concurrency,
        "failure_threshold": settings.infra_monitoring_failure_threshold,
        "metrics": counts,
    }
    if not schema_ready:
        raise HTTPException(status_code=503, detail=payload)
    return payload


@router.get("/targets")
def infra_admin_targets(
    request: Request,
    enabled: bool | None = Query(default=None),
    status: str | None = Query(default=None, pattern=_STATUS_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_targets(
            request.app.state.database,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail="invalid query") from None
        raise _db_unavailable(exc, "targets") from None
    if status is not None:
        items = [t for t in items if t.last_status == status]
        return {
            "items": [_safe_target(t) for t in items],
            "limit": limit,
            "offset": offset,
            "total": total,
            "filtered_count": len(items),
        }
    return {
        "items": [_safe_target(t) for t in items],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


@router.get("/checks")
def infra_admin_checks(
    request: Request,
    target_id: int | None = Query(default=None, ge=1),
    result: str | None = Query(default=None, pattern=_RESULT_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_checks(
            request.app.state.database,
            target_id=target_id,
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
def infra_admin_findings(
    request: Request,
    target_id: int | None = Query(default=None, ge=1),
    kind: str | None = Query(default=None, pattern=_FINDING_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    try:
        items, total = repo.list_findings(
            request.app.state.database,
            target_id=target_id,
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
