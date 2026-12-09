"""M6.1.8: app can open migrated legacy DB with GitHub disabled."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from jarvis.database.database import Database
from jarvis.main import create_app


def _create_legacy_backup(path: Path) -> Path:
    """Create a minimal schema-1 database without host-specific fixtures."""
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


def test_app_health_status_after_legacy_upgrade(tmp_path: Path) -> None:
    legacy_backup = tmp_path / "legacy.db"
    _create_legacy_backup(legacy_backup)
    dst = tmp_path / "migrated.db"
    src = sqlite3.connect(legacy_backup)
    dst_conn = sqlite3.connect(dst)
    try:
        src.backup(dst_conn)
    finally:
        src.close()
        dst_conn.close()

    db = Database(dst)
    db.initialize()
    # ensure migrated
    con = db.connect()
    try:
        assert int(con.execute("PRAGMA user_version").fetchone()[0]) == 10
    finally:
        con.close()

    from jarvis.core.config import Settings

    settings = Settings(
        app_name="jarvis",
        host="127.0.0.1",
        port=8000,
        log_level="INFO",
        db_path=dst,
        github_enabled=False,
        github_worker_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        r2 = client.get("/status")
        assert r2.status_code == 200
        body = r2.json()
        assert body["database"] == "ok"
        assert body["status"] == "ok"

