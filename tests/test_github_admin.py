"""Tests for read-only local GitHub administration endpoints."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jarvis.api import admin as admin_module
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.queue import claim_job, complete_job, fail_job
from jarvis.github.repository import DeliveryRecord, record_delivery
from jarvis.github.worker import queue_config_from_settings
from jarvis.main import create_app

LOCAL = ("127.0.0.1", 51234)
REMOTE = ("203.0.113.10", 51234)
ADMIN_PATHS = (
    "/github/admin/status",
    "/github/admin/events",
    "/github/admin/jobs",
    "/github/admin/audit",
)


def delivery(event: str = "issues") -> DeliveryRecord:
    return DeliveryRecord(
        delivery_id=str(uuid.uuid4()),
        event=event,
        action="opened",
        repository="owner/repo",
        installation_id="67890",
        payload=json.dumps(
            {
                "action": "opened",
                "repository": {"full_name": "owner/repo"},
                "installation": {"id": 67890},
                "issue": {"title": "secret issue body"},
            }
        ),
    )


def seed(database: Database, settings: Settings) -> list[DeliveryRecord]:
    records = [delivery(), delivery("push")]
    for record in records:
        assert record_delivery(database, record, settings.github_max_attempts)
    config = queue_config_from_settings(settings)
    claimed = claim_job(database, config=config, worker_id="admin-test")
    assert claimed is not None
    complete_job(database, job=claimed)
    return records


def test_admin_endpoints_require_loopback(settings: Settings) -> None:
    with TestClient(create_app(settings), client=REMOTE) as remote:
        for path in ADMIN_PATHS:
            response = remote.get(path)
            assert response.status_code == 403
            response = remote.get(path, headers={"X-Forwarded-For": "127.0.0.1"})
            assert response.status_code == 403


def test_admin_endpoints_reject_proxy_headers_from_loopback(settings: Settings) -> None:
    with TestClient(create_app(settings), client=LOCAL) as client:
        for path in ADMIN_PATHS:
            response = client.get(path, headers={"X-Forwarded-For": "127.0.0.1"})
            assert response.status_code == 403


def test_admin_status_reports_state_without_secrets(worker_settings: Settings) -> None:
    with TestClient(create_app(worker_settings), client=LOCAL) as client:
        response = client.get("/github/admin/status")

    assert response.status_code == 200
    body = response.json()
    assert body["github_enabled"] is True
    assert body["webhook_enabled"] is True
    assert body["worker_enabled"] is True
    assert body["worker_running"] is True
    assert body["worker_id"]
    assert body["queue"]["max_attempts"] == worker_settings.github_max_attempts
    assert body["api_timeout_seconds"] == worker_settings.github_api_timeout_seconds
    assert body["api_configured"] is True
    assert body["api_available"] is True
    assert body["database_healthy"] is True
    assert body["metrics"]["jobs"]["queued"] >= 0
    assert "audit_by_outcome" in body["metrics"]
    assert "oldest_queued_seconds" in body["metrics"]
    text = response.text
    assert "test-webhook-secret" not in text
    assert "PRIVATE KEY" not in text
    assert "ghs-" not in text


def test_admin_status_exposes_derived_metrics(github_auth_settings: Settings) -> None:
    with TestClient(create_app(github_auth_settings), client=LOCAL) as client:
        seed(client.app.state.database, github_auth_settings)
        response = client.get("/github/admin/status")

    assert response.status_code == 200
    metrics = response.json()["metrics"]
    assert metrics["events"] == 2
    assert metrics["jobs"]["done"] == 1
    assert metrics["jobs"]["queued"] == 1
    assert metrics["audit_by_outcome"]["accepted"] == 2
    assert metrics["oldest_queued_seconds"] is not None


def test_admin_lists_events_jobs_and_audit(github_auth_settings: Settings) -> None:
    with TestClient(create_app(github_auth_settings), client=LOCAL) as client:
        records = seed(client.app.state.database, github_auth_settings)

        events = client.get(
            "/github/admin/events",
            params={"event": "issues", "limit": 1},
        )
        assert events.status_code == 200
        body = events.json()
        assert body["total"] == 1
        assert len(body["items"]) == 1
        assert body["items"][0]["delivery_id"] == records[0].delivery_id
        assert "payload" not in body["items"][0]

        jobs = client.get(
            "/github/admin/jobs",
            params={"status": "done", "limit": 1},
        )
        assert jobs.status_code == 200
        body = jobs.json()
        assert body["total"] == 1
        assert len(body["items"]) == 1
        assert body["items"][0]["status"] == "done"

        audit = client.get(
            "/github/admin/audit",
            params={"event": "issues", "outcome": "accepted"},
        )
        assert audit.status_code == 200
        body = audit.json()
        assert body["total"] == 1
        assert len(body["items"]) == 1
        assert body["items"][0]["outcome"] == "accepted"


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/github/admin/events", {"limit": 0}),
        ("/github/admin/events", {"limit": 101}),
        ("/github/admin/events", {"offset": -1}),
        ("/github/admin/events", {"event": "bad event"}),
        ("/github/admin/events", {"repository": "owner"}),
        ("/github/admin/jobs", {"status": "unknown"}),
        ("/github/admin/jobs", {"delivery_id": "not-a-uuid"}),
        ("/github/admin/audit", {"outcome": "bad outcome"}),
    ],
)
def test_admin_query_parameters_are_validated(
    settings: Settings, path: str, params: dict[str, Any]
) -> None:
    with TestClient(create_app(settings), client=LOCAL) as client:
        response = client.get(path, params=params)
    assert response.status_code == 422


def test_admin_status_without_worker_reports_api_configuration(
    github_auth_settings: Settings,
) -> None:
    with TestClient(create_app(github_auth_settings), client=LOCAL) as client:
        response = client.get("/github/admin/status")
    assert response.status_code == 200
    body = response.json()
    assert body["worker_running"] is False
    assert body["api_configured"] is True
    assert body["api_available"] is False


def test_admin_degrades_without_phase_two_schema(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_module, "github_schema_ready", lambda database: False)
    with TestClient(create_app(settings), client=LOCAL) as client:
        status = client.get("/github/admin/status")
        events = client.get("/github/admin/events")
    assert status.status_code == 503
    assert status.json()["detail"]["schema_ready"] is False
    assert events.status_code == 503


def test_admin_redacts_secrets_in_job_and_audit_details(
    github_auth_settings: Settings,
) -> None:
    token = "ghs_abcdefghijklmnopqrstuvwxyz"
    with TestClient(create_app(github_auth_settings), client=LOCAL) as client:
        config = queue_config_from_settings(github_auth_settings)
        record = delivery()
        assert record_delivery(client.app.state.database, record, 3)
        claimed = claim_job(client.app.state.database, config=config, worker_id="redact")
        assert claimed is not None
        fail_job(client.app.state.database, config=config, job=claimed, error=token)

        jobs = client.get("/github/admin/jobs")
        audit = client.get("/github/admin/audit")

    assert jobs.status_code == 200
    assert audit.status_code == 200
    for body in (jobs.json(), audit.json()):
        rendered = json.dumps(body)
        assert token not in rendered
        assert "[redacted]" in rendered


def test_admin_database_failures_are_safe(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("secret database path in exception")

    monkeypatch.setattr(admin_module, "list_events", fail)
    with TestClient(create_app(settings), client=LOCAL) as client:
        response = client.get("/github/admin/events")

    assert response.status_code == 503
    assert response.json() == {"detail": "github database unavailable"}
    assert "secret database path" not in response.text
