"""Durable storage for accepted GitHub webhook deliveries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from jarvis.database.database import Database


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
