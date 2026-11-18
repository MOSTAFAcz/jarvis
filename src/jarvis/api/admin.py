"""Read-only local GitHub administration endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from jarvis.github.repository import (
    github_counts,
    github_schema_ready,
    list_audit,
    list_events,
    list_jobs,
)

from .local_only import require_local_admin

router = APIRouter(
    prefix="/github/admin",
    tags=["github-admin"],
    dependencies=[Depends(require_local_admin)],
    include_in_schema=False,
)

_EVENT_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_OUTCOME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_REPOSITORY_PATTERN = r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"
_DELIVERY_PATTERN = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_JOB_STATUS_PATTERN = r"^(queued|running|done|failed|dead)$"


def _require_schema(request: Request) -> None:
    if not github_schema_ready(request.app.state.database):
        raise HTTPException(status_code=503, detail="github schema unavailable")


@router.get("/status")
def admin_status(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    database = request.app.state.database
    worker = getattr(request.app.state, "worker", None)
    api = getattr(request.app.state, "github_api", None)
    database_healthy = bool(database.check_health())
    schema_ready = database_healthy and github_schema_ready(database)
    payload: dict[str, Any] = {
        "github_enabled": bool(settings.github_enabled),
        "worker_enabled": bool(settings.github_worker_enabled),
        "worker_running": bool(worker is not None and worker.running),
        "api_configured": bool(settings.github_enabled),
        "api_available": api is not None,
        "database_healthy": database_healthy,
        "schema_ready": schema_ready,
        "counts": github_counts(database) if schema_ready else None,
    }
    if not schema_ready:
        raise HTTPException(status_code=503, detail=payload)
    return payload


@router.get("/events")
def admin_events(
    request: Request,
    event: str | None = Query(default=None, pattern=_EVENT_PATTERN),
    repository: str | None = Query(default=None, pattern=_REPOSITORY_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    items, total = list_events(
        request.app.state.database,
        event=event,
        repository=repository,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "limit": limit, "offset": offset, "total": total}


@router.get("/jobs")
def admin_jobs(
    request: Request,
    status: str | None = Query(default=None, pattern=_JOB_STATUS_PATTERN),
    delivery_id: str | None = Query(default=None, pattern=_DELIVERY_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    items, total = list_jobs(
        request.app.state.database,
        status=status,
        delivery_id=delivery_id,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "limit": limit, "offset": offset, "total": total}


@router.get("/audit")
def admin_audit(
    request: Request,
    event: str | None = Query(default=None, pattern=_EVENT_PATTERN),
    outcome: str | None = Query(default=None, pattern=_OUTCOME_PATTERN),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _require_schema(request)
    items, total = list_audit(
        request.app.state.database,
        event=event,
        outcome=outcome,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "limit": limit, "offset": offset, "total": total}
