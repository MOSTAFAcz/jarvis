"""Tests for the minimal read-only GitHub API client."""

from __future__ import annotations

import json
import urllib.error
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest

from jarvis.core.config import Settings
from jarvis.github.api import (
    GitHubAPIClient,
    GitHubAPIError,
    GitHubHTTPError,
    GitHubRateLimitError,
    GitHubResponseError,
    GitHubTimeoutError,
    GitHubTransport,
    InstallationTokenClient,
    create_github_components,
)
from jarvis.github.auth import AppCredentials, GitHubAppJWT, InstallationTokenProvider
from jarvis.github.origins import CrossOriginRedirectError


class FakeResponse:
    def __init__(
        self,
        payload: dict | bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        if isinstance(payload, bytes):
            self.data = payload
        else:
            self.data = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self, amount: int = -1) -> bytes:
        return self.data if amount < 0 else self.data[:amount]

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeOpener:
    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[tuple[Any, float | None]] = []

    def open(self, request: Any, timeout: float | None = None) -> FakeResponse:
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_error(status: int, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.github.com/rate_limit",
        status,
        "error",
        headers or {},
        None,
    )


def provider_for(settings: Settings, tokens: list[str]) -> InstallationTokenProvider:
    signer = GitHubAppJWT(AppCredentials.from_settings(settings))
    calls = 0

    def request_token(jwt: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "token": tokens[min(calls - 1, len(tokens) - 1)],
            "expires_at": "2099-01-01T00:00:00Z",
        }

    return InstallationTokenProvider(
        signer,
        request_token,
        clock=lambda: datetime(2026, 11, 18, 12, 0),
    )


def test_transport_sends_auth_only_to_trusted_url(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse({"resources": {}})])
    transport = GitHubTransport(github_auth_settings, opener=opener)

    result = transport.request_json(
        "GET",
        "/rate_limit",
        headers={"Authorization": "Bearer ghs-test-only"},
    )

    assert result == {"resources": {}}
    request, timeout = opener.requests[0]
    assert request.full_url == "https://api.github.com/rate_limit"
    assert request.get_method() == "GET"
    assert request.headers["Authorization"] == "Bearer ghs-test-only"
    assert timeout == 2.0
    assert request.headers["Accept"] == "application/vnd.github+json"


def test_transport_rejects_untrusted_base_url(github_auth_settings: Settings) -> None:
    import dataclasses

    settings = dataclasses.replace(
        github_auth_settings, github_api_base_url="https://api.github.com"
    )
    object.__setattr__(settings, "github_api_base_url", "http://evil.example")
    with pytest.raises(ValueError, match="must use HTTPS"):
        GitHubTransport(settings, opener=FakeOpener([]))
    settings = dataclasses.replace(github_auth_settings, github_api_base_url="https://api.github.com")
    object.__setattr__(settings, "github_api_base_url", "https://evil.example")
    with pytest.raises(ValueError, match="untrusted GitHub API origin"):
        GitHubTransport(settings, opener=FakeOpener([]))


def test_transport_rejects_write_methods(github_auth_settings: Settings) -> None:
    transport = GitHubTransport(github_auth_settings, opener=FakeOpener([]))
    with pytest.raises(GitHubAPIError, match="only GET and token POST"):
        transport.request_json("DELETE", "/repos/owner/repo")
    with pytest.raises(GitHubAPIError, match="only installation token creation"):
        transport.request_json("POST", "/repos/owner/repo")


def test_transport_rejects_unsafe_paths(github_auth_settings: Settings) -> None:
    transport = GitHubTransport(github_auth_settings, opener=FakeOpener([]))
    with pytest.raises(GitHubAPIError, match="invalid GitHub API path"):
        transport.request_json("GET", "/repos/../secret")
    with pytest.raises(GitHubAPIError, match="invalid GitHub API path"):
        transport.request_json("GET", "//evil.example/path")


