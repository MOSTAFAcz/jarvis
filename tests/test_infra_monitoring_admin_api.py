from __future__ import annotations

from dataclasses import replace

from fastapi.testclient import TestClient

from jarvis.database.database import Database
from jarvis.infra_monitoring import repository as repo
from jarvis.infra_monitoring.models import InfraCheck, InfraFinding, InfraTarget
from jarvis.main import create_app

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("203.0.113.10", 50000)
NOW = "2026-12-08T00:00:00.000+00:00"


def _target(**overrides: object) -> InfraTarget:
    base = InfraTarget(
        id=None,
        name="gateway",
        kind="tcp",
        address="192.168.1.1",
        port=443,
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5.0,
        failure_threshold=2,
        thresholds_json="{}",
        next_run_at=NOW,
        last_status="unknown",
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(base, **overrides)


def _seed(settings) -> Database:
    db = Database(settings.db_path)
    db.initialize()
    t = repo.create_target(db, _target())
    assert t.id is not None
    check = repo.save_check(
        db,
        InfraCheck(
            id=None,
            target_id=t.id,
            started_at=NOW,
            finished_at=NOW,
            result="failed",
            latency_ms=12,
            error_kind="network_error",
            error_detail="token=secret refused",
            metrics_json='{"cpu_percent": 99.0}',
            worker_id="w1",
            attempt=1,
        ),
    )
    repo.save_finding(
        db,
        InfraFinding(
            id=None,
            target_id=t.id,
            check_id=check.id,
            kind="outage",
            severity_hint="P1",
            summary="gateway down",
            details_json='{"secret":"x"}',
            dedupe_key="infra:1:outage:2026-12-08T00:00:00.000+00:00",
            created_at=NOW,
            notified_at=None,
        ),
    )
    return db


def test_infra_admin_local_only(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=REMOTE) as client:
        assert client.get("/infra/admin/status").status_code == 403
        assert client.get("/infra/admin/targets").status_code == 403


def test_infra_admin_status_targets_checks_findings(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=LOCAL) as client:
        status = client.get("/infra/admin/status")
        assert status.status_code == 200
        body = status.json()
        assert body["infra_monitoring_enabled"] is False
        assert body["schema_ready"] is True
        assert body["metrics"]["targets"] == 1

        targets = client.get("/infra/admin/targets")
        assert targets.status_code == 200
        item = targets.json()["items"][0]
        assert item["name"] == "gateway"
        assert item["kind"] == "tcp"
        assert "thresholds_json" not in item

        checks = client.get("/infra/admin/checks", params={"target_id": 1, "result": "failed"})
        assert checks.status_code == 200
        check = checks.json()["items"][0]
        assert check["error_kind"] == "network_error"
        assert "metrics_json" not in check

        findings = client.get("/infra/admin/findings", params={"kind": "outage"})
        assert findings.status_code == 200
        finding = findings.json()["items"][0]
        assert "details_json" not in finding
        assert finding["kind"] == "outage"


def test_infra_admin_pagination_bounds_and_invalid_filter(settings) -> None:
    _seed(settings)
    with TestClient(create_app(settings), client=LOCAL) as client:
        assert client.get("/infra/admin/targets", params={"limit": 101}).status_code == 422
        assert client.get("/infra/admin/checks", params={"result": "nope"}).status_code == 422
        assert client.get("/infra/admin/findings", params={"kind": "nope"}).status_code == 422
