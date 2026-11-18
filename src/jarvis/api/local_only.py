"""Local-only dependency for administrative endpoints."""

from __future__ import annotations

from ipaddress import ip_address

from fastapi import HTTPException, Request


def _is_loopback(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or bool(mapped is not None and mapped.is_loopback)


def require_local_admin(request: Request) -> None:
    client = request.client
    if client is None or not _is_loopback(client.host):
        raise HTTPException(status_code=403, detail="administrative endpoints are local-only")