def test_token_client_uses_expected_endpoint(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse({"token": "ghs-test", "expires_at": "2099-01-01T00:00:00Z"})])
    transport = GitHubTransport(github_auth_settings, opener=opener)
    client = InstallationTokenClient(transport, 67890)

    response = client.create_token("jwt-test-value")

    assert response["token"] == "ghs-test"
    request, _ = opener.requests[0]
    assert request.full_url == (
        "https://api.github.com/app/installations/67890/access_tokens"
    )
    assert request.get_method() == "POST"
    assert request.headers["Authorization"] == "Bearer jwt-test-value"


def test_api_client_refreshes_token_once_on_401(github_auth_settings: Settings) -> None:
    opener = FakeOpener(
        [
            http_error(401),
            FakeResponse({"name": "repo", "full_name": "owner/repo"}),
        ]
    )
    transport = GitHubTransport(github_auth_settings, opener=opener)
    provider = provider_for(github_auth_settings, ["ghs-old", "ghs-new"])
    client = GitHubAPIClient(transport, provider)

    result = client.get_repository("owner", "repo")

    assert result["full_name"] == "owner/repo"
    assert len(opener.requests) == 2
    assert opener.requests[0][0].headers["Authorization"] == "Bearer ghs-old"
    assert opener.requests[1][0].headers["Authorization"] == "Bearer ghs-new"


def test_api_client_raises_non_401_http_errors(github_auth_settings: Settings) -> None:
    opener = FakeOpener([http_error(404)])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubHTTPError) as exc_info:
        client.get_repository("owner", "missing")
    assert exc_info.value.status_code == 404
    assert len(opener.requests) == 1


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (403, {"X-RateLimit-Remaining": "0"}),
        (429, {"Retry-After": "42"}),
    ],
)
def test_rate_limit_errors_are_typed(
    github_auth_settings: Settings,
    status: int,
    headers: dict[str, str],
) -> None:
    opener = FakeOpener([http_error(status, headers)])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.get_rate_limit()
    assert exc_info.value.status_code == status
    assert exc_info.value.retry_after == (42.0 if status == 429 else None)


def test_timeout_errors_are_typed(github_auth_settings: Settings) -> None:
    opener = FakeOpener([urllib.error.URLError(TimeoutError())])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubTimeoutError):
        client.get_rate_limit()


def test_malformed_json_is_rejected(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse(b"not-json")])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubResponseError, match="invalid JSON"):
        client.get_rate_limit()


def test_oversized_response_is_rejected(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse(b"x" * (1024 * 1024 + 1))])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubResponseError, match="too large"):
        client.get_rate_limit()


def test_cross_origin_redirect_is_wrapped_as_api_error(github_auth_settings: Settings) -> None:
    opener = FakeOpener([CrossOriginRedirectError("blocked")])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubAPIError, match="redirect rejected"):
        client.get_rate_limit()


def test_api_client_has_no_write_methods(github_auth_settings: Settings) -> None:
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=FakeOpener([])),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    assert not hasattr(client, "post")
    assert not hasattr(client, "put")
    assert not hasattr(client, "patch")
    assert not hasattr(client, "delete")


def test_repository_names_are_validated(github_auth_settings: Settings) -> None:
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=FakeOpener([])),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubAPIError, match="invalid GitHub owner"):
        client.get_repository("../evil", "repo")
    with pytest.raises(GitHubAPIError, match="invalid GitHub repository"):
        client.get_repository("owner", "bad?name")


def test_create_github_components(github_auth_settings: Settings) -> None:
    credentials, provider, api = create_github_components(github_auth_settings)
    assert credentials.app_id == "12345"
    assert credentials.installation_id == 67890
    assert isinstance(provider, InstallationTokenProvider)
    assert isinstance(api, GitHubAPIClient)


def test_security_headers_cannot_be_overridden(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse({"ok": True})])
    transport = GitHubTransport(github_auth_settings, opener=opener)

    transport.request_json(
        "GET",
        "/rate_limit",
        headers={
            "Authorization": "Bearer ghs-test",
            "Accept": "text/plain",
            "X-GitHub-Api-Version": "evil",
        },
    )

    request, _ = opener.requests[0]
    assert request.headers["Authorization"] == "Bearer ghs-test"
    assert request.headers["Accept"] == "application/vnd.github+json"
    assert request.get_header("X-github-api-version") == "2022-11-28"


