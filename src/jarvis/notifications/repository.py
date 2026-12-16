"""SQLite storage for notification outbox records and deliveries."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from jarvis.database.database import Database

from .models import Delivery, Notification, NotificationState, Priority

DELIVERY_COLUMNS = (
    "id, notification_id, adapter, recipient, state, attempts, max_attempts, "
    "run_after, lease_until, worker_id, claim_token, last_error, message_id, "
    "created_at, updated_at, priority"
)


class ClaimLostError(RuntimeError):
    def __init__(self, message: str = "delivery claim is no longer valid") -> None:
        super().__init__(message)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def timestamp(value: datetime | str | None = None) -> str:
    moment = datetime.now(UTC) if value is None else value
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def shift(stamp: str, seconds: float) -> str:
    return timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=seconds))


def _notification_from_row(row: Mapping[str, Any]) -> Notification:
    return Notification(
        id=int(row["id"]),
        source=str(row["source"]),
        priority=Priority(str(row["priority"])),
        title=str(row["title"]),
        message=str(row["message"]),
        source_key=str(row["source_key"]),
        dedupe_key=str(row["dedupe_key"]),
        state=NotificationState(str(row["state"])),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _delivery_from_row(row: Mapping[str, Any]) -> Delivery:
    return Delivery(
        id=int(row["id"]),
        notification_id=int(row["notification_id"]),
        adapter=str(row["adapter"]),
        recipient=str(row["recipient"]),
        state=NotificationState(str(row["state"])),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        run_after=str(row["run_after"]),
        lease_until=str(row["lease_until"]) if row["lease_until"] is not None else None,
        worker_id=str(row["worker_id"]) if row["worker_id"] is not None else None,
        claim_token=str(row["claim_token"]) if row["claim_token"] is not None else None,
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        message_id=str(row["message_id"]) if row["message_id"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        priority=Priority(str(row["priority"])),
    )


def _worker_name(value: object) -> str:
    worker = " ".join(str(value).split())
    if not worker or len(worker) > 128:
        raise ValueError("worker_id must be between 1 and 128 characters")
    return worker


def create_notification(
    database: Database, notification: Notification
) -> tuple[Notification, bool]:
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT OR IGNORE INTO notification_events "
            "(source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                notification.source,
                notification.priority.value,
                notification.title,
                notification.message,
                notification.source_key,
                notification.dedupe_key,
                notification.state.value,
                notification.created_at,
                notification.updated_at,
            ),
        )
        connection.commit()
        if cursor.rowcount == 1:
            existing = load_notification(database, int(cursor.lastrowid))
        else:
            existing = load_notification_by_key(database, notification.dedupe_key)
    if existing is None:
        raise RuntimeError("notification insert did not produce a readable row")
    return existing, cursor.rowcount == 1


def load_notification(database: Database, notification_id: int) -> Notification | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at FROM notification_events WHERE id = ?",
            (notification_id,),
        ).fetchone()
    return None if row is None else _notification_from_row(row)


def load_notification_by_key(database: Database, dedupe_key: str) -> Notification | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at FROM notification_events WHERE dedupe_key = ?",
            (dedupe_key,),
        ).fetchone()
    return None if row is None else _notification_from_row(row)


def load_notification_by_source_key(database: Database, source_key: str) -> Notification | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at FROM notification_events WHERE source_key = ? "
            "ORDER BY id DESC LIMIT 1",
            (source_key,),
        ).fetchone()
    return None if row is None else _notification_from_row(row)


def refresh_notification(
    database: Database,
    notification_id: int,
    *,
    priority: Priority,
    title: str,
    message: str,
    now: str,
) -> Notification | None:
    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_events SET priority = ?, title = ?, message = ?, "
            "state = ?, updated_at = ? WHERE id = ?",
            (priority.value, title, message, NotificationState.QUEUED.value, now, notification_id),
        )
        connection.commit()
    return load_notification(database, notification_id)


def create_delivery(
    database: Database,
    *,
    notification_id: int,
    adapter: str,
    recipient: str,
    max_attempts: int,
    now: str,
    priority: Priority = Priority.P3,
) -> int | None:
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO notification_deliveries "
            "(notification_id, adapter, recipient, state, attempts, max_attempts, "
            "run_after, lease_until, worker_id, claim_token, last_error, message_id, "
            "created_at, updated_at, priority) "
            "VALUES (?, ?, ?, ?, 0, ?, ?, NULL, NULL, NULL, NULL, NULL, ?, ?, ?) "
            "ON CONFLICT (notification_id, adapter, priority) DO NOTHING",
            (
                notification_id,
                adapter,
                recipient,
                NotificationState.QUEUED.value,
                max_attempts,
                now,
                now,
                now,
                priority.value,
            ),
        )
        inserted = cursor.rowcount > 0
        connection.commit()
    return int(cursor.lastrowid) if inserted else None


def has_recent_delivery(
    database: Database,
    *,
    source_key: str,
    adapter: str,
    recipient: str,
    since: str,
) -> bool:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM notification_deliveries AS d "
            "JOIN notification_events AS n ON n.id = d.notification_id "
            "WHERE n.source_key = ? AND d.adapter = ? AND d.recipient = ? "
            "AND d.created_at >= ? LIMIT 1",
            (source_key, adapter, recipient, since),
        ).fetchone()
    return row is not None


def list_due_deliveries(database: Database, *, now: str, limit: int = 100) -> list[Delivery]:
    with database.connection() as connection:
        rows = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries "
            "WHERE (state = ? AND run_after <= ?) "
            "OR (state = ? AND lease_until IS NOT NULL AND lease_until <= ?) "
            "ORDER BY run_after, id LIMIT ?",
            (
                NotificationState.QUEUED.value,
                now,
                NotificationState.PROCESSING.value,
                now,
                limit,
            ),
        ).fetchall()
    return [_delivery_from_row(row) for row in rows]


def claim_due_deliveries(
    database: Database,
    *,
    now: str,
    worker_id: str,
    lease_seconds: float,
    limit: int = 100,
) -> list[Delivery]:
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if not math.isfinite(lease_seconds) or lease_seconds <= 0:
        raise ValueError("lease_seconds must be a finite positive number")
    worker = _worker_name(worker_id)
    lease_until = shift(now, lease_seconds)
    claimed: list[Delivery] = []
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries "
            "WHERE (state = ? AND run_after <= ?) "
            "OR (state = ? AND lease_until IS NOT NULL AND lease_until <= ?) "
            "ORDER BY run_after, id LIMIT ?",
            (
                NotificationState.QUEUED.value,
                now,
                NotificationState.PROCESSING.value,
                now,
                limit,
            ),
        ).fetchall()
        for row in rows:
            token = uuid4().hex
            cursor = connection.execute(
                "UPDATE notification_deliveries SET state = ?, attempts = attempts + 1, "
                "run_after = ?, lease_until = ?, worker_id = ?, claim_token = ?, "
                "updated_at = ? WHERE id = ? AND claim_token IS ?",
                (
                    NotificationState.PROCESSING.value,
                    now,
                    lease_until,
                    worker,
                    token,
                    now,
                    int(row["id"]),
                    row["claim_token"],
                ),
            )
            if cursor.rowcount != 1:
                continue
            current = connection.execute(
                f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries "
                "WHERE id = ? AND worker_id = ? AND claim_token = ?",
                (int(row["id"]), worker, token),
            ).fetchone()
            if current is not None:
                claimed.append(_delivery_from_row(current))
        connection.commit()
    return claimed


def load_delivery(database: Database, delivery_id: int) -> Delivery | None:
    with database.connection() as connection:
        row = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries WHERE id = ?",
            (delivery_id,),
        ).fetchone()
    return None if row is None else _delivery_from_row(row)


def finish_delivery(
    database: Database,
    delivery: Delivery,
    *,
    state: NotificationState,
    now: str,
    run_after: str | None = None,
    last_error: str | None = None,
    message_id: str | None = None,
) -> Delivery:
    if delivery.id is None or not delivery.worker_id or not delivery.claim_token:
        raise ClaimLostError()
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "UPDATE notification_deliveries SET state = ?, attempts = ?, run_after = ?, "
            "lease_until = NULL, worker_id = NULL, claim_token = NULL, last_error = ?, "
            "message_id = ?, updated_at = ? WHERE id = ? AND state = ? AND worker_id = ? "
            "AND claim_token = ?",
            (
                state.value,
                delivery.attempts,
                run_after or now,
                last_error,
                message_id,
                now,
                delivery.id,
                NotificationState.PROCESSING.value,
                delivery.worker_id,
                delivery.claim_token,
            ),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            raise ClaimLostError()
        row = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries WHERE id = ?",
            (delivery.id,),
        ).fetchone()
        connection.commit()
    if row is None:
        raise ClaimLostError()
    return _delivery_from_row(row)


def update_delivery(
    database: Database,
    delivery_id: int,
    *,
    state: NotificationState,
    attempts: int,
    run_after: str,
    last_error: str | None,
    message_id: str | None,
    now: str,
) -> None:
    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET state = ?, attempts = ?, run_after = ?, "
            "last_error = ?, message_id = ?, lease_until = NULL, worker_id = NULL, "
            "claim_token = NULL, updated_at = ? WHERE id = ?",
            (state.value, attempts, run_after, last_error, message_id, now, delivery_id),
        )
        connection.commit()


def set_notification_state_from_deliveries(
    database: Database, notification_id: int, *, now: str
) -> NotificationState:
    with database.connection() as connection:
        states = {
            str(row["state"])
            for row in connection.execute(
                "SELECT state FROM notification_deliveries WHERE notification_id = ?",
                (notification_id,),
            )
        }
        if NotificationState.ACKNOWLEDGED.value in states:
            state = NotificationState.ACKNOWLEDGED
        elif (
            NotificationState.QUEUED.value in states
            or NotificationState.PROCESSING.value in states
        ):
            state = NotificationState.QUEUED
        elif NotificationState.SENT.value in states:
            state = NotificationState.SENT
        else:
            state = NotificationState.DEAD
        connection.execute(
            "UPDATE notification_events SET state = ?, updated_at = ? WHERE id = ?",
            (state.value, now, notification_id),
        )
        connection.commit()
    return state


def retention_cleanup_notifications(
    database: Database,
    *,
    older_than_days: int,
    now: str | None = None,
) -> int:
    """Delete old, fully finished notification events/deliveries older than N days.

    Notifications that still have any delivery in a pending state (``queued`` or
    ``processing``) are preserved, per the retention policy. The decision and the
    corresponding deletes run inside a single ``BEGIN IMMEDIATE`` transaction so a
    concurrent claim cannot move a delivery into an active state between the check
    and the removal. ``notification_audit`` rows are never touched.
    """
    if older_than_days < 1:
        raise ValueError("older_than_days must be at least 1")
    now_str = timestamp(now) if now is not None else utc_now()
    cutoff_dt = datetime.fromisoformat(now_str) - timedelta(days=older_than_days)
    cutoff = timestamp(cutoff_dt)
    pending_states = (
        NotificationState.QUEUED.value,
        NotificationState.PROCESSING.value,
    )
    deleted = 0
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT id FROM notification_events WHERE created_at < ?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                notification_id = int(row["id"])
                pending = connection.execute(
                    "SELECT 1 FROM notification_deliveries "
                    "WHERE notification_id = ? AND state IN (?, ?) LIMIT 1",
                    (notification_id, *pending_states),
                ).fetchone()
                if pending is not None:
                    continue
                connection.execute(
                    "DELETE FROM notification_deliveries WHERE notification_id = ?",
                    (notification_id,),
                )
                connection.execute(
                    "DELETE FROM notification_events WHERE id = ?",
                    (notification_id,),
                )
                deleted += 1
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return deleted


def acknowledge_delivery(
    database: Database, delivery_id: int, *, now: str
) -> tuple[Delivery, Notification, bool] | None:
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries WHERE id = ?",
            (delivery_id,),
        ).fetchone()
        if row is None:
            connection.rollback()
            return None
        delivery = _delivery_from_row(row)
        if delivery.state not in {NotificationState.SENT, NotificationState.ACKNOWLEDGED}:
            connection.rollback()
            return None
        changed = delivery.state is NotificationState.SENT
        if changed:
            connection.execute(
                "UPDATE notification_deliveries SET state = ?, lease_until = NULL, "
                "worker_id = NULL, claim_token = NULL, updated_at = ? WHERE id = ?",
                (NotificationState.ACKNOWLEDGED.value, now, delivery_id),
            )
            connection.execute(
                "UPDATE notification_events SET state = ?, updated_at = ? WHERE id = ?",
                (NotificationState.ACKNOWLEDGED.value, now, delivery.notification_id),
            )
        current = connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM notification_deliveries WHERE id = ?",
            (delivery_id,),
        ).fetchone()
        notification_row = connection.execute(
            "SELECT id, source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at FROM notification_events WHERE id = ?",
            (delivery.notification_id,),
        ).fetchone()
        connection.commit()
    if current is None or notification_row is None:
        return None
    return _delivery_from_row(current), _notification_from_row(notification_row), changed


def insert_audit(
    database: Database,
    *,
    notification_id: int | None,
    delivery_id: int | None,
    outcome: str,
    detail: str,
    now: str,
) -> None:
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO notification_audit "
            "(notification_id, delivery_id, outcome, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (notification_id, delivery_id, outcome[:64], detail[:500], now),
        )
        connection.commit()


def audit_outcomes(database: Database) -> list[str]:
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT outcome FROM notification_audit ORDER BY id"
        ).fetchall()
    return [str(row["outcome"]) for row in rows]


__all__ = [
    "ClaimLostError",
    "DELIVERY_COLUMNS",
    "Delivery",
    "Notification",
    "acknowledge_delivery",
    "audit_outcomes",
    "claim_due_deliveries",
    "create_delivery",
    "create_notification",
    "finish_delivery",
    "has_recent_delivery",
    "insert_audit",
    "list_due_deliveries",
    "load_delivery",
    "load_notification",
    "load_notification_by_key",
    "load_notification_by_source_key",
    "refresh_notification",
    "retention_cleanup_notifications",
    "set_notification_state_from_deliveries",
    "shift",
    "timestamp",
    "update_delivery",
    "utc_now",
]
