"""GitHub webhook signature verification."""

from __future__ import annotations

import hashlib
import hmac
import re

_SIGNATURE_PATTERN = re.compile(r"sha256=[0-9a-f]{64}")


class SignatureError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def verify_signature(raw_body: bytes, header: str | None, secret: str) -> None:
    if header is None:
        raise SignatureError("missing_header")
    if not _SIGNATURE_PATTERN.fullmatch(header):
        raise SignatureError("malformed_header")
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(header, expected):
        raise SignatureError("mismatch")
