from __future__ import annotations

from dataclasses import replace

from jarvis.database.database import Database
from jarvis.notifications.repository import list_due_deliveries
from jarvis.notifications.service import NotificationEngine, OutboxOnlyAdapter
from jarvis.web_monitoring import pipeline
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.fetcher import FetchResult
from jarvis.web_monitoring.models import WebMonitor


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
        next_run_at="2026-12-08T00:00:00+00:00",
        last_status="unknown",
        created_at="2026-12-08T00:00:00+00:00",
        updated_at="2026-12-08T00:00:00+00:00",
    )
    return replace(base, **overrides)


def _setup(settings, monkeypatch, *, body: bytes = b"<p>hello</p>", status: int = 200):
    db = Database(settings.db_path)
    db.initialize()
    monitor = repo.create_monitor(db, _monitor())
    claimed = repo.claim_due_monitor(
        db,
        now="2026-12-08T00:00:00+00:00",
        worker_id="w1",
        lease_seconds=3600,
    )
    assert claimed is not None

    def fake_fetch(url, **kwargs):
        return FetchResult(
            url,
            url,
            status,
            {"content-type": "text/html"},
            body,
            12,
            len(body),
            False,
        )

    monkeypatch.setattr(pipeline, "fetch_url", fake_fetch)
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )
    notifier = NotificationEngine(db, adapters=[OutboxOnlyAdapter("discord")])
    times = iter(
        [
            "2026-12-08T00:00:01+00:00",
            "2026-12-08T00:00:02+00:00",
            "2026-12-08T00:10:01+00:00",
            "2026-12-08T00:10:02+00:00",
            "2026-12-08T00:20:01+00:00",
            "2026-12-08T00:20:02+00:00",
        ]
    )
    monkeypatch.setattr(pipeline, "_now", lambda: next(times))
    monkeypatch.setattr(pipeline, "_backoff_seconds", lambda failures, interval: 60.0)
    return db, monitor, notifier


def test_pipeline_new_page_persists_check_state_and_no_finding(settings, monkeypatch) -> None:
    db, monitor, notifier = _setup(settings, monkeypatch, body=b"<p>hello</p>")
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=notifier)

    checks, total = repo.list_checks(db, monitor_id=monitor.id)
    assert total == 1
    assert checks[0].result == "ok"
    findings, ftotal = repo.list_findings(db, monitor_id=monitor.id)
    assert ftotal == 0
    state = repo.load_monitor_state(db, monitor.id)
    assert state is not None
    assert state.consecutive_successes == 1
    updated = repo.load_monitor(db, monitor.id)
    assert updated.lease_owner is None
    assert updated.next_run_at > "2026-12-08T00:00:02+00:00"


def test_pipeline_unchanged_page_no_finding(settings, monkeypatch) -> None:
    db, monitor, notifier = _setup(settings, monkeypatch, body=b"<p>same</p>")
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=notifier)
    monitor2 = repo.load_monitor(db, monitor.id)
    claimed = repo.claim_due_monitor(
        db, now=monitor2.next_run_at, worker_id="w1", lease_seconds=3600
    )
    assert claimed is not None
    pipeline.process_monitor(db, monitor2, worker_id="w1", notifier=notifier)
    findings, ftotal = repo.list_findings(db, monitor_id=monitor.id)
    assert ftotal == 0
    checks, ctotal = repo.list_checks(db, monitor_id=monitor.id)
    assert ctotal == 2


def test_pipeline_changed_page_creates_finding_and_outbox(settings, monkeypatch) -> None:
    db, monitor, notifier = _setup(settings, monkeypatch, body=b"<p>one</p>")
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=notifier)

    monitor2 = repo.load_monitor(db, monitor.id)
    repo.claim_due_monitor(db, now=monitor2.next_run_at, worker_id="w1", lease_seconds=3600)

    def changed(url, **kwargs):
        body = b"<p>two</p>"
        return FetchResult(url, url, 200, {"content-type": "text/html"}, body, 12, len(body), False)

    monkeypatch.setattr(pipeline, "fetch_url", changed)
    pipeline.process_monitor(db, monitor2, worker_id="w1", notifier=notifier)

    findings, ftotal = repo.list_findings(db, monitor_id=monitor.id)
    assert ftotal == 1
    assert findings[0].kind == "content_changed"
    due = list_due_deliveries(db, now="2099-01-01T00:00:00+00:00")
    assert len(due) == 1


