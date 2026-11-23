"""Tests for GitHub webhook signature verification."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from jarvis.github.signature import SignatureError, verify_signature

SECRET = "test-webhook-secret"
BODY = b'{"action":"opened","note":"sensitive"}'


def signed_body(body: bytes = BODY, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_valid_signature_accepted() -> None:
    verify_signature(BODY, signed_body(), SECRET)


def test_signature_is_bound_to_exact_bytes() -> None:
    with pytest.raises(SignatureError, match="mismatch"):
        verify_signature(BODY + b" ", signed_body(), SECRET)


@pytest.mark.parametrize(
    ("header", "reason"),
    [
        (None, "missing_header"),
        ("", "malformed_header"),
        ("sha256=", "malformed_header"),
        ("sha1=" + "a" * 64, "malformed_header"),
        ("sha256=" + "A" * 64, "malformed_header"),
        ("sha256=" + "a" * 63, "malformed_header"),
        ("sha256=" + "a" * 65, "malformed_header"),
        ("raw-" + "a" * 64, "malformed_header"),
        (signed_body() + "x", "malformed_header"),
        (signed_body(secret="wrong-secret"), "mismatch"),
    ],
)
def test_invalid_signatures_rejected(header: str | None, reason: str) -> None:
    with pytest.raises(SignatureError) as exc_info:
        verify_signature(BODY, header, SECRET)
    assert exc_info.value.reason == reason
