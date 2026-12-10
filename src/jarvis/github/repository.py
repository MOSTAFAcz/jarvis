"""Durable storage for accepted GitHub webhook deliveries."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from jarvis.core.redaction import redact_text
from jarvis.database.database import Database

_SAFE_TEXT = re.compile(r"^[A-Za-z0-9_.:@/ +,'()\[\]=?&%-]*$")
_JOB_STATUSES = ("queued", "running", "done", "failed", "dead")


@dataclass(frozen=True)
class DeliveryRecord:
    delivery_id: str
    event: str
    action: str | None
    repository: str | None
    installation_id: str | None
    payload: str


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def load_delivery(database: Database, delivery_id: str) -> DeliveryRecord | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT delivery_id, event, action, repository, installation_id, payload "
            "FROM github_events WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
    if row is None:
        return None
    return DeliveryRecord(
        delivery_id=str(row["delivery_id"]),
        event=str(row["event"]),
        action=str(row["action"]) if row["action"] is not None else None,
        repository=str(row["repository"]) if row["repository"] is not None else None,
        installation_id=(
            str(row["installation_id"]) if row["installation_id"] is not None else None
        ),
        payload=str(row["payload"]),
    )


def _safe_text(value: object, limit: int) -> str | None:
    if value is None:
        return None
    text = redact_text(" ".join(str(value).split()))
    if not text or len(text) > limit or not _SAFE_TEXT.fullmatch(text):
        return None
    return text


def _row_value(row: Mapping[str, Any], key: str) -> Any:
    return row[key]


def _page(limit: int, offset: int) -> tuple[int, int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    return limit, offset


def list_events(
    database: Database,
    *,
    event: str | None = None,
    repository: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    limit, offset = _page(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if event is not None:
        clauses.append("event = ?")
        params.append(event)
    if repository is not None:
        clauses.append("repository = ?")
        params.append(repository)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM github_events{where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT delivery_id, event, action, repository, installation_id, "
            f"received_at FROM github_events{where} "
            "ORDER BY received_at DESC, delivery_id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    items = [
        {
            "delivery_id": _safe_text(_row_value(row, "delivery_id"), 128),
            "event": _safe_text(_row_value(row, "event"), 64),
            "action": _safe_text(_row_value(row, "action"), 64),
            "repository": _safe_text(_row_value(row, "repository"), 200),
            "installation_id": _safe_text(_row_value(row, "installation_id"), 64),
            "received_at": _safe_text(_row_value(row, "received_at"), 64),
        }
        for row in rows
    ]
    return items, total


def list_jobs(
    database: Database,
    *,
    status: str | None = None,
    delivery_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    limit, offset = _page(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if delivery_id is not None:
        clauses.append("delivery_id = ?")
        params.append(delivery_id)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM github_jobs{where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT id, delivery_id, kind, status, run_after, attempts, max_attempts, "
            f"last_error, created_at, updated_at FROM github_jobs{where} "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    items = [
        {
            "id": int(_row_value(row, "id")),
            "delivery_id": _safe_text(_row_value(row, "delivery_id"), 128),
            "kind": _safe_text(_row_value(row, "kind"), 64),
            "status": _safe_text(_row_value(row, "status"), 16),
            "run_after": _safe_text(_row_value(row, "run_after"), 64),
            "attempts": int(_row_value(row, "attempts")),
            "max_attempts": int(_row_value(row, "max_attempts")),
            "last_error": _safe_text(_row_value(row, "last_error"), 500),
            "created_at": _safe_text(_row_value(row, "created_at"), 64),
            "updated_at": _safe_text(_row_value(row, "updated_at"), 64),
        }
        for row in rows
    ]
    return items, total


def list_audit(
    database: Database,
    *,
    event: str | None = None,
    outcome: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    limit, offset = _page(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if event is not None:
        clauses.append("event = ?")
        params.append(event)
    if outcome is not None:
        clauses.append("outcome = ?")
        params.append(outcome)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM github_audit{where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT id, delivery_id, event, action, outcome, detail, created_at "
            f"FROM github_audit{where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    items = [
        {
            "id": int(_row_value(row, "id")),
            "delivery_id": _safe_text(_row_value(row, "delivery_id"), 128),
            "event": _safe_text(_row_value(row, "event"), 64),
            "action": _safe_text(_row_value(row, "action"), 64),
            "outcome": _safe_text(_row_value(row, "outcome"), 64),
            "detail": _safe_text(_row_value(row, "detail"), 500),
            "created_at": _safe_text(_row_value(row, "created_at"), 64),
        }
        for row in rows
    ]
    return items, total


def github_schema_ready(database: Database) -> bool:
    required = {"github_events", "github_jobs", "github_audit"}
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return required.issubset({str(row["name"]) for row in rows})


def github_counts(database: Database) -> dict[str, Any]:
    with database.connection() as connection:
        jobs = {
            str(row["status"]): int(row["count"])
            for row in connection.execute(
                "SELECT status, COUNT(*) AS count FROM github_jobs GROUP BY status"
            )
        }
        events = int(
            connection.execute("SELECT COUNT(*) AS count FROM github_events").fetchone()[
                "count"
            ]
        )
        audit = int(
            connection.execute("SELECT COUNT(*) AS count FROM github_audit").fetchone()[
                "count"
            ]
        )
    return {
        "events": events,
        "jobs": {status: jobs.get(status, 0) for status in _JOB_STATUSES},
        "audit": audit,
    }


def _age_seconds(value: object | None, now: datetime) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return round(max(0.0, (now - moment.astimezone(UTC)).total_seconds()), 3)


def github_metrics(database: Database) -> dict[str, Any]:
    counts = github_counts(database)
    now = datetime.now(UTC)
    with database.connection() as connection:
        events_by_event = {
            str(row["event"]): int(row["count"])
            for row in connection.execute(
                "SELECT event, COUNT(*) AS count FROM github_events GROUP BY event"
            )
        }
        audit_by_outcome = {
            str(row["outcome"]): int(row["count"])
            for row in connection.execute(
                "SELECT outcome, COUNT(*) AS count FROM github_audit GROUP BY outcome"
            )
        }
        oldest_queued = connection.execute(
            "SELECT MIN(run_after) AS value FROM github_jobs WHERE status = 'queued'"
        ).fetchone()["value"]
        oldest_running = connection.execute(
            "SELECT MIN(locked_at) AS value FROM github_jobs WHERE status = 'running'"
        ).fetchone()["value"]
    return {
        **counts,
        "events_by_event": events_by_event,
        "audit_by_outcome": audit_by_outcome,
        "oldest_queued_seconds": _age_seconds(oldest_queued, now),
        "oldest_running_seconds": _age_seconds(oldest_running, now),
    }


def retention_cleanup_github_events(
    database: Database,
    *,
    older_than_days: int,
    now: str | None = None,
) -> int:
    """Delete old, fully finished GitHub events older than N days.

    Events that still have a job in a pending state (``queued`` or ``running``)
    are preserved, per the retention policy. The decision and the corresponding
    deletes run inside a single ``BEGIN IMMEDIATE`` transaction so a concurrent
    claim cannot move a job into an active state between the check and the
    removal. ``github_audit`` rows are never touched.
    """
    if older_than_days < 1:
        raise ValueError("older_than_days must be at least 1")
    now_str = utc_now() if now is None else now
    now_dt = datetime.fromisoformat(now_str)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=UTC)
    cutoff = (now_dt.astimezone(UTC) - timedelta(days=older_than_days)).isoformat(
        timespec="milliseconds"
    )
    deleted = 0
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT e.delivery_id FROM github_events AS e WHERE e.received_at < ?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                delivery_id = str(row["delivery_id"])
                in_progress = connection.execute(
                    "SELECT 1 FROM github_jobs WHERE delivery_id = ? "
                    "AND status IN ('queued', 'running') LIMIT 1",
                    (delivery_id,),
                ).fetchone()
                if in_progress is not None:
                    continue
                connection.execute(
                    "DELETE FROM github_incident_analyses WHERE delivery_id = ?",
                    (delivery_id,),
                )
                connection.execute(
                    "DELETE FROM github_jobs WHERE delivery_id = ?",
                    (delivery_id,),
                )
                connection.execute(
                    "DELETE FROM github_events WHERE delivery_id = ?",
                    (delivery_id,),
                )
                deleted += 1
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return deleted


def record_delivery(
    database: Database,
    record: DeliveryRecord,
    max_attempts: int,
) -> bool:
    stamp = utc_now()
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            inserted = connection.execute(
                "INSERT OR IGNORE INTO github_events "
                "(delivery_id, event, action, repository, installation_id, payload, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.delivery_id,
                    record.event,
                    record.action,
                    record.repository,
                    record.installation_id,
                    record.payload,
                    stamp,
                ),
            )
            if inserted.rowcount == 0:
                logged = connection.execute(
                    "SELECT 1 FROM github_audit WHERE delivery_id = ? "
                    "AND outcome = 'duplicate_delivery' LIMIT 1",
                    (record.delivery_id,),
                ).fetchone()
                if logged is None:
                    connection.execute(
                        "INSERT INTO github_audit "
                        "(delivery_id, event, action, outcome, detail, created_at) "
                        "VALUES (?, ?, ?, 'duplicate_delivery', ?, ?)",
                        (
                            record.delivery_id,
                            record.event,
                            record.action,
                            f"repository={record.repository or 'unknown'}",
                            stamp,
                        ),
                    )
                connection.commit()
                return False

            connection.execute(
                "INSERT INTO github_jobs "
                "(delivery_id, kind, status, run_after, locked_at, attempts, "
                "max_attempts, created_at, updated_at) "
                "VALUES (?, ?, 'queued', ?, NULL, 0, ?, ?, ?)",
                (
                    record.delivery_id,
                    "github.event",
                    stamp,
                    max_attempts,
                    stamp,
                    stamp,
                ),
            )
            connection.execute(
                "INSERT INTO github_audit "
                "(delivery_id, event, action, outcome, detail, created_at) "
                "VALUES (?, ?, ?, 'accepted', ?, ?)",
                (
                    record.delivery_id,
                    record.event,
                    record.action,
                    f"repository={record.repository or 'unknown'}",
                    stamp,
                ),
            )
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
