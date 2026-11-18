"""Tests for the local-only administrative endpoint dependency."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from jarvis.api.local_only import require_local_admin


def make_request(host: str, forwarded_for: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/github/status",
            "headers": headers,
            "client": (host, 51234),
        }
    )


def test_loopback_request_allowed() -> None:
    require_local_admin(make_request("127.0.0.1"))
    require_local_admin(make_request("::1"))
    require_local_admin(make_request("::ffff:127.0.0.1"))
    require_local_admin(make_request("0:0:0:0:0:0:0:1"))


def test_remote_request_rejected() -> None:
    with pytest.raises(HTTPException) as exc_info:
        require_local_admin(make_request("203.0.113.10"))
    assert exc_info.value.status_code == 403


def test_forwarded_header_is_rejected_even_from_loopback() -> None:
    with pytest.raises(HTTPException) as exc_info:
        require_local_admin(make_request("127.0.0.1", "203.0.113.10"))
    assert exc_info.value.status_code == 403

    with pytest.raises(HTTPException) as exc_info:
        require_local_admin(make_request("203.0.113.10", "127.0.0.1"))
    assert exc_info.value.status_code == 403


@pytest.mark.parametrize(
    "header",
    [
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-port",
        "x-forwarded-proto",
        "x-real-ip",
    ],
)
def test_all_proxy_identity_headers_are_rejected(header: str) -> None:
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/github/admin/status",
            "headers": [(header.encode(), b"127.0.0.1")],
            "client": ("127.0.0.1", 51234),
        }
    )
    with pytest.raises(HTTPException) as exc_info:
        require_local_admin(request)
    assert exc_info.value.status_code == 403
