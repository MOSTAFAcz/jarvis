"""Tests for streaming webhook body size limits."""

from __future__ import annotations

import asyncio

import pytest
from starlette.requests import Request

from jarvis.github.streaming import (
    BodyTooLargeError,
    InvalidContentLengthError,
    read_limited_body,
)


def make_request(
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> Request:
    index = 0

    async def receive() -> dict[str, object]:
        nonlocal index
        if index < len(chunks):
            body = chunks[index]
            index += 1
            return {"type": "http.request", "body": body, "more_body": True}
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/webhooks/github",
        "headers": headers,
        "client": ("127.0.0.1", 51234),
    }
    return Request(scope, receive)


def test_chunked_body_over_limit_rejected_without_content_length() -> None:
    request = make_request([], [b"a" * 600, b"b" * 600])
    with pytest.raises(BodyTooLargeError):
        asyncio.run(read_limited_body(request, 1024))


def test_chunked_body_at_limit_accepted() -> None:
    request = make_request([], [b"a" * 512, b"b" * 512])
    assert asyncio.run(read_limited_body(request, 1024)) == b"a" * 512 + b"b" * 512


def test_declared_content_length_over_limit_rejected_before_streaming() -> None:
    async def fail_receive() -> dict[str, object]:
        raise AssertionError("stream must not be read")

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/webhooks/github",
        "headers": [(b"content-length", b"2000")],
        "client": ("127.0.0.1", 51234),
    }
    with pytest.raises(BodyTooLargeError):
        asyncio.run(read_limited_body(Request(scope, fail_receive), 1024))


@pytest.mark.parametrize("declared", ["abc", "-1"])
def test_invalid_content_length_rejected(declared: str) -> None:
    request = make_request([(b"content-length", declared.encode())], [])
    with pytest.raises(InvalidContentLengthError):
        asyncio.run(read_limited_body(request, 1024))
