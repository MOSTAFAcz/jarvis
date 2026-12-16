"""Regression tests for notification escalation idempotency and concurrency.

These cover the bug where two workers (for example the same GitHub job processed
after a lease expiry race) could each create an escalation delivery, or where a
crash between updating the notification priority and inserting the delivery
could lose the escalation on retry.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate
from jarvis.notifications import (
    NotificationEngine,
    NotificationPolicy,
    NullAdapter,
    Priority,
    repository,
)

T0 = "2026-11-26T15:00:00.000+00:00"
DEDUPE = "github:delivery-123"
REPO_MIGRATIONS = (
    Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
)
PHASE_TEN_MIGRATIONS = (
    "001_init.sql",
    "002_github.sql",
    "003_queue_lease.sql",
    "004_queue_indexes.sql",
    "005_incident_analysis.sql",
    "006_notifications.sql",
    "007_discord_hardening.sql",
    "008_web_monitoring.sql",
    "009_web_monitoring_leases.sql",
    "010_web_monitoring_incident_analyses.sql",
)


def _database(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.initialize()
    return database


def _engine(database: Database) -> NotificationEngine:
    return NotificationEngine(
        database,
        adapters=[NullAdapter()],
        policy=NotificationPolicy(max_attempts=3),
    )


def _deliveries(database: Database) -> list[dict[str, object]]:
    with database.connection() as connection:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT id, notification_id, adapter, priority, state "
                "FROM notification_deliveries ORDER BY id"
            )
        ]


def _notifications(database: Database) -> list[dict[str, object]]:
    with database.connection() as connection:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT id, priority, state FROM notification_events ORDER BY id"
            )
        ]


def _notify(engine: NotificationEngine, priority: Priority, *, now: str) -> None:
    engine.notify(
        source="github",
        priority=priority,
        title=f"{priority.value} incident",
        message="incident context",
        dedupe_key=DEDUPE,
        now=now,
    )


def test_create_delivery_is_idempotent_per_priority(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    notification = engine.notify(
        source="github",
        priority=Priority.P2,
        title="warning",
        message="warning",
        dedupe_key=DEDUPE,
        now=T0,
    )
    assert notification is not None and notification.id is not None

    # Start from a notification with no deliveries to exercise the insert path.
    with database.connection() as connection:
        connection.execute("DELETE FROM notification_deliveries")
        connection.commit()

    first = repository.create_delivery(
        database,
        notification_id=notification.id,
        adapter="null",
        recipient="default",
        max_attempts=3,
        now=T0,
        priority=Priority.P2,
    )
    duplicate = repository.create_delivery(
        database,
        notification_id=notification.id,
        adapter="null",
        recipient="default",
        max_attempts=3,
        now=T0,
        priority=Priority.P2,
    )
    different_priority = repository.create_delivery(
        database,
        notification_id=notification.id,
        adapter="null",
        recipient="default",
        max_attempts=3,
        now=T0,
        priority=Priority.P1,
    )

    assert duplicate is None
    assert first is not None
    assert different_priority is not None
    assert {d["priority"] for d in _deliveries(database)} == {"P2", "P1"}


def test_retry_repairs_missing_baseline_delivery(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    _notify(engine, Priority.P2, now=T0)

    # Simulate a crash after the notification row was written but before the
    # baseline delivery was inserted.
    with database.connection() as connection:
        connection.execute("DELETE FROM notification_deliveries")
        connection.commit()
    assert _deliveries(database) == []

    _notify(engine, Priority.P2, now=T0)

    deliveries = _deliveries(database)
    assert len(deliveries) == 1
    assert deliveries[0]["priority"] == "P2"
    assert "delivery_repaired" in repository.audit_outcomes(database)


def test_retry_repairs_missing_escalation_delivery(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    _notify(engine, Priority.P2, now=T0)

    # Simulate a crash after refresh_notification() raised the priority to P1
    # but before the P1 delivery insert.
    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_events SET priority = 'P1' WHERE dedupe_key = ?",
            (DEDUPE,),
        )
        connection.execute("DELETE FROM notification_deliveries WHERE priority = 'P1'")
        connection.commit()
    assert [d["priority"] for d in _deliveries(database)] == ["P2"]

    _notify(engine, Priority.P1, now=T0)

    deliveries = _deliveries(database)
    assert [d["priority"] for d in deliveries] == ["P2", "P1"]
    assert _notifications(database)[0]["priority"] == "P1"
    assert "delivery_repaired" in repository.audit_outcomes(database)


def test_lower_priority_retry_after_escalation_does_not_add_delivery(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)
    _notify(engine, Priority.P2, now=T0)
    _notify(engine, Priority.P1, now=T0)

    _notify(engine, Priority.P2, now=T0)

    deliveries = _deliveries(database)
    assert [d["priority"] for d in deliveries] == ["P2", "P1"]
    assert _notifications(database)[0]["priority"] == "P1"


def test_repeated_p1_retries_do_not_duplicate_escalation(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    _notify(engine, Priority.P2, now=T0)

    for _ in range(3):
        _notify(engine, Priority.P1, now=T0)

    deliveries = _deliveries(database)
    assert [d["priority"] for d in deliveries] == ["P2", "P1"]
    assert sum(1 for d in deliveries if d["priority"] == "P1") == 1


def test_concurrent_handlers_create_single_escalation_delivery(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)
    _notify(engine, Priority.P2, now=T0)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def escalate() -> None:
        barrier.wait()
        try:
            _notify(engine, Priority.P1, now=T0)
        except BaseException as exc:  # noqa: BLE001 - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=escalate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    deliveries = _deliveries(database)
    escalation = [d for d in deliveries if d["priority"] == "P1"]
    assert len(deliveries) == 2
    assert len(escalation) == 1
    assert _notifications(database)[0]["priority"] == "P1"


def test_concurrent_analyses_with_conflicting_priorities_converge(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def analyse(priority: Priority) -> None:
        barrier.wait()
        try:
            _notify(engine, priority, now=T0)
        except BaseException as exc:  # noqa: BLE001 - surfaced in assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=analyse, args=(Priority.P2,)),
        threading.Thread(target=analyse, args=(Priority.P1,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    notifications = _notifications(database)
    assert len(notifications) == 1
    assert notifications[0]["priority"] == "P1"
    deliveries = _deliveries(database)
    escalation = [d for d in deliveries if d["priority"] == "P1"]
    assert len(escalation) == 1
    assert len(deliveries) in {1, 2}


def test_migration_011_upgrades_phase_10_database_with_duplicate_deliveries(
    tmp_path: Path,
) -> None:
    # Build a real phase-10 database by applying migrations 001..010 only.
    phase_ten = tmp_path / "migrations_v10"
    phase_ten.mkdir()
    for name in PHASE_TEN_MIGRATIONS:
        shutil.copy2(REPO_MIGRATIONS / name, phase_ten / name)

    db_path = tmp_path / "jarvis.db"
    connection = sqlite3.connect(db_path)
    try:
        assert migrate(connection, phase_ten) == 10
        connection.execute(
            "INSERT INTO notification_events "
            "(source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("github", "P1", "t", "m", DEDUPE, DEDUPE, "queued", T0, T0),
        )
        notification_id = int(
            connection.execute(
                "SELECT id FROM notification_events WHERE dedupe_key = ?", (DEDUPE,)
            ).fetchone()[0]
        )
        # Two deliveries for the same notification/adapter, as produced by the
        # escalation race before the priority column existed.
        for _ in range(2):
            connection.execute(
                "INSERT INTO notification_deliveries "
                "(notification_id, adapter, recipient, state, attempts, "
                "max_attempts, run_after, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (notification_id, "discord", "default", "queued", 0, 3, T0, T0, T0),
            )
        connection.commit()

        assert migrate(connection, REPO_MIGRATIONS) == 13
        assert current_version(connection) == 13

        columns = {
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(notification_deliveries)"
            )
        }
        assert "priority" in columns
        # Backfilled from the notification priority and de-duplicated so the
        # unique index can be created on legacy data.
        priorities = [
            str(row[0])
            for row in connection.execute(
                "SELECT priority FROM notification_deliveries"
            )
        ]
        assert priorities == ["P1"]
        indexes = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert "idx_notification_deliveries_unique_priority" in indexes

        # The unique key is now enforced by SQLite itself.
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO notification_deliveries "
                "(notification_id, adapter, recipient, state, attempts, "
                "max_attempts, run_after, created_at, updated_at, priority) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (notification_id, "discord", "default", "queued", 0, 3, T0, T0, T0, "P1"),
            )
    finally:
        connection.close()
