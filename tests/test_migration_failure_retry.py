"""M6.1.8 failure/retry migration behavior tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate


def test_migrate_idempotent_on_already_current(tmp_path: Path) -> None:
    db_path = tmp_path / "db.sqlite"
    db = Database(db_path)
    db.initialize()
    con = db.connect()
    try:
        v1 = current_version(con)
        assert v1 == 4
        # run migrate again (should be no-op)
        migrate(con, Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations")
        assert current_version(con) == 4
    finally:
        con.close()


def test_migrate_failure_rolls_back_file_transaction_and_preserves_prior_state(
    tmp_path: Path,
) -> None:
    # Simulate: start from a DB at user_version 1 with only app_meta (like legacy state)
    db_path = tmp_path / "legacy.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','jarvis-phase-1')")
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()

    bad_dir = tmp_path / "migs"
    bad_dir.mkdir()
    # copy 002 and 003 (valid)
    import shutil

    repo_migs = Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
    shutil.copy2(repo_migs / "002_github.sql", bad_dir / "002_github.sql")
    shutil.copy2(repo_migs / "003_queue_lease.sql", bad_dir / "003_queue_lease.sql")
    (bad_dir / "004_bad.sql").write_text(
        "ALTER TABLE github_jobs ADD COLUMN will_fail_col TEXT;\n"
        "THIS IS NOT SQL;\n",
        encoding="utf-8",
    )

    con = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            migrate(con, bad_dir)
        assert current_version(con) == 3
        rows = con.execute("select name from sqlite_master where type='table'").fetchall()
        tables = {r[0] for r in rows}
        assert "github_jobs" in tables
        cols = {r[1] for r in con.execute("PRAGMA table_info(github_jobs)").fetchall()}
        assert "lease_expires_at" in cols
        assert "worker_id" in cols
        assert "will_fail_col" not in cols
        phase = con.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()
        assert phase is not None and str(phase[0]) == "3"
    finally:
        con.close()


def test_retry_after_fixing_failed_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','jarvis-phase-1')")
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()

    bad_dir = tmp_path / "migs"
    bad_dir.mkdir()
    import shutil

    repo_migs = Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
    shutil.copy2(repo_migs / "002_github.sql", bad_dir / "002_github.sql")
    shutil.copy2(repo_migs / "003_queue_lease.sql", bad_dir / "003_queue_lease.sql")
    bad_file = bad_dir / "004_bad.sql"
    bad_file.write_text("THIS IS NOT SQL;\n", encoding="utf-8")

    con = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            migrate(con, bad_dir)
        assert current_version(con) == 3
    finally:
        con.close()

    # fix migration files: remove bad file, add correct 004
    bad_file.unlink()
    shutil.copy2(repo_migs / "004_queue_indexes.sql", bad_dir / "004_queue_indexes.sql")
    con = sqlite3.connect(db_path)
    try:
        migrate(con, bad_dir)
        assert current_version(con) == 4
        phase = con.execute(
            "SELECT value FROM app_meta WHERE key='schema_phase'"
        ).fetchone()
        assert phase is not None and str(phase[0]) == "4"
    finally:
        con.close()

