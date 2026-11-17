"""System health and status endpoints."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from jarvis import __version__
from jarvis.core.resources import sample_resources

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Report liveness without touching external dependencies."""
    return {"status": "ok", "version": __version__}


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    """Report readiness, uptime and current resource usage."""
    settings = request.app.state.settings
    database = request.app.state.database
    database_ok = database.check_health()
    payload: dict[str, Any] = {
        "status": "ok" if database_ok else "degraded",
        "version": __version__,
        "app_name": settings.app_name,
        "uptime_seconds": round(time.monotonic() - request.app.state.started_at, 3),
        "database": "ok" if database_ok else "error",
        "resources": sample_resources(settings.db_path.parent),
    }
    if not database_ok:
        raise HTTPException(status_code=503, detail=payload)
    return payload
