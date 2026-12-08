"""Tests for database initialization and migration idempotency."""

import sqlite3
from pathlib import Path

import pytest

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate


def test_initialize_is_idempotent(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    assert settings.db_path.is_file()

    with database.connection() as connection:
        assert current_version(connection) == 9
        rows = {row["key"]: row["value"] for row in connection.execute(
            "SELECT key, value FROM app_meta"
        )}
        assert rows["initialized_by"] == "jarvis-phase-1"
        assert rows["schema_phase"] == "9"

    database.initialize()
    with database.connection() as connection:
        assert current_version(connection) == 9
        assert connection.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0] == 2


def test_queue_indexes_support_hot_queries(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    stamp = "2026-11-18T00:00:00+00:00"
    with database.connection() as connection:
        indexes = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert {
            "idx_github_jobs_claim",
            "idx_github_audit_delivery_outcome",
            "idx_github_audit_event_outcome",
            "idx_github_jobs_status_updated",
        } <= indexes

        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM github_jobs "
            "WHERE status = 'queued' AND run_after <= ? ORDER BY run_after, id LIMIT 1",
            (stamp,),
        ).fetchall()
        details = " ".join(str(row[3]) for row in plan)
        assert "idx_github_jobs_claim" in details


def test_migration_004_upgrades_existing_v3_database(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    stamp = "2026-11-18T00:00:00+00:00"
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("delivery-v3", "push", None, "owner/repo", None, "{}", stamp),
        )
        connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, attempts, max_attempts, "
            "created_at, updated_at) VALUES (?, ?, 'queued', ?, 0, 3, ?, ?)",
            ("delivery-v3", "github.event", stamp, stamp, stamp),
        )
        for index in (
            "idx_github_audit_delivery_outcome",
            "idx_github_audit_event_outcome",
            "idx_github_jobs_status_updated",
        ):
            connection.execute(f"DROP INDEX {index}")
        # simulate a real v3-era DB (no web monitoring tables existed yet)
        for table in ("web_audit", "web_findings", "web_checks", "web_monitor_state", "web_monitors"):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.execute("UPDATE app_meta SET value = '3' WHERE key = 'schema_phase'")
        connection.execute("PRAGMA user_version = 3")
        connection.commit()

    database.initialize()
    with database.connection() as connection:
        assert current_version(connection) == 9
        indexes = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert {
            "idx_github_audit_delivery_outcome",
            "idx_github_audit_event_outcome",
            "idx_github_jobs_status_updated",
        } <= indexes
        assert connection.execute("SELECT COUNT(*) FROM github_jobs").fetchone()[0] == 1
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()[0]
        assert phase == "9"


def test_connection_pragmas(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    with database.connection() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 30000


def test_check_health(settings: Settings) -> None:
    database = Database(settings.db_path)
    assert database.check_health() is False
    assert not settings.db_path.exists()
    database.initialize()
    assert database.check_health() is True


def test_migration_handles_semicolons_and_comments(tmp_path: Path) -> None:
    (tmp_path / "002_test.sql").write_text(
        "CREATE TABLE t (v TEXT);\nINSERT INTO t VALUES ('a;b'); -- note\n",
        encoding="utf-8",
    )
    connection = sqlite3.connect(tmp_path / "other.db")
    try:
        assert migrate(connection, tmp_path) == 2
        assert connection.execute("SELECT v FROM t").fetchone()[0] == "a;b"
    finally:
        connection.close()


def test_initialize_reports_directory_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    database = Database(blocker / "jarvis.db")
    with pytest.raises(RuntimeError, match="Cannot create database directory"):
        database.initialize()


def test_initialize_reports_database_failure(tmp_path: Path) -> None:
    database = Database(tmp_path)
    with pytest.raises(RuntimeError, match="Database initialization failed"):
        database.initialize()


def test_failed_migration_is_rolled_back(tmp_path: Path) -> None:
    (tmp_path / "002_bad.sql").write_text(
        "CREATE TABLE t (v TEXT);\nNOT VALID SQL;\n",
        encoding="utf-8",
    )
    connection = sqlite3.connect(tmp_path / "other.db")
    try:
        with pytest.raises(sqlite3.Error):
            migrate(connection, tmp_path)
        assert current_version(connection) == 0
        with pytest.raises(sqlite3.Error):
            connection.execute("SELECT 1 FROM t")
    finally:
        connection.close()


def test_github_schema_enforces_lease_state(settings: Settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    stamp = "2026-11-17T00:00:00+00:00"
    with database.connection() as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"github_events", "github_jobs", "github_audit"} <= tables
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(github_jobs)")
        }
        assert {"worker_id", "lease_expires_at"} <= columns

        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, repository, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("d1", "push", "owner/repo", "{}", stamp),
        )
        connection.execute(
            "INSERT INTO github_jobs "
            "(delivery_id, kind, status, run_after, locked_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("d1", "record", "queued", stamp, None, stamp, stamp),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO github_jobs "
                "(delivery_id, kind, status, run_after, locked_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("d1", "record", "running", stamp, None, stamp, stamp),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO github_jobs "
                "(delivery_id, kind, status, run_after, locked_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("d1", "record", "queued", stamp, stamp, stamp, stamp),
            )
