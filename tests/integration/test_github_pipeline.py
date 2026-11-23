"""Full webhook-to-audit integration scenarios with a mocked GitHub transport."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import pytest


def base_payload(event: str) -> dict[str, Any]:
    return {
        "action": "opened",
        "repository": {"full_name": "owner/repo"},
        "installation": {"id": 67890},
        "event": event,
    }


@pytest.mark.parametrize(
    ("event", "extra", "api_path", "api_response"),
    [
        (
            "issues",
            {"issue": {"number": 42}},
            "/repos/owner/repo/issues/42",
            {"number": 42, "state": "open", "comments": 1},
        ),
        (
            "pull_request",
            {"number": 7, "pull_request": {"number": 7}},
            "/repos/owner/repo/pulls/7",
            {"number": 7, "state": "open", "head": {"sha": "abc123"}, "base": {"ref": "main"}},
        ),
        (
            "issue_comment",
            {"comment": {"id": 99}},
            "/repos/owner/repo/issues/comments/99",
            {"id": 99, "created_at": "2026-01-01T00:00:00Z"},
        ),
        (
            "workflow_run",
            {"workflow_run": {"id": 123}},
            "/repos/owner/repo/actions/runs/123",
            {"id": 123, "status": "completed", "conclusion": "success"},
        ),
        (
            "push",
            {"after": "abcdef123456"},
            "/repos/owner/repo/commits/abcdef123456",
            {"id": "abcdef123456", "stats": {"total": 3}},
        ),
    ],
)
def test_supported_event_full_pipeline(
    github_environment: Any,
    event: str,
    extra: dict[str, Any],
    api_path: str,
    api_response: dict[str, Any],
) -> None:
    env = github_environment
    env.opener.respond(api_path, api_response)
    payload = base_payload(event) | extra
    response = env.post_webhook(event, payload)

    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}
    delivery_id = env.delivery_ids[-1]
    assert env.wait_for_job(delivery_id) == "done"
    assert api_path in env.opener.requests
    outcomes = env.audit_outcomes(delivery_id)
    assert "accepted" in outcomes
    assert "job_claimed" in outcomes
    assert "context_fetched" in outcomes
    assert "job_completed" in outcomes


def test_duplicate_delivery_creates_one_job(github_environment: Any) -> None:
    env = github_environment
    env.opener.respond(
        "/repos/owner/repo/issues/42",
        {"number": 42, "state": "open"},
    )
    delivery_id = "11111111-2222-3333-4444-555555555555"
    payload = base_payload("issues") | {"issue": {"number": 42}}
    first = env.post_webhook("issues", payload, delivery_id=delivery_id)
    second = env.post_webhook("issues", payload, delivery_id=delivery_id)

    assert first.status_code == 202
    assert first.json() == {"status": "accepted"}
    assert second.status_code == 202
    assert second.json() == {"status": "duplicate"}
    assert env.wait_for_job(delivery_id) == "done"
    assert env.opener.requests.count("/repos/owner/repo/issues/42") == 1
    assert "duplicate_delivery" in env.audit_outcomes(delivery_id)


def test_invalid_signature_never_reaches_database(
    github_environment: Any,
) -> None:
    env = github_environment
    response = env.post_webhook(
        "issues",
        base_payload("issues") | {"issue": {"number": 42}},
        signature="sha256=" + "0" * 64,
    )
    assert response.status_code == 401
    assert response.json() == {"status": "rejected"}
    assert env.opener.requests == []
    with env.database.connection() as connection:
        for table in ("github_events", "github_jobs", "github_audit"):
            count = connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()
            assert int(count["count"]) == 0


def test_malformed_json_is_rejected(github_environment: Any) -> None:
    env = github_environment
    body = b'{"repository":'
    digest = hmac.new(
        str(env.settings.github_webhook_secret).encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    response = env.client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Delivery": "22222222-3333-4444-5555-666666666666",
            "X-GitHub-Event": "issues",
            "X-Hub-Signature-256": f"sha256={digest}",
        },
    )
    assert response.status_code == 400
    assert response.json() == {"status": "rejected"}
    assert env.opener.requests == []


def test_missing_repository_dead_letters_without_api_call(
    github_environment: Any,
) -> None:
    env = github_environment
    payload = {
        "action": "opened",
        "installation": {"id": 67890},
        "issue": {"number": 42},
    }
    response = env.post_webhook("issues", payload)
    assert response.status_code == 202
    delivery_id = env.delivery_ids[-1]
    assert env.wait_for_job(delivery_id) == "dead"
    assert env.opener.requests == []
    assert "dead_letter" in env.audit_outcomes(delivery_id)


def test_deleted_branch_skips_commit_fetch(github_environment: Any) -> None:
    env = github_environment
    payload = base_payload("push") | {
        "after": "0" * 40,
        "deleted": True,
    }
    response = env.post_webhook("push", payload)
    assert response.status_code == 202
    delivery_id = env.delivery_ids[-1]
    assert env.wait_for_job(delivery_id) == "done"
    assert env.opener.requests == []
    assert "context_fetched" in env.audit_outcomes(delivery_id)


def test_unexpected_api_response_dead_letters(
    github_environment: Any,
) -> None:
    env = github_environment
    path = "/repos/owner/repo/issues/42"
    env.opener.fail(path, 500)
    env.opener.fail(path, 500)
    env.opener.fail(path, 500)
    response = env.post_webhook(
        "issues",
        base_payload("issues") | {"issue": {"number": 42}},
    )
    assert response.status_code == 202
    delivery_id = env.delivery_ids[-1]
    assert env.wait_for_job(delivery_id) == "dead"
    assert path in env.opener.requests
    outcomes = env.audit_outcomes(delivery_id)
    assert "retry_scheduled" in outcomes
    assert "dead_letter" in outcomes
