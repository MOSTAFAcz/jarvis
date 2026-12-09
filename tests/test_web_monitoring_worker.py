from __future__ import annotations

import asyncio
from dataclasses import replace

from fastapi.testclient import TestClient

from jarvis.database.database import Database
from jarvis.main import create_app
from jarvis.web_monitoring import pipeline
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.fetcher import FetchResult
from jarvis.web_monitoring.models import WebMonitor
from jarvis.web_monitoring.worker import WebMonitorWorker, WebMonitorWorkerConfig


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


def _seed(db: Database, n: int = 1) -> list[WebMonitor]:
    db.initialize()
    return [
        repo.create_monitor(db, _monitor(name=f"m{i}", url=f"https://example.com/{i}"))
        for i in range(n)
    ]


def test_worker_disabled_by_default(settings) -> None:
    with TestClient(create_app(settings)) as client:
        assert client.app.state.web_monitor_worker is None


def test_worker_starts_and_stops_when_enabled(settings) -> None:
    settings = replace(settings, web_monitoring_enabled=True, web_monitoring_worker_enabled=True)
    with TestClient(create_app(settings)) as client:
        worker = client.app.state.web_monitor_worker
        assert isinstance(worker, WebMonitorWorker)
        assert worker.running is True
    assert worker.running is False


def test_worker_processes_due_monitor(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    monitors = _seed(db)
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )
    monkeypatch.setattr(
        pipeline,
        "fetch_url",
        lambda url, **kw: FetchResult(
            url, url, 200, {"content-type": "text/html"}, b"<p>ok</p>", 1, 7, False
        ),
    )

    async def scenario() -> None:
        worker = WebMonitorWorker(
            db,
            config=WebMonitorWorkerConfig(poll_seconds=0.01, lease_seconds=30, max_concurrency=1),
        )
        await worker.start()
        for _ in range(100):
            checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
            if total >= 1:
                break
            await asyncio.sleep(0.02)
        await worker.stop()

    asyncio.run(scenario())
    checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
    assert total == 1
    assert checks[0].result == "ok"


def test_worker_reschedules_after_error(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    monitors = _seed(db)
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )

    def boom(url, **kw):
        raise TimeoutError("timed out")

    monkeypatch.setattr(pipeline, "fetch_url", boom)

    async def scenario() -> None:
        worker = WebMonitorWorker(
            db,
            config=WebMonitorWorkerConfig(poll_seconds=0.01, lease_seconds=30, max_concurrency=1),
        )
        await worker.start()
        for _ in range(100):
            checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
            if total >= 1:
                break
            await asyncio.sleep(0.02)
        await worker.stop()

    asyncio.run(scenario())
    checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
    assert total == 1
    assert checks[0].result == "failed"
    monitor = repo.load_monitor(db, monitors[0].id)
    assert monitor.lease_owner is None
    assert monitor.next_run_at > "2026-12-08T00:00:00+00:00"


def test_worker_concurrent_claims_no_double_processing(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    _seed(db, n=1)
    calls = {"n": 0}
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )

    def slow_fetch(url, **kw):
        calls["n"] += 1
        return FetchResult(url, url, 200, {"content-type": "text/html"}, b"<p>ok</p>", 1, 7, False)

    monkeypatch.setattr(pipeline, "fetch_url", slow_fetch)

    async def scenario() -> None:
        w1 = WebMonitorWorker(
            db,
            config=WebMonitorWorkerConfig(poll_seconds=0.01, lease_seconds=30, max_concurrency=1),
            worker_id="w1",
        )
        w2 = WebMonitorWorker(
            db,
            config=WebMonitorWorkerConfig(poll_seconds=0.01, lease_seconds=30, max_concurrency=1),
            worker_id="w2",
        )
        await w1.start()
        await w2.start()
        await asyncio.sleep(0.2)
        await w1.stop()
        await w2.stop()

    asyncio.run(scenario())
    checks, total = repo.list_checks(db, monitor_id=1)
    assert total == 1
    assert calls["n"] == 1


def test_worker_recovers_expired_lease(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    monitors = _seed(db)
    # simulate crashed worker lease
    repo.claim_due_monitor(
        db, now="2026-12-08T00:00:00+00:00", worker_id="crashed", lease_seconds=1
    )
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )
    monkeypatch.setattr(
        pipeline,
        "fetch_url",
        lambda url, **kw: FetchResult(
            url, url, 200, {"content-type": "text/html"}, b"<p>ok</p>", 1, 7, False
        ),
    )

    async def scenario() -> None:
        worker = WebMonitorWorker(
            db,
            config=WebMonitorWorkerConfig(poll_seconds=0.01, lease_seconds=30, max_concurrency=1),
            worker_id="new",
        )
        # force recovery by making lease look expired
        with db.connection() as conn:
            conn.execute(
                "UPDATE web_monitors SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?",
                (monitors[0].id,),
            )
            conn.commit()
        await worker.start()
        for _ in range(100):
            checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
            if total >= 1:
                break
            await asyncio.sleep(0.02)
        await worker.stop()

    asyncio.run(scenario())
    checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
    assert total == 1


def test_pipeline_discards_results_when_lease_lost(settings, monkeypatch) -> None:
    db = Database(settings.db_path)
    monitors = _seed(db)
    claimed = repo.claim_due_monitor(
        db, now="2026-12-08T00:00:00+00:00", worker_id="w1", lease_seconds=120
    )
    assert claimed is not None
    monkeypatch.setattr(
        pipeline.RobotsPolicy, "is_allowed", lambda self, url, **kw: (True, "allow")
    )

    def fetch_and_steal(url, **kw):
        # simulate another worker taking over after expiry/recovery
        with db.connection() as conn:
            conn.execute(
                "UPDATE web_monitors "
                "SET lease_owner='other', lease_until='2099-01-01T00:00:00+00:00' "
                "WHERE id=?",
                (monitors[0].id,),
            )
            conn.commit()
        return FetchResult(url, url, 200, {"content-type": "text/html"}, b"<p>ok</p>", 1, 7, False)

    monkeypatch.setattr(pipeline, "fetch_url", fetch_and_steal)
    pipeline.process_monitor(db, monitors[0], worker_id="w1", notifier=None, max_attempts=1)
    checks, total = repo.list_checks(db, monitor_id=monitors[0].id)
    assert total == 0
    monitor = repo.load_monitor(db, monitors[0].id)
    assert monitor.lease_owner == "other"