def test_post_is_limited_to_installation_token_endpoints(
    github_auth_settings: Settings,
) -> None:
    transport = GitHubTransport(github_auth_settings, opener=FakeOpener([]))
    with pytest.raises(GitHubAPIError, match="only installation token creation"):
        transport.request_json("POST", "/app/installations/1/access_tokens/evil")


@pytest.mark.parametrize(
    ("method", "args", "expected_path"),
    [
        ("get_issue", ("owner", "repo", 7), "/repos/owner/repo/issues/7"),
        ("get_pull_request", ("owner", "repo", "7"), "/repos/owner/repo/pulls/7"),
        (
            "get_issue_comment",
            ("owner", "repo", 99),
            "/repos/owner/repo/issues/comments/99",
        ),
        (
            "get_workflow_run",
            ("owner", "repo", 99),
            "/repos/owner/repo/actions/runs/99",
        ),
        (
            "get_commit",
            ("owner", "repo", "ABCDEF1234567890"),
            "/repos/owner/repo/commits/abcdef1234567890",
        ),
    ],
)
def test_context_methods_are_read_only_and_validated(
    github_auth_settings: Settings,
    method: str,
    args: tuple[object, ...],
    expected_path: str,
) -> None:
    opener = FakeOpener([FakeResponse({"ok": True})])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )

    assert getattr(client, method)(*args) == {"ok": True}
    request, _ = opener.requests[0]
    assert request.full_url == f"https://api.github.com{expected_path}"
    assert request.get_method() == "GET"


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("get_issue", ("owner", "repo", 0)),
        ("get_issue", ("owner", "repo", "²")),
        ("get_issue", ("owner", "repo", "١٢٣")),
        ("get_pull_request", ("owner", "repo", "abc")),
        ("get_issue_comment", ("owner", "repo", -1)),
        ("get_workflow_run", ("owner", "repo", "")),
        ("get_commit", ("owner", "repo", "not-a-sha")),
    ],
)
def test_context_methods_reject_invalid_identifiers(
    github_auth_settings: Settings,
    method: str,
    args: tuple[object, ...],
) -> None:
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=FakeOpener([])),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubAPIError, match="invalid GitHub"):
        getattr(client, method)(*args)


def test_403_with_retry_after_is_rate_limited(github_auth_settings: Settings) -> None:
    opener = FakeOpener([http_error(403, {"Retry-After": "7", "X-RateLimit-Remaining": "10"})])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.get_rate_limit()
    assert exc_info.value.retry_after == 7.0


def test_http_date_retry_after_is_parsed(github_auth_settings: Settings) -> None:
    moment = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    opener = FakeOpener([http_error(429, {"Retry-After": moment})])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.get_rate_limit()
    assert exc_info.value.retry_after is not None
    assert 25 <= exc_info.value.retry_after <= 31


def test_403_rate_limit_reset_is_parsed(github_auth_settings: Settings) -> None:
    reset_at = int((datetime.now(UTC) + timedelta(seconds=30)).timestamp())
    opener = FakeOpener(
        [
            http_error(
                403,
                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset_at)},
            )
        ]
    )
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.get_rate_limit()
    assert exc_info.value.retry_after is not None
    assert 25 <= exc_info.value.retry_after <= 31


def test_403_rate_limit_reset_after_is_parsed(github_auth_settings: Settings) -> None:
    opener = FakeOpener(
        [
            http_error(
                403,
                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "12"},
            )
        ]
    )
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.get_rate_limit()
    assert exc_info.value.retry_after == 12.0


def test_deeply_nested_json_response_is_rejected(github_auth_settings: Settings) -> None:
    opener = FakeOpener([FakeResponse(b"[" * 10000 + b"]" * 10000)])
    client = GitHubAPIClient(
        GitHubTransport(github_auth_settings, opener=opener),
        provider_for(github_auth_settings, ["ghs-test"]),
    )
    with pytest.raises(GitHubResponseError, match="invalid JSON"):
        client.get_rate_limit()
