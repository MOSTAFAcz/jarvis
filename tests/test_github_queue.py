"""Tests for the durable GitHub job queue."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.queue import (
    MAX_RETRY_AFTER_SECONDS,
    JobStateError,
    QueueConfig,
    claim_job,
    complete_job,
    fail_job,
    recover_expired_leases,
    release_worker_jobs,
    renew_lease,
    retry_delay,
    timestamp,
)
from jarvis.github.repository import retention_cleanup_github_events

NOW = "2026-11-18T00:00:00.000+00:00"


def insert_job(
    database: Database,
    *,
    delivery_id: str = "delivery-1",
    max_attempts: int = 3,
) -> int:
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
            "VALUES (?, ?, 'queued', ?, NULL, 0, ?, ?, ?)",
            (delivery_id, "github.event", stamp, max_attempts, stamp, stamp),
        )
        connection.commit()
        return int(cursor.lastrowid)


def job_row(database: Database, job_id: int) -> sqlite3.Row:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT * FROM github_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    assert row is not None
    return row


def audit_count(database: Database, outcome: str) -> int:
    with database.connection() as connection:
        return int(
            connection.execute(
                "SELECT COUNT(*) FROM github_audit WHERE outcome = ?", (outcome,)
            ).fetchone()[0]
        )


def audit_details(database: Database, outcome: str) -> list[str]:
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT detail FROM github_audit WHERE outcome = ? ORDER BY id", (outcome,)
        ).fetchall()
    return [str(row["detail"]) for row in rows]


def test_claim_job_is_atomic(settings: Settings, queue_config: QueueConfig) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)

    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)

    assert claimed is not None
    assert claimed.id == job_id
    assert claimed.delivery_id == "delivery-1"
    assert claimed.attempts == 1
    assert claimed.worker_id == "worker-a"
    row = job_row(database, job_id)
    assert row["status"] == "running"
    assert row["attempts"] == 1
    assert row["worker_id"] == "worker-a"
    assert row["locked_at"] == NOW
    assert row["lease_expires_at"] == timestamp(
        datetime.fromisoformat(NOW) + timedelta(seconds=queue_config.lease_seconds)
    )
    assert audit_count(database, "job_claimed") == 1


def test_two_workers_cannot_claim_same_job(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    barrier = threading.Barrier(2)

    def claim(worker_id: str):
        barrier.wait()
        return claim_job(database, config=queue_config, worker_id=worker_id, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(claim, "w1"), executor.submit(claim, "w2")]
        results = [future.result() for future in futures]

    claimed = [result for result in results if result is not None]
    assert len(claimed) == 1
    assert claimed[0].id == job_id
    row = job_row(database, job_id)
    assert row["status"] == "running"
    assert row["worker_id"] in {"w1", "w2"}
    assert audit_count(database, "job_claimed") == 1


def test_expired_lease_is_recovered(settings: Settings, queue_config: QueueConfig) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    expired = timestamp(
        datetime.fromisoformat(NOW)
        + timedelta(seconds=queue_config.lease_seconds + 1)
    )

    recovered = recover_expired_leases(database, config=queue_config, now=expired)

    assert recovered == [job_id]
    row = job_row(database, job_id)
    assert row["status"] == "queued"
    assert row["attempts"] == 1
    assert row["locked_at"] is None
    assert row["lease_expires_at"] is None
    assert row["worker_id"] is None
    assert row["run_after"] == timestamp(
        datetime.fromisoformat(expired) + timedelta(seconds=0.01)
    )
    details = audit_details(database, "retry_scheduled")
    assert len(details) == 1
    assert "reason=lease_expired" in details[0]


def test_retry_backoff_is_exponential(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database, max_attempts=4)
    run_after = NOW
    delays: list[float] = []

    for _ in range(3):
        claimed = claim_job(
            database, config=queue_config, worker_id="worker-a", now=run_after
        )
        assert claimed is not None
        fail_job(
            database,
            config=queue_config,
            job=claimed,
            error=RuntimeError("no-op failure"),
            now=run_after,
        )
        row = job_row(database, job_id)
        current = datetime.fromisoformat(run_after)
        delays.append(
            (datetime.fromisoformat(str(row["run_after"])) - current).total_seconds()
        )
        run_after = str(row["run_after"])

    assert delays == pytest.approx([0.01, 0.02, 0.04])
    assert job_row(database, job_id)["attempts"] == 3
    assert job_row(database, job_id)["status"] == "queued"
    assert audit_count(database, "retry_scheduled") == 3
    assert [retry_delay(n, 2.0, 60.0) for n in range(1, 6)] == [2, 4, 8, 16, 32]


def test_max_attempts_dead_letters_job(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database, max_attempts=2)
    config = replace(queue_config, max_attempts=2)
    current = NOW

    for _ in range(2):
        claimed = claim_job(database, config=config, worker_id="worker-a", now=current)
        assert claimed is not None
        fail_job(database, config=config, job=claimed, error="failed", now=current)
        current = str(job_row(database, job_id)["run_after"])

    row = job_row(database, job_id)
    assert row["status"] == "dead"
    assert row["attempts"] == 2
    assert row["locked_at"] is None
    assert row["lease_expires_at"] is None
    assert row["worker_id"] is None
    assert audit_count(database, "dead_letter") == 1
    assert "max_attempts=2" in audit_details(database, "dead_letter")[0]


def test_release_worker_jobs_requeues_without_losing_job(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    released = release_worker_jobs(
        database,
        config=queue_config,
        worker_id="worker-a",
        reason="worker_shutdown",
        now=NOW,
    )

    assert released == [job_id]
    row = job_row(database, job_id)
    assert row["status"] == "queued"
    assert row["attempts"] == 0
    assert row["run_after"] == NOW
    assert row["worker_id"] is None
    assert row["locked_at"] is None
    details = audit_details(database, "job_released")
    assert len(details) == 1
    assert "reason=worker_shutdown" in details[0]


def test_claim_transaction_rolls_back_on_audit_failure(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    with database.connection() as connection:
        connection.execute("DROP TABLE github_audit")

    with pytest.raises(sqlite3.OperationalError):
        claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)

    row = job_row(database, job_id)
    assert row["status"] == "queued"
    assert row["attempts"] == 0
    assert row["locked_at"] is None
    assert row["lease_expires_at"] is None
    assert row["worker_id"] is None


def test_recover_expired_leases_handles_missing_lease(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    with database.connection() as connection:
        connection.execute(
            "UPDATE github_jobs SET lease_expires_at = NULL WHERE id = ?", (job_id,)
        )
        connection.commit()

    recovered = recover_expired_leases(database, config=queue_config, now=NOW)

    assert recovered == [job_id]
    assert job_row(database, job_id)["status"] == "queued"


def test_renew_lease_extends_lease_for_current_owner(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    renewed_at = "2026-11-18T00:01:00.000+00:00"

    assert renew_lease(
        database,
        job=claimed,
        lease_seconds=queue_config.lease_seconds,
        now=renewed_at,
    )
    assert job_row(database, job_id)["lease_expires_at"] == timestamp(
        datetime.fromisoformat(renewed_at)
        + timedelta(seconds=queue_config.lease_seconds)
    )


def test_renew_lease_rejects_stale_owner(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    with database.connection() as connection:
        connection.execute(
            "UPDATE github_jobs SET status = 'queued', worker_id = NULL, "
            "locked_at = NULL, lease_expires_at = NULL WHERE id = ?",
            (job_id,),
        )
        connection.commit()

    assert not renew_lease(
        database,
        job=claimed,
        lease_seconds=queue_config.lease_seconds,
        now="2026-11-18T00:01:00.000+00:00",
    )
    assert job_row(database, job_id)["lease_expires_at"] is None


def test_complete_job_rejects_stale_owner(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    new_lock = "2026-11-18T00:01:00.000+00:00"
    with database.connection() as connection:
        connection.execute(
            "UPDATE github_jobs SET attempts = 2, locked_at = ?, "
            "lease_expires_at = ? WHERE id = ?",
            (new_lock, new_lock, job_id),
        )
        connection.commit()

    with pytest.raises(JobStateError):
        complete_job(database, job=claimed, now=new_lock)
    row = job_row(database, job_id)
    assert row["status"] == "running"
    assert row["attempts"] == 2
    assert row["locked_at"] == new_lock


def test_fail_job_rejects_stale_owner(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None
    new_lock = "2026-11-18T00:01:00.000+00:00"
    with database.connection() as connection:
        connection.execute(
            "UPDATE github_jobs SET attempts = 2, locked_at = ?, "
            "lease_expires_at = ? WHERE id = ?",
            (new_lock, new_lock, job_id),
        )
        connection.commit()

    with pytest.raises(JobStateError):
        fail_job(
            database,
            config=queue_config,
            job=claimed,
            error="late failure",
            now=new_lock,
        )
    assert job_row(database, job_id)["status"] == "running"


def test_fail_job_redacts_error_before_persistence(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    fail_job(
        database,
        config=queue_config,
        job=claimed,
        error="token=ghp_" + "abcdefghijklmnopqrstuvwxyz",
        now=NOW,
        permanent=True,
    )

    row = job_row(database, job_id)
    assert "ghp_" not in row["last_error"]
    assert "[redacted]" in row["last_error"]
    with database.connection() as connection:
        detail = connection.execute(
            "SELECT detail FROM github_audit ORDER BY id DESC LIMIT 1"
        ).fetchone()["detail"]
    assert "ghp_" not in detail
    assert "[redacted]" in detail


def test_fail_job_permanent_dead_letters_immediately(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database, max_attempts=10)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    outcome = fail_job(
        database,
        config=queue_config,
        job=claimed,
        error="permanent context error",
        now=NOW,
        permanent=True,
    )

    assert outcome == "dead_letter"
    assert job_row(database, job_id)["status"] == "dead"
    assert audit_count(database, "retry_scheduled") == 0


def test_queue_config_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="max_attempts must be at least 1"):
        QueueConfig(
            lease_seconds=60,
            poll_seconds=1,
            retry_base_seconds=1,
            retry_max_seconds=10,
            max_attempts=0,
        )


def test_queue_helper_uses_utc(settings: Settings, tmp_path: Path) -> None:
    assert timestamp("2026-11-18T00:00:00+00:00") == NOW
    assert settings.db_path == tmp_path / "jarvis.db"


def test_fail_job_respects_rate_limit_retry_after(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    class RateLimitedError(Exception):
        retry_after = 42.0

    outcome = fail_job(
        database,
        config=queue_config,
        job=claimed,
        error=RateLimitedError("rate_limited"),
        now=NOW,
        retry_after=42.0,
    )

    assert outcome == "retry_scheduled"
    expected = timestamp(datetime.fromisoformat(NOW) + timedelta(seconds=42))
    assert job_row(database, job_id)["run_after"] == expected
    details = audit_details(database, "retry_scheduled")
    assert any("delay_seconds=42.000" in detail for detail in details)


def test_fail_job_ignores_invalid_retry_after(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    fail_job(
        database,
        config=queue_config,
        job=claimed,
        error="invalid",
        now=NOW,
        retry_after=float("nan"),
    )

    delay = retry_delay(
        1, queue_config.retry_base_seconds, queue_config.retry_max_seconds
    )
    expected = timestamp(datetime.fromisoformat(NOW) + timedelta(seconds=delay))
    assert job_row(database, job_id)["run_after"] == expected


def test_fail_job_clamps_oversized_retry_after(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    fail_job(
        database,
        config=queue_config,
        job=claimed,
        error="invalid",
        now=NOW,
        retry_after=10**18,
    )

    expected = timestamp(
        datetime.fromisoformat(NOW) + timedelta(seconds=MAX_RETRY_AFTER_SECONDS)
    )
    assert job_row(database, job_id)["run_after"] == expected


def test_fail_job_ignores_non_numeric_retry_after(
    settings: Settings, queue_config: QueueConfig
) -> None:
    database = Database(settings.db_path)
    job_id = insert_job(database)
    claimed = claim_job(database, config=queue_config, worker_id="worker-a", now=NOW)
    assert claimed is not None

    fail_job(
        database,
        config=queue_config,
        job=claimed,
        error="invalid",
        now=NOW,
        retry_after="not-a-number",
    )

    delay = retry_delay(
        1, queue_config.retry_base_seconds, queue_config.retry_max_seconds
    )
    expected = timestamp(datetime.fromisoformat(NOW) + timedelta(seconds=delay))
    assert job_row(database, job_id)["run_after"] == expected


def test_retention_cleanup_github_events(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    old_stamp = "2025-01-01T00:00:00.000+00:00"
    new_stamp = "2026-11-01T00:00:00.000+00:00"
    with database.connection() as connection:
        # old event with done job
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("old1", "push", None, "owner/repo", None, "{}", old_stamp),
        )
        connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, locked_at, attempts, max_attempts, "
            "created_at, updated_at) VALUES (?, ?, 'done', ?, NULL, 1, 3, ?, ?)",
            ("old1", "github.event", old_stamp, old_stamp, old_stamp),
        )
        connection.execute(
            "INSERT INTO github_audit "
            "(delivery_id, event, action, outcome, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("old1", "push", None, "accepted", "old", old_stamp),
        )
        connection.execute(
            "INSERT INTO github_incident_analyses "
            "(delivery_id, event, repository, summary, severity, category, "
            "evidence_json, likely_cause, recommended_steps_json, confidence, "
            "requires_human_attention, model, context_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "old1",
                "push",
                "owner/repo",
                "old summary",
                "low",
                "category",
                "{}",
                "cause",
                "[]",
                0.5,
                0,
                "test-model",
                "sha256",
                old_stamp,
            ),
        )
        # old event with queued job should be preserved
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("old2", "push", None, "owner/repo", None, "{}", old_stamp),
        )
        connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, locked_at, attempts, max_attempts, "
            "created_at, updated_at) VALUES (?, ?, 'queued', ?, NULL, 0, 3, ?, ?)",
            ("old2", "github.event", old_stamp, old_stamp, old_stamp),
        )
        # old event with running job should be preserved
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("old3", "push", None, "owner/repo", None, "{}", old_stamp),
        )
        connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, locked_at, attempts, max_attempts, "
            "created_at, updated_at) VALUES (?, ?, 'running', ?, ?, 1, 3, ?, ?)",
            ("old3", "github.event", old_stamp, old_stamp, old_stamp, old_stamp),
        )
        # new event
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("new1", "push", None, "owner/repo", None, "{}", new_stamp),
        )
        connection.commit()
    deleted = retention_cleanup_github_events(
        database, older_than_days=180, now="2026-06-01T00:00:00.000+00:00"
    )
    assert deleted == 1
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT delivery_id FROM github_events"
        ).fetchall()
        events = {r[0] for r in rows}
        assert "old1" not in events
        assert "old2" in events
        assert "old3" in events
        assert "new1" in events
        # audit should not be deleted
        audit_count = connection.execute(
            "SELECT COUNT(*) FROM github_audit WHERE delivery_id='old1'"
        ).fetchone()[0]
        assert audit_count == 1
        # incident analysis for the removed event should be gone
        analysis_count = connection.execute(
            "SELECT COUNT(*) FROM github_incident_analyses WHERE delivery_id='old1'"
        ).fetchone()[0]
        assert analysis_count == 0


def test_retention_cleanup_github_events_invalid_days(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    with pytest.raises(ValueError):
        retention_cleanup_github_events(database, older_than_days=0)
