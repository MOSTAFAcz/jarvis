"""M6.1.8: app can open migrated legacy DB with GitHub disabled."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from jarvis.database.database import Database
from jarvis.main import create_app

LEGACY_BACKUP = Path(
    "/home/chlup/jarvis-backups/jarvis-m6-pi-copy-20261119T185036Z/jarvis.db.backup"
)


def test_app_health_status_after_legacy_upgrade(tmp_path: Path) -> None:
    dst = tmp_path / "legacy.db"
    src = sqlite3.connect(LEGACY_BACKUP)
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
        assert int(con.execute("PRAGMA user_version").fetchone()[0]) == 7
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

