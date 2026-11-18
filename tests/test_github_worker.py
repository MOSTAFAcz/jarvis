"""Tests for the GitHub background worker lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from pathlib import Path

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
        assert worker.running is False

    asyncio.run(scenario())
    assert job_status(database, job_id) == "queued"
    assert job_attempts(database, job_id) == 1
    with database.connection() as connection:
        row = connection.execute(
            "SELECT worker_id, locked_at, lease_expires_at FROM github_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        assert row["worker_id"] is None
        assert row["locked_at"] is None
        assert row["lease_expires_at"] is None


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
    assert job_attempts(database, job_id) == 1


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
