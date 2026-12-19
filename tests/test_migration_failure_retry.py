"""M6.1.8 failure/retry migration behavior tests."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate


def _create_phase_six_notifications_db(path: Path) -> Path:
    stamp = "2026-01-01T00:00:00.000+00:00"
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA user_version = 6")
        connection.execute(
            "CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO app_meta (key, value) VALUES ('schema_phase', '6')"
        )
        connection.execute(
            "CREATE TABLE notification_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, "
            "priority TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, "
            "source_key TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE, "
            "state TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE notification_deliveries ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, notification_id INTEGER NOT NULL, "
            "adapter TEXT NOT NULL, recipient TEXT NOT NULL, state TEXT NOT NULL, "
            "attempts INTEGER NOT NULL, max_attempts INTEGER NOT NULL, "
            "run_after TEXT NOT NULL, lease_until TEXT, worker_id TEXT, "
            "claim_token TEXT, last_error TEXT, message_id TEXT, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO notification_events "
            "(id, source, priority, title, message, source_key, dedupe_key, state, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "test", "P2", "title", "message", "source", "dedupe", "sent", stamp, stamp),
        )
        connection.execute(
            "INSERT INTO notification_deliveries "
            "(id, notification_id, adapter, recipient, state, attempts, max_attempts, "
            "run_after, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, 1, "discord", "channel", "sent", 1, 3, stamp, stamp, stamp),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def test_migrate_idempotent_on_already_current(tmp_path: Path) -> None:
    db_path = tmp_path / "db.sqlite"
    db = Database(db_path)
    db.initialize()
    con = db.connect()
    try:
        v1 = current_version(con)
        assert v1 == 13
        # run migrate again (should be no-op)
        migrate(con, Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations")
        assert current_version(con) == 13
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


def test_migration_007_mid_failure_rolls_back_destructive_rebuild(tmp_path: Path) -> None:
    db_path = _create_phase_six_notifications_db(tmp_path / "notifications.sqlite")
    bad_dir = tmp_path / "migs"
    bad_dir.mkdir()
    repo_migs = Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
    shutil.copy2(repo_migs / "007_discord_hardening.sql", bad_dir / "007_discord_hardening.sql")

    con = sqlite3.connect(db_path)

    def deny_destroy_delivery(
        action: int, arg1: str | None, arg2: str | None, database_name: str, trigger: str
    ) -> int:
        if action == sqlite3.SQLITE_DROP_TABLE and arg1 == "notification_deliveries":
            raise sqlite3.DatabaseError("simulated mid-migration failure")
        return sqlite3.SQLITE_OK

    con.set_authorizer(deny_destroy_delivery)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            migrate(con, bad_dir)
    finally:
        con.set_authorizer(None)
        con.rollback()
        con.close()

    con = sqlite3.connect(db_path)
    try:
        assert current_version(con) == 6
        phase = con.execute(
            "SELECT value FROM app_meta WHERE key='schema_phase'"
        ).fetchone()
        assert phase is not None and str(phase[0]) == "6"
        tables = {
            str(row[0])
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "notification_deliveries" in tables
        assert "notification_deliveries_new" not in tables
        events = con.execute("SELECT COUNT(*) FROM notification_events").fetchone()[0]
        deliveries = con.execute(
            "SELECT COUNT(*), MIN(state), MIN(notification_id) FROM notification_deliveries"
        ).fetchone()
        assert events == 1
        assert deliveries is not None
        assert int(deliveries[0]) == 1
        assert deliveries[1] == "sent"
        assert int(deliveries[2]) == 1
    finally:
        con.close()


def test_full_migration_chain_keeps_user_version_and_schema_phase_consistent(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jarvis.sqlite"
    database = Database(db_path)
    database.initialize()
    con = database.connect()
    try:
        assert current_version(con) == 13
        phase = con.execute(
            "SELECT value FROM app_meta WHERE key='schema_phase'"
        ).fetchone()
        assert phase is not None
        assert str(phase[0]) == "13"
    finally:
        con.close()


def test_migrate_idempotent_create_index_if_not_exists(tmp_path: Path) -> None:
    # Reproduce idempotent re-run with CREATE INDEX IF NOT EXISTS (index already exists).
    db_path = tmp_path / "db.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','x')")
        con.execute("PRAGMA user_version = 1")
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, col TEXT)")
        con.commit()
    finally:
        con.close()

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "002_add_index.sql").write_text(
        "CREATE INDEX IF NOT EXISTS idx_t_col ON t(col);\n"
        "UPDATE app_meta SET value = '2' WHERE key = 'schema_phase';\n",
        encoding="utf-8",
    )

    con = sqlite3.connect(db_path)
    try:
        migrate(con, mig_dir)
        assert current_version(con) == 2
        # idempotent re-run: index already exists, must not raise
        migrate(con, mig_dir)
        assert current_version(con) == 2
    finally:
        con.close()


def test_migrate_create_table_without_if_not_exists_rolls_back(tmp_path: Path) -> None:
    # Reproduce: CREATE TABLE without IF NOT EXISTS on existing table → rollback.
    db_path = tmp_path / "db.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','x')")
        con.execute("PRAGMA user_version = 1")
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY)")
        con.commit()
    finally:
        con.close()

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "002_dup_table.sql").write_text(
        "CREATE TABLE t(id INTEGER PRIMARY KEY);\n"
        "UPDATE app_meta SET value = '2' WHERE key = 'schema_phase';\n",
        encoding="utf-8",
    )

    con = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            migrate(con, mig_dir)
        assert current_version(con) == 1
        # rollback preserved prior state
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "t" in tables
    finally:
        con.close()


def test_migrate_create_index_without_if_not_exists_rolls_back(tmp_path: Path) -> None:
    # Reproduce: CREATE INDEX without IF NOT EXISTS on existing index → rollback.
    db_path = tmp_path / "db.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','x')")
        con.execute("PRAGMA user_version = 1")
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, col TEXT)")
        con.execute("CREATE INDEX idx_t_col ON t(col)")
        con.commit()
    finally:
        con.close()

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "002_dup_index.sql").write_text(
        "CREATE INDEX idx_t_col ON t(col);\n"
        "UPDATE app_meta SET value = '2' WHERE key = 'schema_phase';\n",
        encoding="utf-8",
    )

    con = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            migrate(con, mig_dir)
        assert current_version(con) == 1
    finally:
        con.close()


def test_migrate_alter_table_add_column_duplicate_is_idempotent(tmp_path: Path) -> None:
    # Reproduce: ALTER TABLE ADD COLUMN where column already exists → idempotent (caught).
    db_path = tmp_path / "db.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO app_meta(key,value) VALUES('initialized_by','x')")
        con.execute("PRAGMA user_version = 1")
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, col TEXT)")
        con.commit()
    finally:
        con.close()

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "002_add_col.sql").write_text(
        "ALTER TABLE t ADD COLUMN col TEXT;\n"
        "UPDATE app_meta SET value = '2' WHERE key = 'schema_phase';\n",
        encoding="utf-8",
    )

    con = sqlite3.connect(db_path)
    try:
        migrate(con, mig_dir)
        assert current_version(con) == 2
        # idempotent re-run: column already exists, must not raise
        migrate(con, mig_dir)
        assert current_version(con) == 2
    finally:
        con.close()


def test_upgrade_schema_10_to_13(tmp_path: Path) -> None:
    # Reproduce: upgrade from schema 10 to schema 13 (Pi pre-deploy state).
    # Build schema 10 using real migrations 001-010, then upgrade to 13.
    db_path = tmp_path / "db.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.execute("PRAGMA user_version = 0")
        con.commit()
    finally:
        con.close()

    repo_migs = Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"
    v10_dir = tmp_path / "migs_v10"
    v10_dir.mkdir()
    for f in sorted(repo_migs.glob("*.sql")):
        n = int(f.name.split("_", 1)[0])
        if n <= 10:
            shutil.copy2(f, v10_dir / f.name)

    con = sqlite3.connect(db_path)
    try:
        migrate(con, v10_dir)
        assert current_version(con) == 10
        phase = con.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "10"
    finally:
        con.close()

    # Upgrade to 13 using full migration set
    con = sqlite3.connect(db_path)
    try:
        migrate(con, repo_migs)
        assert current_version(con) == 13
        phase = con.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "13"
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "ai_recurring_patterns" in tables
        assert "ai_trend_snapshots" in tables
        assert "ai_recommendations" in tables
        assert "infra_targets" in tables
        assert "infra_checks" in tables
    finally:
        con.close()

