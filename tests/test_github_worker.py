"""Tests for the GitHub background worker lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.queue import (
    QueueConfig,
    claim_job,
    release_worker_jobs,
    timestamp,
)
from jarvis.github.worker import GitHubWorker, WorkerDisabledError
from jarvis.main import create_app

NOW = "2026-11-18T00:00:00.000+00:00"


def insert_job(database: Database, *, delivery_id: str = "delivery-1") -> int:
    database.initialize()
    stamp = "2026-11-17T23:59:00.000+00:00"
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (delivery_id, "push", None, "owner/repo", None, "{}", stamp),
        )
        cursor = connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, locked_at, attempts, "
            "max_attempts, created_at, updated_at) "
            "VALUES (?, ?, 'queued', ?, NULL, 0, 3, ?, ?)",
            (delivery_id, "github.event", stamp, stamp, stamp),
        )
        connection.commit()
        return int(cursor.lastrowid)


def job_status(database: Database, job_id: int) -> str:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT status FROM github_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    assert row is not None
    return str(row["status"])


def job_attempts(database: Database, job_id: int) -> int:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT attempts FROM github_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    assert row is not None
    return int(row["attempts"])


async def wait_for_status(
    database: Database,
    job_id: int,
    status: str,
    *,
    timeout: float = 1.0,
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        if job_status(database, job_id) == status:
            return
        if loop.time() >= deadline:
            raise AssertionError(f"job {job_id} never reached {status}")
        await asyncio.sleep(0.01)


def test_worker_does_not_start_when_disabled(settings: Settings, tmp_path: Path) -> None:
    database = Database(settings.db_path)

    async def scenario() -> None:
        worker = GitHubWorker(database, settings)
        try:
            await worker.start()
        except WorkerDisabledError:
            pass
        else:
            raise AssertionError("disabled worker started")
        assert worker.task is None
        assert worker.running is False

    asyncio.run(scenario())
    assert settings.db_path == tmp_path / "jarvis.db"


def test_enabled_worker_processes_job_with_noop_handler(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    processed: list[int] = []

    def handler(job) -> None:
        processed.append(job.id)

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            handler=handler,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        await worker.start()
        assert worker.running is True
        await wait_for_status(database, job_id, "done")
        await worker.stop()

    asyncio.run(scenario())
    assert processed == [job_id]
    assert job_status(database, job_id) == "done"
    assert job_attempts(database, job_id) == 1


def test_handler_failure_retries_then_dead_letters(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    calls: list[int] = []

    def handler(job) -> None:
        calls.append(job.attempts)
        raise RuntimeError("no-op failure")

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            handler=handler,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        await worker.start()
        await wait_for_status(database, job_id, "dead")
        await worker.stop()

    asyncio.run(scenario())
    assert calls == [1, 2, 3]
    assert job_attempts(database, job_id) == 3
    with database.connection() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM github_audit WHERE outcome = 'dead_letter'"
            ).fetchone()[0]
            == 1
        )


def test_permanent_handler_failure_dead_letters_without_retry(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    calls: list[int] = []

    class PermanentError(RuntimeError):
        retryable = False

    def handler(job) -> None:
        calls.append(job.attempts)
        raise PermanentError("invalid context")

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            handler=handler,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        await worker.start()
        await wait_for_status(database, job_id, "dead")
        await worker.stop()

    asyncio.run(scenario())
    assert calls == [1]
    assert job_attempts(database, job_id) == 1
    with database.connection() as connection:
        outcomes = [
            row[0]
            for row in connection.execute(
                "SELECT outcome FROM github_audit WHERE outcome IN "
                "('retry_scheduled', 'dead_letter') ORDER BY id"
            ).fetchall()
        ]
    assert outcomes == ["dead_letter"]


def test_heartbeat_renews_lease_during_long_running_job(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    insert_job(database)
    config = replace(queue_config, lease_seconds=3)
    claimed = claim_job(database, config=config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=config,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        heartbeat = asyncio.create_task(worker._heartbeat(claimed, asyncio.Event()))
        await asyncio.sleep(1.1)
        assert not heartbeat.done()
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat

    asyncio.run(scenario())
    with database.connection() as connection:
        row = connection.execute(
            "SELECT lease_expires_at FROM github_jobs WHERE id = ?", (claimed.id,)
        ).fetchone()
    assert row is not None
    assert row["lease_expires_at"] > claimed.lease_expires_at


def test_heartbeat_ignores_worker_stop_event_until_job_finishes(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    insert_job(database)
    config = replace(queue_config, lease_seconds=1)
    claimed = claim_job(database, config=config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=config,
            worker_id="worker-a",
        )
        worker._stop_event.set()
        heartbeat_stop = asyncio.Event()
        heartbeat = asyncio.create_task(worker._heartbeat(claimed, heartbeat_stop))
        await asyncio.sleep(0.4)
        heartbeat_stop.set()
        await heartbeat

    asyncio.run(scenario())
    with database.connection() as connection:
        row = connection.execute(
            "SELECT lease_expires_at FROM github_jobs WHERE id = ?", (claimed.id,)
        ).fetchone()
    assert row is not None
    assert row["lease_expires_at"] > claimed.lease_expires_at


def test_heartbeat_failure_does_not_prevent_completion(
    settings: Settings,
    worker_settings: Settings,
    queue_config: QueueConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    config = replace(queue_config, lease_seconds=1)
    claimed = claim_job(database, config=config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    def failing_renew(*args, **kwargs) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("jarvis.github.worker.renew_lease", failing_renew)

    async def handler(job) -> None:
        await asyncio.sleep(0.7)

    worker = GitHubWorker(
        database,
        worker_settings,
        config=config,
        handler=handler,
        worker_id="worker-a",
    )
    asyncio.run(worker._process(claimed))
    assert job_status(database, job_id) == "done"


def test_shutdown_waits_for_in_flight_claim(
    settings: Settings,
    worker_settings: Settings,
    queue_config: QueueConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = Database(settings.db_path)
    insert_job(database)
    claim_started = threading.Event()
    claim_released = threading.Event()
    release_called: list[bool] = []

    def blocking_claim(*args, **kwargs) -> None:
        claim_started.set()
        assert claim_released.wait(2.0)
        return None

    def recording_release(*args, **kwargs) -> list[int]:
        release_called.append(claim_released.is_set())
        return []

    monkeypatch.setattr("jarvis.github.worker.claim_job", blocking_claim)
    monkeypatch.setattr("jarvis.github.worker.release_worker_jobs", recording_release)

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        await worker.start()
        assert await asyncio.to_thread(claim_started.wait, 1.0)
        task = worker.task
        assert task is not None
        task.cancel()
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.05)
        claim_released.set()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert release_called == [True]


def test_concurrent_workers_do_not_process_the_same_job_twice(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    first_job = insert_job(database, delivery_id="delivery-1")
    second_job = insert_job(database, delivery_id="delivery-2")
    processed: list[int] = []
    lock = asyncio.Lock()

    async def handler(job) -> None:
        await asyncio.sleep(0.02)
        async with lock:
            processed.append(job.id)

    async def scenario() -> None:
        workers = [
            GitHubWorker(
                database,
                worker_settings,
                config=queue_config,
                handler=handler,
                worker_id=f"worker-{index}",
                shutdown_timeout=0.1,
            )
            for index in range(2)
        ]
        for worker in workers:
            await worker.start()
        await wait_for_status(database, first_job, "done", timeout=2.0)
        await wait_for_status(database, second_job, "done", timeout=2.0)
        for worker in workers:
            await worker.stop()

    asyncio.run(scenario())
    assert sorted(processed) == [first_job, second_job]


def test_graceful_shutdown_releases_running_job(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    processing = asyncio.Event()

    async def handler(job) -> None:
        processing.set()
        await asyncio.Event().wait()

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            handler=handler,
            worker_id="worker-a",
            shutdown_timeout=0.05,
        )
        await worker.start()
        await asyncio.wait_for(processing.wait(), timeout=1.0)
        assert job_status(database, job_id) == "running"
        await worker.stop()
        await worker.stop()
        assert worker.running is False

    asyncio.run(scenario())
    assert job_status(database, job_id) == "queued"
    assert job_attempts(database, job_id) == 0
    with database.connection() as connection:
        row = connection.execute(
            "SELECT worker_id, locked_at, lease_expires_at FROM github_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        assert row["worker_id"] is None
        assert row["locked_at"] is None
        assert row["lease_expires_at"] is None
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM github_audit WHERE outcome = 'job_released'"
            ).fetchone()[0]
            == 1
        )


def test_worker_cancellation_releases_running_job(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    processing = asyncio.Event()

    async def handler(job) -> None:
        processing.set()
        await asyncio.Event().wait()

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            handler=handler,
            worker_id="worker-a",
            shutdown_timeout=0.1,
        )
        await worker.start()
        await asyncio.wait_for(processing.wait(), timeout=1.0)
        task = worker.task
        assert task is not None
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert job_status(database, job_id) == "queued"
    assert job_attempts(database, job_id) == 0


def test_crashed_worker_job_is_recovered_by_next_worker(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="crashed", now=NOW)
    assert claimed is not None
    expired = timestamp("2026-11-18T00:02:00.000+00:00")
    with database.connection() as connection:
        connection.execute(
            "UPDATE github_jobs SET lease_expires_at = ? WHERE id = ?",
            (expired, job_id),
        )
        connection.commit()

    async def scenario() -> None:
        worker = GitHubWorker(
            database,
            worker_settings,
            config=queue_config,
            worker_id="replacement",
            shutdown_timeout=0.1,
        )
        await worker.start()
        await wait_for_status(database, job_id, "done")
        await worker.stop()

    asyncio.run(scenario())
    assert job_status(database, job_id) == "done"
    with database.connection() as connection:
        outcomes = [
            row[0]
            for row in connection.execute(
                "SELECT outcome FROM github_audit "
                "WHERE detail LIKE ? ORDER BY id",
                ("%job_id=%",),
            ).fetchall()
        ]
    assert outcomes.count("job_completed") == 1
    assert "retry_scheduled" in outcomes


def test_app_lifecycle_starts_worker_only_when_enabled(
    settings: Settings, worker_settings: Settings
) -> None:
    with TestClient(create_app(settings)) as disabled_client:
        assert disabled_client.app.state.worker is None

    database = Database(worker_settings.db_path)
    job_id = insert_job(database)
    with TestClient(create_app(worker_settings)) as enabled_client:
        worker = enabled_client.app.state.worker
        assert isinstance(worker, GitHubWorker)
        assert worker.running is True

    assert worker.running is False
    assert job_attempts(database, job_id) >= 1
    assert job_status(database, job_id) in {"queued", "dead"}


def test_worker_release_uses_transaction_rollback_on_failure(
    settings: Settings, worker_settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    with database.connection() as connection:
        connection.execute("DROP TABLE github_audit")

    try:
        release_worker_jobs(
            database,
            config=queue_config,
            worker_id="worker-a",
            reason="worker_shutdown",
            now=NOW,
        )
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError("release should fail when audit table is missing")

    assert job_status(database, job_id) == "running"
    with database.connection() as connection:
        row = connection.execute(
            "SELECT worker_id, lease_expires_at FROM github_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        assert row["worker_id"] == "worker-a"
        assert row["lease_expires_at"] is not None
