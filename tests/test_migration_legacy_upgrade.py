"""M6.1.8: legacy Phase 1 DB upgrade validation tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from jarvis.database.database import Database
from jarvis.database.migrator import current_version


def _create_legacy_backup(path: Path) -> Path:
    """Create a minimal phase-1 database without host-specific fixtures."""
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO app_meta (key, value) VALUES ('initialized_by', 'jarvis-phase-1')"
        )
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
    finally:
        connection.close()
    return path


def _copy_legacy_db(tmp_path: Path) -> Path:
    legacy_backup = _create_legacy_backup(tmp_path / "legacy_source.db")
    dst = tmp_path / "legacy_copy.db"
    src = sqlite3.connect(legacy_backup)
    dst_conn = sqlite3.connect(dst)
    try:
        src.backup(dst_conn)
    finally:
        src.close()
        dst_conn.close()
    return dst


def test_legacy_backup_has_expected_starting_state(tmp_path: Path) -> None:
    legacy_backup = _create_legacy_backup(tmp_path / "legacy_source.db")
    con = sqlite3.connect(legacy_backup)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert int(con.execute("PRAGMA user_version").fetchone()[0]) == 1
        tables = {
            r[0]
            for r in con.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
            ).fetchall()
        }
        assert tables == {"app_meta"}
        app_meta = dict(con.execute("select key,value from app_meta").fetchall())
        assert app_meta.get("initialized_by") == "jarvis-phase-1"
        assert "schema_phase" not in app_meta
    finally:
        con.close()


def test_upgrade_legacy_db_to_phase2_schema(tmp_path: Path) -> None:
    db_path = _copy_legacy_db(tmp_path)
    db = Database(db_path)
    db.initialize()
    con = db.connect()
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert current_version(con) == 10
        phase = con.execute(
            "SELECT value FROM app_meta WHERE key='schema_phase'"
        ).fetchone()
        assert phase is not None
        assert str(phase[0]) == "10"
        app_meta = dict(con.execute("select key,value from app_meta").fetchall())
        assert app_meta.get("initialized_by") == "jarvis-phase-1"
        tables = {
            r[0]
            for r in con.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
            ).fetchall()
        }
        for name in (
            "app_meta",
            "github_events",
            "github_jobs",
            "github_audit",
            "notification_events",
            "notification_deliveries",
            "notification_audit",
        ):
            assert name in tables
        indexes = {
            r[0]
            for r in con.execute(
                "select name from sqlite_master where type='index' and name is not null"
            ).fetchall()
        }
        expected_indexes = {
            "idx_github_events_received",
            "idx_github_events_event_repo",
            "idx_github_jobs_claim",
            "idx_github_jobs_delivery",
            "idx_github_audit_created",
            "idx_github_jobs_lease",
            "idx_github_jobs_worker",
            "idx_github_audit_delivery_outcome",
            "idx_github_audit_event_outcome",
            "idx_github_jobs_status_updated",
        }
        assert expected_indexes <= indexes
    finally:
        con.close()

