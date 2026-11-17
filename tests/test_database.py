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
        assert current_version(connection) == 1
        rows = connection.execute("SELECT key, value FROM app_meta").fetchall()
        assert len(rows) == 1
        assert rows[0]["value"] == "jarvis-phase-1"

    database.initialize()
    with database.connection() as connection:
        assert current_version(connection) == 1
        assert connection.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0] == 1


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
