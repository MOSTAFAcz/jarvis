"""Streaming request body size enforcement."""

from __future__ import annotations

from fastapi import Request


class BodyLimitError(ValueError):
    status_code = 400
    reason = "invalid_body"


class InvalidContentLengthError(BodyLimitError):
    status_code = 400
    reason = "invalid_content_length"


class BodyTooLargeError(BodyLimitError):
    status_code = 413
    reason = "body_too_large"


async def read_limited_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError as exc:
            raise InvalidContentLengthError from exc
        if declared_size < 0:
            raise InvalidContentLengthError
        if declared_size > limit:
            raise BodyTooLargeError

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise BodyTooLargeError
        body.extend(chunk)
    return bytes(body)
