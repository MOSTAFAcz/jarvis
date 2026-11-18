"""Trusted GitHub API origin helpers."""

from __future__ import annotations

import urllib.request
from urllib.parse import urljoin, urlsplit

DEFAULT_GITHUB_API_ORIGIN = "https://api.github.com"
DEFAULT_GITHUB_API_ORIGINS: tuple[str, ...] = (DEFAULT_GITHUB_API_ORIGIN,)


class CrossOriginRedirectError(ValueError):
    """Raised when a redirect leaves the explicitly trusted GitHub API origin."""


def extract_origin(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"GitHub API URL must use HTTPS with a host: {url!r}")
    if parts.username or parts.password:
        raise ValueError(f"GitHub API URL must not contain credentials: {url!r}")
    return f"https://{parts.netloc.lower()}"


def normalize_origin(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"Invalid GitHub API origin: {value!r}")
    if (
        parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"Invalid GitHub API origin: {value!r}")
    return f"https://{parts.netloc.lower()}"


def normalize_api_base_url(value: str) -> str:
    origin = extract_origin(value)
    parts = urlsplit(value)
    if parts.query or parts.fragment:
        raise ValueError(f"Invalid GitHub API base URL: {value!r}")
    path = parts.path.rstrip("/")
    if ".." in path.split("/") or any(
        segment and not segment.replace("-", "").replace("_", "").replace(".", "").isalnum()
        for segment in path.split("/")
    ):
        raise ValueError(f"Invalid GitHub API base URL path: {value!r}")
    return f"{origin}{path}"


def assert_trusted_api_url(url: str, allowed_origins: tuple[str, ...]) -> None:
    origin = extract_origin(url)
    if origin not in allowed_origins:
        raise ValueError(f"untrusted GitHub API origin: {origin}")


class TrustedOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_origins: tuple[str, ...]) -> None:
        self.allowed_origins = tuple(allowed_origins)

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        absolute_url = urljoin(req.full_url, newurl)
        try:
            assert_trusted_api_url(absolute_url, self.allowed_origins)
            if extract_origin(absolute_url) != extract_origin(req.full_url):
                raise ValueError(f"cross-origin redirect rejected: {absolute_url!r}")
        except ValueError as exc:
            raise CrossOriginRedirectError(str(exc)) from exc
        return super().redirect_request(req, fp, code, msg, headers, absolute_url)
