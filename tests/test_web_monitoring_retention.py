from __future__ import annotations

from jarvis.database.database import Database
from jarvis.maintenance.retention import run_retention
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.models import WebCheck, WebFinding, WebMonitor


def _monitor() -> WebMonitor:
    return WebMonitor(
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
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def test_web_retention_disabled_noop(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    m = repo.create_monitor(db, _monitor())
    repo.save_check(
        db,
        WebCheck(
            id=None,
            monitor_id=m.id,
            started_at="2025-01-01T00:00:00+00:00",
            finished_at="2025-01-01T00:00:01+00:00",
            result="ok",
            http_status=200,
            latency_ms=1,
            final_url="https://example.com/",
            content_hash="a",
            content_length=1,
            error_kind=None,
            error_detail=None,
            response_fingerprint=None,
            worker_id="w",
            attempt=1,
        ),
    )
    outcome = run_retention(db, enabled=False, now="2026-12-08T00:00:00+00:00")
    assert outcome.enabled is False
    checks, total = repo.list_checks(db, monitor_id=m.id)
    assert total == 1


def test_web_retention_cleans_old_checks_findings_keeps_audit_and_active(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    m = repo.create_monitor(db, _monitor())
    old_check = repo.save_check(
        db,
        WebCheck(
            id=None,
            monitor_id=m.id,
            started_at="2025-01-01T00:00:00+00:00",
            finished_at="2025-01-01T00:00:01+00:00",
            result="changed",
            http_status=200,
            latency_ms=1,
            final_url="https://example.com/",
            content_hash="a",
            content_length=1,
            error_kind=None,
            error_detail=None,
            response_fingerprint=None,
            worker_id="w",
            attempt=1,
        ),
    )
    new_check = repo.save_check(
        db,
        WebCheck(
            id=None,
            monitor_id=m.id,
            started_at="2026-12-01T00:00:00+00:00",
            finished_at="2026-12-01T00:00:01+00:00",
            result="ok",
            http_status=200,
            latency_ms=1,
            final_url="https://example.com/",
            content_hash="b",
            content_length=1,
            error_kind=None,
            error_detail=None,
            response_fingerprint=None,
            worker_id="w",
            attempt=1,
        ),
    )
    repo.save_finding(
        db,
        WebFinding(
            id=None,
            monitor_id=m.id,
            check_id=old_check.id,
            kind="content_changed",
            severity_hint="P2",
            summary="old",
            details_json="{}",
            dedupe_key="old",
            created_at="2025-01-01T00:00:01+00:00",
            notified_at="2025-01-01T00:00:02+00:00",
        ),
    )
    repo.save_finding(
        db,
        WebFinding(
            id=None,
            monitor_id=m.id,
            check_id=new_check.id,
            kind="content_changed",
            severity_hint="P2",
            summary="new",
            details_json="{}",
            dedupe_key="new",
            created_at="2026-12-01T00:00:01+00:00",
            notified_at="2026-12-01T00:00:02+00:00",
        ),
    )
    repo.insert_audit(
        db,
        monitor_id=m.id,
        check_id=old_check.id,
        outcome="check_completed",
        detail="old",
        now="2025-01-01T00:00:01+00:00",
    )

    outcome = run_retention(db, enabled=True, now="2026-12-08T00:00:00+00:00")
    assert outcome.web_findings_deleted == 1
    assert outcome.web_checks_deleted >= 1

    findings, ftotal = repo.list_findings(db, monitor_id=m.id)
    assert ftotal == 1
    assert findings[0].summary == "new"
    checks, ctotal = repo.list_checks(db, monitor_id=m.id)
    assert any(c.id == new_check.id for c in checks)
    with db.connection() as conn:
        audits = conn.execute("SELECT COUNT(*) FROM web_audit").fetchone()[0]
        monitors = conn.execute("SELECT COUNT(*) FROM web_monitors").fetchone()[0]
    assert audits >= 1
    assert monitors == 1
