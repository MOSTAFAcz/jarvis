"""Tests for trusted GitHub API origin enforcement."""

from __future__ import annotations

import urllib.request

import pytest

from jarvis.github.origins import (
    DEFAULT_GITHUB_API_ORIGINS,
    CrossOriginRedirectError,
    TrustedOriginRedirectHandler,
    assert_trusted_api_url,
    extract_origin,
    normalize_origin,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://api.github.com", "https://api.github.com"),
        ("https://api.github.com/", "https://api.github.com"),
        ("https://GHE.Example.COM:443", "https://ghe.example.com:443"),
    ],
)
def test_normalize_origin(value: str, expected: str) -> None:
    assert normalize_origin(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "http://api.github.com",
        "https://api.github.com/path",
        "https://user@api.github.com",
        "https://api.github.com?x=1",
        "not-a-url",
    ],
)
def test_invalid_origins_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid GitHub API origin|must use HTTPS"):
        normalize_origin(value)


def test_extract_origin_allows_paths_but_rejects_credentials() -> None:
    assert extract_origin("https://api.github.com/app/installations/1/access_tokens") == (
        "https://api.github.com"
    )
    with pytest.raises(ValueError, match="must not contain credentials"):
        extract_origin("https://token@api.github.com/app")


def test_trusted_url_check() -> None:
    assert_trusted_api_url(
        "https://api.github.com/app/installations/1/access_tokens",
        DEFAULT_GITHUB_API_ORIGINS,
    )
    with pytest.raises(ValueError, match="untrusted GitHub API origin"):
        assert_trusted_api_url(
            "https://api.github.com.evil.example/app",
            DEFAULT_GITHUB_API_ORIGINS,
        )


def test_redirect_handler_blocks_cross_origin_redirect() -> None:
    handler = TrustedOriginRedirectHandler(DEFAULT_GITHUB_API_ORIGINS)
    request = urllib.request.Request("https://api.github.com/app")
    with pytest.raises(CrossOriginRedirectError):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://evil.example/app",
        )


def test_redirect_handler_rejects_cross_origin_even_when_trusted() -> None:
    handler = TrustedOriginRedirectHandler(
        ("https://api.github.com", "https://ghe.example.com")
    )
    request = urllib.request.Request("https://api.github.com/app")
    with pytest.raises(CrossOriginRedirectError, match="cross-origin redirect"):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://ghe.example.com/app",
        )


def test_redirect_handler_allows_same_origin_redirect() -> None:
    handler = TrustedOriginRedirectHandler(DEFAULT_GITHUB_API_ORIGINS)
    request = urllib.request.Request("https://api.github.com/app")
    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://api.github.com/app/installations/1/access_tokens",
    )
    assert redirected is not None
    assert redirected.full_url == "https://api.github.com/app/installations/1/access_tokens"


def test_redirect_handler_allows_relative_same_origin_redirect() -> None:
    handler = TrustedOriginRedirectHandler(DEFAULT_GITHUB_API_ORIGINS)
    request = urllib.request.Request("https://api.github.com/app")
    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "/app/installations/1/access_tokens",
    )
    assert redirected is not None
    assert redirected.full_url == "https://api.github.com/app/installations/1/access_tokens"
