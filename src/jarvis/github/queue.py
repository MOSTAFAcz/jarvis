"""SQLite-backed durable queue for GitHub jobs."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from jarvis.core.redaction import redact_text
from jarvis.database.database import Database

MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class QueueConfig:
    lease_seconds: int
    poll_seconds: float
    retry_base_seconds: float
    retry_max_seconds: float
    max_attempts: int

    def __post_init__(self) -> None:
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        if self.retry_base_seconds <= 0:
            raise ValueError("retry_base_seconds must be positive")
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry_max_seconds must be >= retry_base_seconds")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    delivery_id: str
    kind: str
    attempts: int
    max_attempts: int
    worker_id: str
    locked_at: str
    lease_expires_at: str


class JobStateError(RuntimeError):
    pass


def timestamp(value: datetime | str | None = None) -> str:
    moment = datetime.now(UTC) if value is None else value
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def retry_delay(attempt: int, base_seconds: float, max_seconds: float) -> float:
    if attempt < 1:
        raise ValueError("attempt must be at least 1")
    return min(max_seconds, base_seconds * (2 ** (attempt - 1)))


def _bounded_retry_after(value: object) -> float | None:
    try:
        delay = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(delay) or delay <= 0:
        return None
    return min(delay, MAX_RETRY_AFTER_SECONDS)


def _error_text(error: BaseException | str) -> str:
    if isinstance(error, BaseException):
        name = type(error).__name__
        detail = " ".join(str(error).split())
        text = f"{name}: {detail}" if detail else name
    else:
        text = " ".join(str(error).split())
    return redact_text(text)[:500] or "unknown_error"


def _audit_locked(
    connection,
    delivery_id: str | None,
    event: str | None,
    action: str | None,
    outcome: str,
    detail: str,
    stamp: str,
) -> None:
    connection.execute(
        "INSERT INTO github_audit "
        "(delivery_id, event, action, outcome, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (delivery_id, event, action, outcome, detail[:500], stamp),
    )


def _audit_job_locked(
    connection,
    job_id: int,
    outcome: str,
    detail: str,
    stamp: str,
) -> None:
    row = connection.execute(
        "SELECT e.delivery_id, e.event, e.action "
        "FROM github_jobs AS j "
        "JOIN github_events AS e ON e.delivery_id = j.delivery_id "
        "WHERE j.id = ?",
        (job_id,),
    ).fetchone()
    if row is None:
        return
    _audit_locked(
        connection,
        row["delivery_id"],
        row["event"],
        row["action"],
        outcome,
        f"job_id={job_id} {detail}",
        stamp,
    )


def _finish_attempt_locked(
    connection,
    *,
    config: QueueConfig,
    job_id: int,
    worker_id: str | None,
    error_detail: str,
    reason: str,
    stamp: str,
    locked_at: str | None = None,
    retry_after: float | None = None,
    permanent: bool = False,
) -> str | None:
    worker_clause = ""
    worker_params: tuple[str, ...] = ()
    if worker_id is not None:
        worker_clause = " AND worker_id = ?"
        worker_params = (worker_id,)

    row = connection.execute(
        "SELECT attempts, max_attempts, locked_at FROM github_jobs "
        f"WHERE id = ? AND status = 'running'{worker_clause}",
        (job_id, *worker_params),
    ).fetchone()
    if row is None:
        return None

    attempts = int(row["attempts"])
    max_attempts = int(row["max_attempts"])
    owner_clause = ""
    owner_params: tuple[object, ...] = ()
    if worker_id is not None:
        if locked_at is None or str(row["locked_at"]) != locked_at:
            return None
        owner_clause = " AND worker_id = ? AND attempts = ? AND locked_at = ?"
        owner_params = (worker_id, attempts, locked_at)
    if permanent or attempts >= max_attempts:
        status = "dead"
        run_after = stamp
        outcome = "dead_letter"
        detail = (
            f"reason={reason} error={error_detail} "
            f"attempts={attempts} max_attempts={max_attempts}"
        )
    else:
        status = "queued"
        delay = retry_delay(attempts, config.retry_base_seconds, config.retry_max_seconds)
        bounded_retry_after = _bounded_retry_after(retry_after)
        if bounded_retry_after is not None:
            delay = max(delay, bounded_retry_after)
        run_after = timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=delay))
        outcome = "retry_scheduled"
        detail = (
            f"reason={reason} error={error_detail} "
            f"attempts={attempts} delay_seconds={delay:.3f}"
        )

    updated = connection.execute(
        "UPDATE github_jobs SET status = ?, run_after = ?, locked_at = NULL, "
        "worker_id = NULL, lease_expires_at = NULL, last_error = ?, updated_at = ? "
        f"WHERE id = ? AND status = 'running'{owner_clause}",
        (status, run_after, error_detail, stamp, job_id, *owner_params),
    )
    if updated.rowcount != 1:
        return None
    _audit_job_locked(connection, job_id, outcome, detail, stamp)
    return outcome


def _recover_expired_locked(
    connection,
    *,
    config: QueueConfig,
    stamp: str,
) -> list[int]:
    rows = connection.execute(
        "SELECT id FROM github_jobs "
        "WHERE status = 'running' "
        "AND (lease_expires_at IS NULL OR lease_expires_at <= ?) "
        "ORDER BY id",
        (stamp,),
    ).fetchall()
    recovered: list[int] = []
    for row in rows:
        outcome = _finish_attempt_locked(
            connection,
            config=config,
            job_id=int(row["id"]),
            worker_id=None,
            error_detail="lease_expired",
            reason="lease_expired",
            stamp=stamp,
        )
        if outcome is not None:
            recovered.append(int(row["id"]))
    return recovered


def recover_expired_leases(
    database: Database,
    *,
    config: QueueConfig,
    now: datetime | str | None = None,
) -> list[int]:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            recovered = _recover_expired_locked(connection, config=config, stamp=stamp)
            connection.commit()
            return recovered
        except Exception:
            connection.rollback()
            raise


def renew_lease(
    database: Database,
    *,
    job: ClaimedJob,
    lease_seconds: int,
    now: datetime | str | None = None,
) -> bool:
    stamp = timestamp(now)
    lease_expires_at = timestamp(
        datetime.fromisoformat(stamp) + timedelta(seconds=lease_seconds)
    )
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            updated = connection.execute(
                "UPDATE github_jobs SET lease_expires_at = ?, updated_at = ? "
                "WHERE id = ? AND status = 'running' AND worker_id = ? "
                "AND attempts = ? AND locked_at = ?",
                (
                    lease_expires_at,
                    stamp,
                    job.id,
                    job.worker_id,
                    job.attempts,
                    job.locked_at,
                ),
            )
            connection.commit()
            return updated.rowcount == 1
        except Exception:
            connection.rollback()
            raise


def claim_job(
    database: Database,
    *,
    config: QueueConfig,
    worker_id: str,
    now: datetime | str | None = None,
) -> ClaimedJob | None:
    stamp = timestamp(now)
    lease_expires_at = timestamp(
        datetime.fromisoformat(stamp) + timedelta(seconds=config.lease_seconds)
    )
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _recover_expired_locked(connection, config=config, stamp=stamp)
            row = connection.execute(
                "SELECT id FROM github_jobs "
                "WHERE status = 'queued' AND run_after <= ? "
                "ORDER BY run_after, id LIMIT 1",
                (stamp,),
            ).fetchone()
            if row is None:
                connection.commit()
                return None

            job_id = int(row["id"])
            updated = connection.execute(
                "UPDATE github_jobs SET status = 'running', attempts = attempts + 1, "
                "worker_id = ?, locked_at = ?, lease_expires_at = ?, last_error = NULL, "
                "updated_at = ? "
                "WHERE id = ? AND status = 'queued' AND run_after <= ?",
                (worker_id, stamp, lease_expires_at, stamp, job_id, stamp),
            )
            if updated.rowcount != 1:
                connection.rollback()
                return None

            claimed = connection.execute(
                "SELECT id, delivery_id, kind, attempts, max_attempts, worker_id, "
                "locked_at, lease_expires_at FROM github_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if claimed is None:
                raise JobStateError(f"claimed job {job_id} disappeared")
            _audit_job_locked(
                connection,
                job_id,
                "job_claimed",
                f"worker_id={worker_id} lease_expires_at={lease_expires_at}",
                stamp,
            )
            connection.commit()
            return ClaimedJob(
                id=int(claimed["id"]),
                delivery_id=str(claimed["delivery_id"]),
                kind=str(claimed["kind"]),
                attempts=int(claimed["attempts"]),
                max_attempts=int(claimed["max_attempts"]),
                worker_id=str(claimed["worker_id"]),
                locked_at=str(claimed["locked_at"]),
                lease_expires_at=str(claimed["lease_expires_at"]),
            )
        except Exception:
            connection.rollback()
            raise


def complete_job(
    database: Database,
    *,
    job: ClaimedJob,
    now: datetime | str | None = None,
) -> None:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            updated = connection.execute(
                "UPDATE github_jobs SET status = 'done', locked_at = NULL, "
                "worker_id = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE id = ? AND status = 'running' AND worker_id = ? "
                "AND attempts = ? AND locked_at = ?",
                (stamp, job.id, job.worker_id, job.attempts, job.locked_at),
            )
            if updated.rowcount != 1:
                raise JobStateError(f"job {job.id} is no longer owned by {job.worker_id}")
            _audit_job_locked(
                connection,
                job.id,
                "job_completed",
                f"worker_id={job.worker_id}",
                stamp,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise


def fail_job(
    database: Database,
    *,
    config: QueueConfig,
    job: ClaimedJob,
    error: BaseException | str,
    now: datetime | str | None = None,
    retry_after: float | None = None,
    permanent: bool = False,
) -> str:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            outcome = _finish_attempt_locked(
                connection,
                config=config,
                job_id=job.id,
                worker_id=job.worker_id,
                error_detail=_error_text(error),
                reason="handler_error",
                stamp=stamp,
                locked_at=job.locked_at,
                retry_after=retry_after,
                permanent=permanent,
            )
            if outcome is None:
                raise JobStateError(f"job {job.id} is no longer owned by {job.worker_id}")
            connection.commit()
            return outcome
        except Exception:
            connection.rollback()
            raise


def release_worker_jobs(
    database: Database,
    *,
    config: QueueConfig,
    worker_id: str,
    reason: str,
    now: datetime | str | None = None,
) -> list[int]:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT id, attempts, locked_at FROM github_jobs "
                "WHERE status = 'running' AND worker_id = ? ORDER BY id",
                (worker_id,),
            ).fetchall()
            released: list[int] = []
            for row in rows:
                job_id = int(row["id"])
                claimed_attempts = int(row["attempts"])
                locked_at = str(row["locked_at"])
                attempts = max(0, claimed_attempts - 1)
                updated = connection.execute(
                    "UPDATE github_jobs SET status = 'queued', attempts = ?, run_after = ?, "
                    "locked_at = NULL, worker_id = NULL, lease_expires_at = NULL, "
                    "last_error = NULL, updated_at = ? "
                    "WHERE id = ? AND status = 'running' AND worker_id = ? "
                    "AND attempts = ? AND locked_at = ?",
                    (
                        attempts,
                        stamp,
                        stamp,
                        job_id,
                        worker_id,
                        claimed_attempts,
                        locked_at,
                    ),
                )
                if updated.rowcount != 1:
                    continue
                _audit_job_locked(
                    connection,
                    job_id,
                    "job_released",
                    f"worker_id={worker_id} reason={reason}",
                    stamp,
                )
                released.append(job_id)
            connection.commit()
            return released
        except Exception:
            connection.rollback()
            raise
