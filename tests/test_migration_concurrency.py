"""Deterministic tests for concurrent database initialization and migrations.

The API and Discord services call ``Database.initialize()`` from separate
processes at boot. These tests drive that handshake from multiple threads (one
SQLite connection per worker) and rely on ``threading.Barrier`` for real
overlap, never on ``sleep`` for ordering.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from jarvis.database import database as database_module
from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate

REPO_MIGRATIONS = (
    Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
)
PHASE_SIX_MIGRATIONS = (
    "001_init.sql",
    "002_github.sql",
    "003_queue_lease.sql",
    "004_queue_indexes.sql",
    "005_incident_analysis.sql",
    "006_notifications.sql",
)
STAMP = "2025-01-01T00:00:00.000+00:00"


def _build_phase_six(database_path: Path) -> str:
    """Create a notification + delivery at schema version 6 (007 pending)."""
    migrations = database_path.parent / "migrations_v6"
    migrations.mkdir()
    for name in PHASE_SIX_MIGRATIONS:
        shutil.copy2(REPO_MIGRATIONS / name, migrations / name)
    connection = sqlite3.connect(database_path)
    try:
        assert migrate(connection, migrations) == 6
        connection.execute(
            "INSERT INTO notification_events "
            "(source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("test", "P3", "t", "m", "key", "key", "queued", STAMP, STAMP),
        )
        notification_id = connection.execute(
            "SELECT id FROM notification_events WHERE dedupe_key = 'key'"
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO notification_deliveries "
            "(notification_id, adapter, recipient, state, attempts, max_attempts, "
            "run_after, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(notification_id), "adapter", "default", "queued", 0, 3, STAMP, STAMP, STAMP),
        )
        connection.commit()
    finally:
        connection.close()
    return STAMP


def _run_concurrent_initialize(database_path: Path, workers: int) -> list[Exception]:
    barrier = threading.Barrier(workers)
    errors: list[Exception] = []

    def initialize_once() -> None:
        barrier.wait()
        try:
            Database(database_path).initialize()
        except Exception as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(initialize_once) for _ in range(workers)]
        for future in futures:
            future.result()
    return errors


def _assert_schema_current(database_path: Path) -> None:
    with Database(database_path).connection() as connection:
        assert current_version(connection) == 12
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()
        assert phase is not None and str(phase[0]) == "12"
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "discord_command_state" in tables
        assert "notification_deliveries_new" not in tables
        delivery_columns = {
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(notification_deliveries)"
            )
        }
        assert "priority" in delivery_columns
        indexes = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert "idx_notification_deliveries_unique_priority" in indexes


def test_concurrent_initialize_on_empty_database(tmp_path: Path) -> None:
    database_path = tmp_path / "jarvis.db"

    errors = _run_concurrent_initialize(database_path, workers=2)

    assert errors == []
    _assert_schema_current(database_path)


def test_concurrent_initialize_on_already_migrated_database(tmp_path: Path) -> None:
    database_path = tmp_path / "jarvis.db"
    Database(database_path).initialize()

    errors = _run_concurrent_initialize(database_path, workers=2)

    assert errors == []
    _assert_schema_current(database_path)


def test_concurrent_initialize_with_pending_migration(tmp_path: Path) -> None:
    database_path = tmp_path / "jarvis.db"
    _build_phase_six(database_path)
    with sqlite3.connect(database_path) as connection:
        assert current_version(connection) == 6

    errors = _run_concurrent_initialize(database_path, workers=4)

    assert errors == []
    _assert_schema_current(database_path)
    with Database(database_path).connection() as connection:
        deliveries = connection.execute(
            "SELECT state, worker_id, claim_token FROM notification_deliveries"
        ).fetchall()
        assert len(deliveries) == 1
        assert deliveries[0]["state"] == "queued"
        assert deliveries[0]["worker_id"] is None
        assert deliveries[0]["claim_token"] is None


def test_failed_migration_then_retry_through_initialize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database_path = tmp_path / "jarvis.db"
    _build_phase_six(database_path)

    bad_migrations = tmp_path / "bad_migrations"
    bad_migrations.mkdir()
    for name in PHASE_SIX_MIGRATIONS:
        shutil.copy2(REPO_MIGRATIONS / name, bad_migrations / name)
    (bad_migrations / "007_discord_hardening.sql").write_text(
        "CREATE TABLE notification_deliveries_new (id INTEGER PRIMARY KEY);\n"
        "THIS IS NOT VALID SQL;\n",
        encoding="utf-8",
    )

    database = Database(database_path)
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", bad_migrations)
    with pytest.raises(RuntimeError, match="Database initialization failed"):
        database.initialize()

    with database.connection() as connection:
        assert current_version(connection) == 6
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "notification_deliveries_new" not in tables

    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", REPO_MIGRATIONS)
    database.initialize()

    _assert_schema_current(database_path)
    with database.connection() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM notification_deliveries"
        ).fetchone()[0] == 1
