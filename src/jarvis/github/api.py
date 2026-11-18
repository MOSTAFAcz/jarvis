"""Minimal read-only GitHub API client with App authentication."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from jarvis.github.auth import AppCredentials, GitHubAppJWT, InstallationTokenProvider

from .origins import (
    CrossOriginRedirectError,
    TrustedOriginRedirectHandler,
    assert_trusted_api_url,
    normalize_api_base_url,
)

if TYPE_CHECKING:
    from jarvis.core.config import Settings

MAX_RESPONSE_BYTES = 1024 * 1024
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._~/-]*$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


class GitHubAPIError(RuntimeError):
    pass


class GitHubHTTPError(GitHubAPIError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"GitHub API returned HTTP {status_code}")
        self.status_code = status_code


class GitHubRateLimitError(GitHubHTTPError):
    def __init__(self, status_code: int, retry_after: float | None) -> None:
        super().__init__(status_code)
        self.retry_after = retry_after


class GitHubTimeoutError(GitHubAPIError):
    pass


class GitHubResponseError(GitHubAPIError):
    pass


def _validate_path(path: str) -> None:
    if path.startswith("//") or not _SAFE_PATH.fullmatch(path) or ".." in path.split("/"):
        raise GitHubAPIError("invalid GitHub API path")


def _validate_name(value: str, name: str) -> None:
    if not value or not _SAFE_NAME.fullmatch(value) or ".." in value:
        raise GitHubAPIError(f"invalid GitHub {name}")


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


class GitHubTransport:
    def __init__(self, settings: Settings, *, opener: Any | None = None) -> None:
        self.base_url = normalize_api_base_url(settings.github_api_base_url)
        self.allowed_origins = tuple(settings.github_allowed_api_origins)
        self.timeout = settings.github_api_timeout_seconds
        assert_trusted_api_url(self.base_url, self.allowed_origins)
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            TrustedOriginRedirectHandler(self.allowed_origins),
        )

    def request_json(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        verb = method.upper()
        if verb == "POST" and not (
            path.startswith("/app/installations/") and path.endswith("/access_tokens")
        ):
            raise GitHubAPIError("only installation token creation may use POST")
        if verb not in {"GET", "POST"}:
            raise GitHubAPIError("only GET and token POST requests are allowed")
        _validate_path(path)

        url = f"{self.base_url}{path}"
        assert_trusted_api_url(url, self.allowed_origins)
        request_headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "jarvis-phase2",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        allowed_headers = {"Authorization", "Content-Type", "Content-Length"}
        if headers:
            request_headers.update(
                {key: value for key, value in dict(headers).items() if key in allowed_headers}
            )
        request = urllib.request.Request(
            url,
            data=None,
            headers=request_headers,
            method=verb,
        )

        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise GitHubResponseError("GitHub API response too large")
                return _parse_json_object(data)
        except CrossOriginRedirectError:
            raise GitHubAPIError("GitHub API redirect rejected") from None
        except urllib.error.HTTPError as exc:
            status_code = int(exc.code)
            retry_after = _parse_retry_after(exc.headers.get("Retry-After"))
            remaining = exc.headers.get("X-RateLimit-Remaining")
            if status_code == 429 or (status_code == 403 and remaining == "0"):
                raise GitHubRateLimitError(status_code, retry_after) from None
            raise GitHubHTTPError(status_code) from None
        except TimeoutError:
            raise GitHubTimeoutError() from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise GitHubTimeoutError() from None
            raise GitHubAPIError("GitHub API network error") from None
        except OSError:
            raise GitHubAPIError("GitHub API network error") from None


def _parse_json_object(data: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise GitHubResponseError("GitHub API returned invalid JSON") from None
    if not isinstance(payload, dict):
        raise GitHubResponseError("GitHub API response must be an object")
    return payload


class InstallationTokenClient:
    def __init__(self, transport: GitHubTransport, installation_id: int) -> None:
        self.transport = transport
        self.path = f"/app/installations/{installation_id}/access_tokens"

    def create_token(self, jwt: str) -> dict[str, Any]:
        return self.transport.request_json(
            "POST",
            self.path,
            headers={"Authorization": f"Bearer {jwt}"},
        )


class GitHubAPIClient:
    def __init__(
        self,
        transport: GitHubTransport,
        token_provider: InstallationTokenProvider,
    ) -> None:
        self.transport = transport
        self.token_provider = token_provider

    def get_json(self, path: str) -> dict[str, Any]:
        token = self.token_provider.get_token()
        try:
            return self._get(path, token)
        except GitHubHTTPError as exc:
            if exc.status_code != 401:
                raise
            token = self.token_provider.refresh()
            return self._get(path, token)

    def get_rate_limit(self) -> dict[str, Any]:
        return self.get_json("/rate_limit")

    def get_repository(self, owner: str, repo: str) -> dict[str, Any]:
        _validate_name(owner, "owner")
        _validate_name(repo, "repository")
        return self.get_json(f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}")

    def _get(self, path: str, token: str) -> dict[str, Any]:
        return self.transport.request_json(
            "GET",
            path,
            headers={"Authorization": f"Bearer {token}"},
        )


def create_github_components(settings: Settings) -> tuple[
    AppCredentials,
    InstallationTokenProvider,
    GitHubAPIClient,
]:
    credentials = AppCredentials.from_settings(settings)
    signer = GitHubAppJWT(credentials)
    transport = GitHubTransport(settings)
    token_client = InstallationTokenClient(transport, credentials.installation_id)
    provider = InstallationTokenProvider(signer, token_client.create_token)
    api = GitHubAPIClient(transport, provider)
    return credentials, provider, api
