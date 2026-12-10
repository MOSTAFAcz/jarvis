from __future__ import annotations

from dataclasses import replace

from fastapi.testclient import TestClient

from jarvis.database.database import Database
from jarvis.main import create_app
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.models import WebCheck, WebFinding, WebMonitor


def _monitor(**overrides: object) -> WebMonitor:
    base = WebMonitor(
        id=None,
        name="Example",
        url="https://example.com/",
        enabled=True,
        mode="content",
        selector=None,
        interval_seconds=60,
        timeout_seconds=10.0,
        expected_status_min=200,
        expected_status_max=299,
        max_bytes=262144,
        max_redirects=3,
        headers_json="{}",
        content_hash_algo="sha256",
        next_run_at="2099-01-01T00:00:00+00:00",
        last_status="unknown",
        created_at="2026-12-08T00:00:00+00:00",
        updated_at="2026-12-08T00:00:00+00:00",
    )
    return replace(base, **overrides)


def _seed(settings) -> Database:
    db = Database(settings.db_path)
    db.initialize()
    m = repo.create_monitor(db, _monitor(headers_json='{"Authorization":"Bearer secret"}'))
    check = repo.save_check(
        db,
        WebCheck(
            id=None,
            monitor_id=m.id,
            started_at="2026-12-08T00:00:00+00:00",
            finished_at="2026-12-08T00:00:01+00:00",
            result="ok",
            http_status=200,
            latency_ms=10,
            final_url="https://example.com/",
            content_hash="abc",
            content_length=10,
            error_kind=None,
            error_detail=None,
            response_fingerprint="fp",
            worker_id="w1",
            attempt=1,
        ),
    )
    repo.save_finding(
        db,
        WebFinding(
            id=None,
            monitor_id=m.id,
            check_id=check.id,
            kind="content_changed",
            severity_hint="P2",
            summary="changed",
            details_json='{"secret":"x"}',
            dedupe_key="d1",
            created_at="2026-12-08T00:00:01+00:00",
            notified_at=None,
        ),
    )
    return db


LOCAL = ("127.0.0.1", 50000)
REMOTE = ("203.0.113.10", 50000)


def test_web_admin_local_only(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=REMOTE) as client:
        resp = client.get("/web/admin/status")
    assert resp.status_code == 403


def test_web_admin_status_monitors_checks_findings(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=LOCAL) as client:
        status = client.get("/web/admin/status")
        assert status.status_code == 200
        body = status.json()
        assert body["web_monitoring_enabled"] is False
        assert body["schema_ready"] is True

        monitors = client.get("/web/admin/monitors")
        assert monitors.status_code == 200
        item = monitors.json()["items"][0]
        assert item["headers_configured"] is True
        assert "headers_json" not in item
        assert "Authorization" not in str(item)

        checks = client.get("/web/admin/checks", params={"monitor_id": 1, "result": "ok"})
        assert checks.status_code == 200
        c = checks.json()["items"][0]
        assert "response_fingerprint" not in c

        findings = client.get("/web/admin/findings", params={"kind": "content_changed"})
        assert findings.status_code == 200
        f = findings.json()["items"][0]
        assert "details_json" not in f


def test_web_admin_pagination_bounds(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=LOCAL) as client:
        resp = client.get("/web/admin/monitors", params={"limit": 101})
    assert resp.status_code == 422
