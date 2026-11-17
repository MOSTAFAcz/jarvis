"""Local-only dependency for future administrative endpoints."""

from __future__ import annotations

from fastapi import HTTPException, Request

LOCAL_ADMIN_HOSTS = frozenset({"127.0.0.1", "::1"})


def require_local_admin(request: Request) -> None:
    client = request.client
    if client is None or client.host not in LOCAL_ADMIN_HOSTS:
        raise HTTPException(status_code=403, detail="administrative endpoints are local-only")