def test_pipeline_unavailable_page_records_failure_and_backoff(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    db.initialize()
    monitor = repo.create_monitor(db, _monitor())
    repo.claim_due_monitor(db, now="2026-12-08T00:00:00+00:00", worker_id="w1", lease_seconds=120)
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )

    def fail(url, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(pipeline, "fetch_url", fail)
    monkeypatch.setattr(pipeline, "_now", lambda: "2026-12-08T00:00:01+00:00")
    monkeypatch.setattr(pipeline, "_backoff_seconds", lambda failures, interval: 120.0)
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=None)

    checks, total = repo.list_checks(db, monitor_id=monitor.id)
    assert total == 1
    assert checks[0].result == "failed"
    assert checks[0].error_kind == "timeout"
    state = repo.load_monitor_state(db, monitor.id)
    assert state.consecutive_failures == 1
    updated = repo.load_monitor(db, monitor.id)
    assert updated.next_run_at == "2026-12-08T00:02:01.000+00:00"


def test_pipeline_robots_deny_blocks(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    db.initialize()
    monitor = repo.create_monitor(db, _monitor())
    repo.claim_due_monitor(db, now="2026-12-08T00:00:00+00:00", worker_id="w1", lease_seconds=120)
    monkeypatch.setattr(
        pipeline.RobotsPolicy,
        "is_allowed",
        lambda self, url, **kw: (False, "disallow"),
    )
    monkeypatch.setattr(pipeline, "_now", lambda: "2026-12-08T00:00:01+00:00")
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=None)
    checks, _ = repo.list_checks(db, monitor_id=monitor.id)
    assert checks[0].result == "blocked"
    assert checks[0].error_kind == "robots_disallowed"


def test_pipeline_idempotent_no_duplicate_finding_on_repeated_processing(
    settings, monkeypatch
) -> None:
    db, monitor, notifier = _setup(settings, monkeypatch, body=b"<p>one</p>")
    pipeline.process_monitor(db, monitor, worker_id="w1", notifier=notifier)
    # simulate same changed result processed again (e.g. retry path) by forcing same state/check context  # noqa: E501
    monitor2 = repo.load_monitor(db, monitor.id)
    # set due again for test
    repo.release_monitor_claim(
        db,
        monitor_id=monitor.id,
        next_run_at="2026-12-08T00:10:00+00:00",
        now="2026-12-08T00:10:00+00:00",
        last_status="up",
        worker_id="w1",
    )
    repo.claim_due_monitor(db, now="2026-12-08T00:10:00+00:00", worker_id="w1", lease_seconds=3600)

    def changed(url, **kwargs):
        body = b"<p>two</p>"
        return FetchResult(url, url, 200, {"content-type": "text/html"}, body, 12, len(body), False)

    monkeypatch.setattr(pipeline, "fetch_url", changed)
    pipeline.process_monitor(db, monitor2, worker_id="w1", notifier=notifier)
    # process again with same changed content/state should not duplicate finding/notification
    monitor3 = repo.load_monitor(db, monitor.id)
    repo.release_monitor_claim(
        db,
        monitor_id=monitor.id,
        next_run_at="2026-12-08T00:20:00+00:00",
        now="2026-12-08T00:20:00+00:00",
        last_status=monitor3.last_status,
        worker_id="w1",
    )
    repo.claim_due_monitor(db, now="2026-12-08T00:20:00+00:00", worker_id="w1", lease_seconds=3600)
    pipeline.process_monitor(db, monitor3, worker_id="w1", notifier=notifier)

    findings, ftotal = repo.list_findings(db, monitor_id=monitor.id)
    assert ftotal == 1
    due = list_due_deliveries(db, now="2099-01-01T00:00:00+00:00")
    assert len(due) == 1
