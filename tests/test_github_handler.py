"""Tests for read-only GitHub webhook context processing."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.api import GitHubRateLimitError
from jarvis.github.handler import (
    SUPPORTED_EVENTS,
    ContextError,
    GitHubJobHandler,
    InstallationMismatchError,
)
from jarvis.github.queue import ClaimedJob
from jarvis.github.repository import DeliveryRecord, record_delivery
from jarvis.main import create_app

DELIVERY_ID = "11111111-2222-3333-4444-555555555555"


class FakeAPI:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.error: Exception | None = None

    def _call(self, name: str, *args: object) -> dict[str, Any]:
        self.calls.append((name, args))
        if self.error is not None:
            raise self.error
        return {
            "id": 99,
            "number": 7,
            "state": "open",
            "comments": 2,
            "draft": False,
            "merged": False,
            "updated_at": "2026-11-18T00:00:00Z",
            "status": "completed",
            "conclusion": "success",
            "event": "push",
            "head_sha": "abcdef1234567890",
            "run_started_at": "2026-11-18T00:00:00Z",
            "created_at": "2026-11-18T00:00:00Z",
            "head": {"sha": "abcdef1234567890"},
            "base": {"ref": "main"},
            "stats": {"total": 4},
        }

    def get_issue(self, *args: object) -> dict[str, Any]:
        return self._call("get_issue", *args)

    def get_pull_request(self, *args: object) -> dict[str, Any]:
        return self._call("get_pull_request", *args)

    def get_issue_comment(self, *args: object) -> dict[str, Any]:
        return self._call("get_issue_comment", *args)

    def get_workflow_run(self, *args: object) -> dict[str, Any]:
        return self._call("get_workflow_run", *args)

    def get_commit(self, *args: object) -> dict[str, Any]:
        return self._call("get_commit", *args)


def issue_payload() -> dict[str, Any]:
    return {
        "action": "opened",
        "installation": {"id": 67890},
        "repository": {"full_name": "owner/repo"},
        "issue": {"number": 7},
    }


def make_handler(
    settings: Settings,
    api: FakeAPI,
    *,
    event: str = "issues",
    payload: dict[str, Any] | None = None,
    payload_text: str | None = None,
    repository: str = "owner/repo",
) -> tuple[GitHubJobHandler, ClaimedJob]:
    database = Database(settings.db_path)
    database.initialize()
    body = payload if payload is not None else issue_payload()
    payload_json = payload_text if payload_text is not None else json.dumps(body)
    record = DeliveryRecord(
        delivery_id=DELIVERY_ID,
        event=event,
        action="opened",
        repository=repository,
        installation_id="67890",
        payload=payload_json,
    )
    record_delivery(database, record, 3)
    job = ClaimedJob(
        id=1,
        delivery_id=DELIVERY_ID,
        kind="github.event",
        attempts=1,
        max_attempts=3,
        worker_id="worker-test",
        locked_at="2026-11-18T00:00:00.000+00:00",
        lease_expires_at="2026-11-18T00:10:00.000+00:00",
    )
    return GitHubJobHandler(database, settings.github_installation_id, api), job


def test_supported_event_allowlist_is_explicit() -> None:
    assert SUPPORTED_EVENTS == {
        "issues",
        "pull_request",
        "issue_comment",
        "workflow_run",
        "push",
    }


@pytest.mark.parametrize(
    ("event", "payload", "expected_method"),
    [
        ("issues", issue_payload(), "get_issue"),
        (
            "pull_request",
            {
                "installation": {"id": 67890},
                "repository": {"full_name": "owner/repo"},
                "number": 7,
                "pull_request": {"number": 7},
            },
            "get_pull_request",
        ),
        (
            "issue_comment",
            {
                "installation": {"id": 67890},
                "repository": {"full_name": "owner/repo"},
                "comment": {"id": 99},
                "issue": {"number": 7},
            },
            "get_issue_comment",
        ),
        (
            "workflow_run",
            {
                "installation": {"id": 67890},
                "repository": {"full_name": "owner/repo"},
                "workflow_run": {"id": 99},
            },
            "get_workflow_run",
        ),
        (
            "push",
            {
                "installation": {"id": 67890},
                "repository": {"full_name": "owner/repo"},
                "after": "abcdef1234567890",
            },
            "get_commit",
        ),
    ],
)
def test_supported_events_fetch_minimal_context(
    github_auth_settings: Settings,
    event: str,
    payload: dict[str, Any],
    expected_method: str,
) -> None:
    api = FakeAPI()
    handler, job = make_handler(github_auth_settings, api, event=event, payload=payload)

    asyncio.run(handler.handle(job))

    assert [call[0] for call in api.calls] == [expected_method]
    assert handler.last_context is not None
    assert handler.last_context.event == event
    assert handler.last_context.repository == "owner/repo"
    assert handler.last_context.context


def test_unsupported_event_is_ignored_safely(github_auth_settings: Settings) -> None:
    api = FakeAPI()
    handler, job = make_handler(github_auth_settings, api, event="ping")

    asyncio.run(handler.handle(job))

    assert api.calls == []
    assert handler.last_context is None
    with handler.database.connection() as connection:
        row = connection.execute(
            "SELECT outcome, detail FROM github_audit WHERE outcome = 'context_ignored'"
        ).fetchone()
    assert row is not None
    assert row["detail"] == "event=ping"


def test_audit_values_are_sanitized(github_auth_settings: Settings) -> None:
    api = FakeAPI()
    handler, job = make_handler(
        github_auth_settings, api, event="ping\nX-Evil: 1", repository="owner/repo"
    )

    asyncio.run(handler.handle(job))

    with handler.database.connection() as connection:
        rows = connection.execute(
            "SELECT event, detail FROM github_audit WHERE outcome = 'context_ignored'"
        ).fetchall()
    assert rows
    assert all(row["event"] == "unknown" for row in rows)
    assert all("X-Evil" not in row["detail"] for row in rows)


def test_installation_mismatch_is_rejected(github_auth_settings: Settings) -> None:
    payload = issue_payload()
    payload["installation"]["id"] = 99999
    api = FakeAPI()
    handler, job = make_handler(github_auth_settings, api, payload=payload)

    with pytest.raises(InstallationMismatchError):
        asyncio.run(handler.handle(job))
    assert api.calls == []


def test_malformed_payload_is_rejected(github_auth_settings: Settings) -> None:
    handler, job = make_handler(github_auth_settings, FakeAPI())
    with handler.database.connection() as connection:
        connection.execute(
            "UPDATE github_events SET payload = ? WHERE delivery_id = ?",
            ("{not-json", DELIVERY_ID),
        )
        connection.commit()

    with pytest.raises(ContextError, match="invalid webhook payload"):
        asyncio.run(handler.handle(job))


def test_deeply_nested_payload_is_rejected(github_auth_settings: Settings) -> None:
    payload_text = '{"note":' + "[" * 10000 + "]" * 10000 + "}"
    handler, job = make_handler(
        github_auth_settings,
        FakeAPI(),
        payload_text=payload_text,
    )

    with pytest.raises(ContextError, match="invalid webhook payload"):
        asyncio.run(handler.handle(job))


def test_missing_event_identifier_is_rejected(github_auth_settings: Settings) -> None:
    payload = issue_payload()
    payload["issue"] = {}
    handler, job = make_handler(github_auth_settings, FakeAPI(), payload=payload)

    with pytest.raises(ContextError, match="missing event identifier"):
        asyncio.run(handler.handle(job))


def test_non_ascii_event_identifier_is_rejected(github_auth_settings: Settings) -> None:
    payload = issue_payload()
    payload["issue"]["number"] = "١٢٣"
    handler, job = make_handler(github_auth_settings, FakeAPI(), payload=payload)

    with pytest.raises(ContextError, match="missing event identifier"):
        asyncio.run(handler.handle(job))


def test_rate_limit_error_preserves_retry_after(github_auth_settings: Settings) -> None:
    api = FakeAPI()
    api.error = GitHubRateLimitError(403, 42.0)
    handler, job = make_handler(github_auth_settings, api)

    with pytest.raises(GitHubRateLimitError) as exc_info:
        asyncio.run(handler.handle(job))
    assert exc_info.value.retry_after == 42.0


def test_duplicate_processing_is_safe_and_transient(
    github_auth_settings: Settings,
) -> None:
    api = FakeAPI()
    handler, job = make_handler(github_auth_settings, api)

    asyncio.run(handler.handle(job))
    asyncio.run(handler.handle(job))

    assert len(api.calls) == 2
    assert handler.last_context is not None
    with handler.database.connection() as connection:
        tables = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert "github_context" not in tables
    assert b"ghs-" not in github_auth_settings.db_path.read_bytes()


def test_handler_receives_no_settings_or_credentials(github_auth_settings: Settings) -> None:
    handler, _ = make_handler(github_auth_settings, FakeAPI())
    assert not hasattr(handler, "settings")
    assert not hasattr(handler, "token_provider")


def test_missing_installation_is_rejected(github_auth_settings: Settings) -> None:
    payload = issue_payload()
    del payload["installation"]
    handler, job = make_handler(github_auth_settings, FakeAPI(), payload=payload)

    with pytest.raises(InstallationMismatchError):
        asyncio.run(handler.handle(job))


def test_deleted_push_does_not_call_api(github_auth_settings: Settings) -> None:
    payload = {
        "installation": {"id": 67890},
        "repository": {"full_name": "owner/repo"},
        "after": "0" * 40,
        "deleted": True,
    }
    api = FakeAPI()
    handler, job = make_handler(
        github_auth_settings, api, event="push", payload=payload
    )

    asyncio.run(handler.handle(job))

    assert api.calls == []
    assert handler.last_context is not None
    assert handler.last_context.context["commit"]["deleted"] is True


def test_failed_processing_clears_previous_context(github_auth_settings: Settings) -> None:
    api = FakeAPI()
    handler, job = make_handler(github_auth_settings, api)
    asyncio.run(handler.handle(job))
    assert handler.last_context is not None

    api.error = GitHubRateLimitError(429, 1.0)
    with pytest.raises(GitHubRateLimitError):
        asyncio.run(handler.handle(job))
    assert handler.last_context is None


def test_lifecycle_wiring_uses_real_handler(
    github_worker_auth_settings: Settings,
) -> None:
    with TestClient(create_app(github_worker_auth_settings)) as client:
        app = client.app
        assert app.state.worker is not None
        assert isinstance(app.state.worker.handler, GitHubJobHandler)
        assert app.state.github_api is not None
    assert app.state.worker is None
    assert app.state.github_api is None


def test_disabled_configuration_has_no_github_components(client: TestClient) -> None:
    app = client.app
    assert app.state.worker is None
    assert app.state.github_api is None
