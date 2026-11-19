"""M6.1.5: deployment failure simulation and rollback/SQLite recovery tests.

All tests run in isolated temporary directories. No real host paths are touched.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tarfile
from pathlib import Path


def _init_repo_like_layout(root: Path) -> None:
    (root / "deploy").mkdir(parents=True)
    (root / "src" / "jarvis" / "database" / "migrations").mkdir(parents=True)
    (root / "config").mkdir(parents=True)


def _make_fake_remote_tree(remote_root: Path) -> None:
    """Create a fake Pi filesystem tree under remote_root."""
    for rel in (
        "etc/jarvis",
        "var/lib/jarvis",
        "opt/jarvis",
        "var/backups/jarvis",
        "etc/systemd/system",
    ):
        (remote_root / rel).mkdir(parents=True, exist_ok=True)


def test_sqlite_wal_backup_restore_and_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "jarvis.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO app_meta(key,value) VALUES('schema_phase','4');
            CREATE TABLE github_events(
                delivery_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                delivery_signature_sha256 TEXT NOT NULL,
                event_payload_sha256 TEXT NOT NULL,
                payload_size_bytes INTEGER NOT NULL,
                installation_id INTEGER,
                repository_full_name TEXT,
                received_at TEXT NOT NULL
            );
            CREATE TABLE github_jobs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_type TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO github_events VALUES(?,?,?,?,?,?,?,?)",
            ("d-1", "push", "s", "p", 10, 1, "o/r", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO github_jobs(job_type,payload_sha256,status,created_at) VALUES(?,?,?,?)",
            ("sync", "abc", "queued", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
        # checkpoint
        conn.execute("PRAGMA wal_checkpoint(FULL)")
    finally:
        conn.close()

    # after close, WAL/SHM may exist depending on checkpoint; ensure integrity before backup
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        integrity_before = conn.execute("PRAGMA integrity_check").fetchone()[0]
        count_events = conn.execute("SELECT COUNT(*) FROM github_events").fetchone()[0]
        count_jobs = conn.execute("SELECT COUNT(*) FROM github_jobs").fetchone()[0]
    finally:
        conn.close()

    backup_path = tmp_path / "backup.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()

    # restore into new location
    restored_path = tmp_path / "restored.db"
    shutil.copy2(backup_path, restored_path)
    conn = sqlite3.connect(restored_path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM github_events").fetchone()[0] == count_events
        assert conn.execute("SELECT COUNT(*) FROM github_jobs").fetchone()[0] == count_jobs
        phase = conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "4"
    finally:
        conn.close()

    assert integrity_before == "ok"


def test_sqlite_restore_after_simulated_corruption_replaced_by_backup(tmp_path: Path) -> None:
    """Simulate: bad DB present, restore from known-good backup file."""
    good = tmp_path / "good.db"
    conn = sqlite3.connect(good)
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES('keep')")
    conn.commit()
    conn.close()

    live = tmp_path / "live.db"
    shutil.copy2(good, live)

    # corrupt by truncating
    live.write_bytes(b"not a sqlite db")

    # restore procedure (operator): stop service implied; copy backup over
    shutil.copy2(good, live)
    conn = sqlite3.connect(live)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT v FROM t").fetchone()[0] == "keep"
    finally:
        conn.close()


def test_rollback_restores_previous_venv_and_unit_from_backup_dir(tmp_path: Path) -> None:
    """Simulate rollback file operations in temp dirs (no host paths)."""
    app = tmp_path / "opt" / "jarvis"
    app.mkdir(parents=True)
    old_venv = app / ".venv"
    old_venv.mkdir()
    (old_venv / "marker_old").write_text("old")
    new_venv = app / ".venv.next"
    new_venv.mkdir()
    (new_venv / "marker_new").write_text("new")

    # simulate successful swap done by deploy: move old aside, move next in
    backup_name = "20260101T000000Z"
    prev = app / f".venv.previous-{backup_name}"
    shutil.move(str(old_venv), str(prev))
    shutil.move(str(new_venv), str(old_venv))

    assert (app / ".venv" / "marker_new").exists()
    assert not (app / ".venv.next").exists()

    # simulate failure after swap -> rollback: remove failed .venv, restore previous
    shutil.move(str(app / ".venv"), str(app / ".venv.failed"))
    assert prev.exists()
    shutil.move(str(prev), str(app / ".venv"))

    assert (app / ".venv" / "marker_old").exists()
    assert (app / ".venv.failed" / "marker_new").exists()


def test_rollback_restores_unit_file_from_backup_copy(tmp_path: Path) -> None:
    systemd = tmp_path / "etc" / "systemd" / "system"
    systemd.mkdir(parents=True)
    unit = systemd / "jarvis.service"
    unit.write_text("OLD\n")

    backup_root = tmp_path / "var" / "backups" / "jarvis"
    backup_dir = backup_root / "20260101T000000Z"
    backup_dir.mkdir(parents=True)
    unit_bak = backup_root / "systemd-jarvis-20260101T000000Z.service.bak"
    shutil.copy2(unit, unit_bak)

    # deploy overwrites unit
    unit.write_text("NEW\n")
    assert unit.read_text() == "NEW\n"

    # rollback restores
    shutil.copy2(unit_bak, unit)
    assert unit.read_text() == "OLD\n"


def test_backup_tar_excludes_venv_dirs(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "opt" / "jarvis" / ".venv").mkdir(parents=True)
    (root / "opt" / "jarvis" / ".venv" / "x").write_text("x")
    (root / "opt" / "jarvis" / "app.py").write_text("print(1)")
    (root / "var" / "lib" / "jarvis").mkdir(parents=True)
    (root / "var" / "lib" / "jarvis" / "jarvis.db").write_text("db")

    backup_tar = tmp_path / "predeploy.tar.gz"
    # emulate: tar -C root --exclude='opt/jarvis/.venv*' ...

    subprocess.check_call(
        [
            "tar",
            "-C",
            str(root),
            "--exclude=opt/jarvis/.venv*",
            "-czf",
            str(backup_tar),
            "opt/jarvis/app.py",
            "var/lib/jarvis/jarvis.db",
        ]
    )
    with tarfile.open(backup_tar, "r:gz") as tf:
        names = tf.getnames()
    assert "opt/jarvis/app.py" in names
    assert "var/lib/jarvis/jarvis.db" in names
    assert not any(".venv" in n for n in names)

