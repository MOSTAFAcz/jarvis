"""Tests for the disabled-by-default retention maintenance runner."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from jarvis.database.database import Database
from jarvis.maintenance import retention as retention_module
from jarvis.maintenance.retention import (
    GITHUB_EVENTS_RETENTION_DAYS,
    NOTIFICATIONS_RETENTION_DAYS,
    retention_enabled_from_env,
    run_retention,
)
from jarvis.notifications import NotificationEngine, NullAdapter

T0 = "2026-11-26T15:00:00.000+00:00"
OLD = "2025-01-01T00:00:00.000+00:00"
NEW = "2026-11-01T00:00:00.000+00:00"

REPO_ROOT = Path(__file__).resolve().parents[1]
RETENTION_LOGGER = "jarvis.maintenance.retention"


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def log_records():
    logger = logging.getLogger(RETENTION_LOGGER)
    handler = _ListHandler()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler.messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "jarvis.db")
    database.initialize()
    return database


def _rows(database: Database, table: str) -> list[dict[str, object]]:
    with database.connection() as connection:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def _seed_notification(database: Database, key: str, created_at: str, state: str) -> None:
    engine = NotificationEngine(database, adapters=[NullAdapter()])
    engine.notify(
        source="test",
        priority="P3",
        title=key,
        message=key,
        dedupe_key=key,
        now=created_at,
    )
    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET state = ? WHERE notification_id = "
            "(SELECT id FROM notification_events WHERE dedupe_key = ?)",
            (state, key),
        )
        connection.commit()


def _seed_github(
    database: Database,
    delivery_id: str,
    received_at: str,
    *,
    job_status: str | None = None,
    audit: bool = False,
    analysis: bool = False,
) -> None:
    locked_at = received_at if job_status == "running" else None
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (delivery_id, "issues", "opened", "owner/repo", None, "{}", received_at),
        )
        if job_status is not None:
            connection.execute(
                "INSERT INTO github_jobs "
                "(delivery_id, kind, status, run_after, locked_at, attempts, max_attempts, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, 3, ?, ?)",
                (delivery_id, "github.event", job_status, received_at, locked_at,
                 received_at, received_at),
            )
        if analysis:
            connection.execute(
                "INSERT INTO github_incident_analyses "
                "(delivery_id, event, repository, summary, severity, category, evidence_json, "
                "likely_cause, recommended_steps_json, confidence, requires_human_attention, "
                "model, context_sha256, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (delivery_id, "issues", "owner/repo", "summary", "high", "bug", "[]",
                 "cause", "[]", 0.9, 0, "model", "sha", received_at),
            )
        if audit:
            connection.execute(
                "INSERT INTO github_audit "
                "(delivery_id, event, action, outcome, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (delivery_id, "issues", "opened", "accepted", "kept", received_at),
            )
        connection.commit()


def _event_keys(database: Database) -> set[str]:
    return {str(row["dedupe_key"]) for row in _rows(database, "notification_events")}


def _spy_cleanups(monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, int]]) -> None:
    def github(database, *, older_than_days, now=None):
        calls.append(("github", older_than_days))
        return 3

    def notifications(database, *, older_than_days, now=None):
        calls.append(("notifications", older_than_days))
        return 2

    monkeypatch.setattr(retention_module, "retention_cleanup_github_events", github)
    monkeypatch.setattr(retention_module, "retention_cleanup_notifications", notifications)


def _run_main(environ: dict[str, str]) -> int:
    return retention_module.main([], environ=environ)


def test_disabled_flag_does_not_call_cleanup(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)
    db_path = tmp_path / "jarvis.db"

    code = _run_main(
        {"JARVIS_RETENTION_ENABLED": "false", "JARVIS_DB_PATH": str(db_path)},
    )

    assert code == 0
    assert calls == []
    assert not db_path.exists()


def test_enabled_flag_calls_both_cleanups(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    code = _run_main(
        {"JARVIS_RETENTION_ENABLED": "true", "JARVIS_DB_PATH": str(tmp_path / "jarvis.db")},
    )

    assert code == 0
    assert calls == [
        ("github", GITHUB_EVENTS_RETENTION_DAYS),
        ("notifications", NOTIFICATIONS_RETENTION_DAYS),
    ]


def test_missing_flag_is_disabled(monkeypatch, tmp_path: Path) -> None:
    assert retention_enabled_from_env({}) is False
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    code = _run_main({"JARVIS_DB_PATH": str(tmp_path / "jarvis.db")})

    assert code == 0
    assert calls == []


def test_invalid_flag_is_disabled(monkeypatch, tmp_path: Path) -> None:
    assert retention_enabled_from_env({"JARVIS_RETENTION_ENABLED": "maybe"}) is False
    assert retention_enabled_from_env({"JARVIS_RETENTION_ENABLED": "  "}) is False
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    code = _run_main(
        {"JARVIS_RETENTION_ENABLED": "maybe", "JARVIS_DB_PATH": str(tmp_path / "jarvis.db")},
    )

    assert code == 0
    assert calls == []


def test_invalid_base_config_aborts_without_cleanup(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    code = _run_main(
        {
            "JARVIS_RETENTION_ENABLED": "true",
            "JARVIS_DB_PATH": str(tmp_path / "jarvis.db"),
            "JARVIS_PORT": "not-a-port",
        },
    )

    assert code == 1
    assert calls == []


def test_missing_config_file_aborts_without_cleanup(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    code = _run_main(
        {
            "JARVIS_RETENTION_ENABLED": "true",
            "JARVIS_CONFIG": str(tmp_path / "does-not-exist.toml"),
        },
    )

    assert code == 1
    assert calls == []


def test_github_failure_logged_and_notifications_still_evaluated(
    monkeypatch, tmp_path: Path, log_records: list[str]
) -> None:
    database = _database(tmp_path)

    def github(database, *, older_than_days, now=None):
        raise RuntimeError("github cleanup failed")

    notif_calls: list[int] = []

    def notifications(database, *, older_than_days, now=None):
        notif_calls.append(older_than_days)
        return 4

    monkeypatch.setattr(retention_module, "retention_cleanup_github_events", github)
    monkeypatch.setattr(retention_module, "retention_cleanup_notifications", notifications)

    outcome = run_retention(database, enabled=True, now=T0)

    assert outcome.github_error == "RuntimeError"
    assert outcome.notifications_error is None
    assert outcome.notifications_deleted == 4
    assert notif_calls == [NOTIFICATIONS_RETENTION_DAYS]
    assert any("retention.github_cleanup.error" in message for message in log_records)


def test_notification_failure_is_logged(
    monkeypatch, tmp_path: Path, log_records: list[str]
) -> None:
    database = _database(tmp_path)

    def github(database, *, older_than_days, now=None):
        return 2

    def notifications(database, *, older_than_days, now=None):
        raise ValueError("notification cleanup failed")

    monkeypatch.setattr(retention_module, "retention_cleanup_github_events", github)
    monkeypatch.setattr(retention_module, "retention_cleanup_notifications", notifications)

    outcome = run_retention(database, enabled=True, now=T0)

    assert outcome.github_error is None
    assert outcome.github_events_deleted == 2
    assert outcome.notifications_error == "ValueError"
    assert any("retention.notifications_cleanup.error" in message for message in log_records)


def test_disabled_run_retention_never_calls_cleanup(monkeypatch, tmp_path: Path) -> None:
    database = _database(tmp_path)
    calls: list[tuple[str, int]] = []
    _spy_cleanups(monkeypatch, calls)

    outcome = run_retention(database, enabled=False, now=T0)

    assert outcome.enabled is False
    assert calls == []


def test_queued_and_processing_deliveries_are_preserved(tmp_path: Path) -> None:
    database = _database(tmp_path)
    _seed_notification(database, "n:queued", OLD, "queued")
    _seed_notification(database, "n:processing", OLD, "processing")
    _seed_notification(database, "n:sent", OLD, "sent")

    outcome = run_retention(database, enabled=True, now=T0)

    keys = _event_keys(database)
    assert "n:queued" in keys
    assert "n:processing" in keys
    assert "n:sent" not in keys
    assert outcome.notifications_deleted == 1


def test_in_progress_github_jobs_are_preserved(tmp_path: Path) -> None:
    database = _database(tmp_path)
    _seed_github(database, "gh-done", OLD, job_status="done")
    _seed_github(database, "gh-queued", OLD, job_status="queued")
    _seed_github(database, "gh-running", OLD, job_status="running")
    _seed_github(database, "gh-new", NEW)

    outcome = run_retention(database, enabled=True, now=T0)

    events = {str(row["delivery_id"]) for row in _rows(database, "github_events")}
    assert "gh-done" not in events
    assert {"gh-queued", "gh-running", "gh-new"} <= events
    assert outcome.github_events_deleted == 1


def test_audit_tables_are_preserved(tmp_path: Path) -> None:
    database = _database(tmp_path)
    _seed_github(database, "gh-done", OLD, job_status="done", audit=True, analysis=True)
    _seed_notification(database, "n:sent", OLD, "sent")
    github_audit_before = _rows(database, "github_audit")
    notification_audit_before = _rows(database, "notification_audit")
    assert github_audit_before
    assert notification_audit_before

    run_retention(database, enabled=True, now=T0)

    assert _rows(database, "github_audit") == github_audit_before
    assert _rows(database, "notification_audit") == notification_audit_before
    assert _rows(database, "github_incident_analyses") == []


def test_repeated_runs_are_idempotent(tmp_path: Path) -> None:
    database = _database(tmp_path)
    _seed_github(database, "gh-done", OLD, job_status="done")
    _seed_notification(database, "n:sent", OLD, "sent")

    first = run_retention(database, enabled=True, now=T0)
    second = run_retention(database, enabled=True, now=T0)

    assert first.github_events_deleted == 1
    assert first.notifications_deleted == 1
    assert second.github_events_deleted == 0
    assert second.notifications_deleted == 0
    assert second.ok
    with database.connection() as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    assert integrity == "ok"


def test_default_deployment_does_not_activate_scheduler_or_timer() -> None:
    deploy_script = (REPO_ROOT / "deploy/deploy.sh").read_text(encoding="utf-8")
    env_example = (REPO_ROOT / "deploy/jarvis.env.example").read_text(encoding="utf-8")
    timer_unit = (REPO_ROOT / "deploy/jarvis-maintenance.timer").read_text(encoding="utf-8")

    assert 'systemctl enable --now jarvis-maintenance' not in deploy_script
    assert 'systemctl enable jarvis-maintenance' not in deploy_script
    assert 'systemctl start jarvis-maintenance' not in deploy_script
    assert 'systemctl enable --now jarvis-maintenance.timer' not in deploy_script
    assert 'systemctl enable jarvis-maintenance.timer' not in deploy_script
    assert 'systemctl start jarvis-maintenance.timer' not in deploy_script
    assert "JARVIS_RETENTION_ENABLED=false" in env_example
    assert retention_enabled_from_env({}) is False
    assert "WantedBy=timers.target" in timer_unit
