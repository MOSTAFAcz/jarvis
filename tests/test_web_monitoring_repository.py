from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from jarvis.database.database import Database
from jarvis.database.migrator import current_version
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.models import WebCheck, WebFinding, WebMonitor, WebMonitorState


def _monitor(name: str = "Example", **overrides: object) -> WebMonitor:
    base = WebMonitor(
        id=None,
        name=name,
        url="https://example.com/health",
        enabled=True,
        mode="availability",
        selector=None,
        interval_seconds=60,
        timeout_seconds=10.0,
        expected_status_min=200,
        expected_status_max=299,
        max_bytes=262144,
        max_redirects=3,
        headers_json="{}",
        content_hash_algo="sha256",
        next_run_at="2026-12-08T00:00:00+00:00",
        last_status="unknown",
        created_at="2026-12-08T00:00:00+00:00",
        updated_at="2026-12-08T00:00:00+00:00",
    )
    return replace(base, **overrides)


def test_migration_007_to_008_preserves_data(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    stamp = "2026-12-08T00:00:00+00:00"
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events (delivery_id,event,action,repository,installation_id,payload,received_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("d1", "push", None, "owner/repo", "1", "{}", stamp),
        )
        for table in (
            "web_monitors",
            "web_monitor_state",
            "web_checks",
            "web_findings",
            "web_audit",
        ):
            connection.execute(f"DROP TABLE {table}")
        for idx in (
            "idx_web_monitors_due",
            "idx_web_checks_monitor_started",
            "idx_web_findings_monitor_created",
            "idx_web_findings_dedupe",
            "idx_web_audit_monitor_created",
        ):
            connection.execute(f"DROP INDEX IF EXISTS {idx}")
        connection.execute("UPDATE app_meta SET value='7' WHERE key='schema_phase'")
        connection.execute("PRAGMA user_version = 7")
        connection.commit()

    database.initialize()
    with database.connection() as connection:
        assert current_version(connection) == 8
        assert connection.execute("SELECT COUNT(*) FROM github_events").fetchone()[0] == 1
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "web_monitors",
            "web_monitor_state",
            "web_checks",
            "web_findings",
            "web_audit",
        } <= tables


def test_web_schema_constraints_and_fk(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    with database.connection() as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO web_monitors (name,url,enabled,mode,selector,interval_seconds,timeout_seconds,"
                "expected_status_min,expected_status_max,max_bytes,max_redirects,headers_json,content_hash_algo,"
                "next_run_at,last_status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "x",
                    "https://e.com",
                    1,
                    "bad",
                    None,
                    60,
                    10.0,
                    200,
                    299,
                    1,
                    0,
                    "{}",
                    "sha256",
                    "t",
                    "unknown",
                    "t",
                    "t",
                ),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO web_checks (monitor_id,started_at,finished_at,result,http_status,latency_ms,final_url,"
                "content_hash,content_length,error_kind,error_detail,response_fingerprint,worker_id,attempt) "
                "VALUES (1,'t','t','ok',200,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1)"
            )


def test_repository_crud_and_reads(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    created = repo.create_monitor(database, _monitor())
    assert created.id is not None
    loaded = repo.load_monitor(database, created.id)
    assert loaded is not None and loaded.name == "Example"
    items, total = repo.list_monitors(database)
    assert total == 1 and items[0].id == created.id

    check = repo.save_check(
        database,
        WebCheck(
            None,
            created.id,
            "2026-12-08T00:00:00+00:00",
            "2026-12-08T00:00:01+00:00",
            "ok",
            200,
            100,
            "https://example.com/health",
            "abc",
            10,
            None,
            None,
            "fp",
            "w1",
            1,
        ),
    )
    assert check.id is not None
    checks, count = repo.list_checks(database, monitor_id=created.id)
    assert count == 1 and checks[0].id == check.id

    state = repo.upsert_monitor_state(
        database,
        WebMonitorState(
            created.id,
            check.finished_at,
            check.finished_at,
            None,
            0,
            1,
            200,
            100,
            None,
            "abc",
            None,
            None,
            "excerpt",
            check.finished_at,
        ),
    )
    assert state.monitor_id == created.id
    loaded_state = repo.load_monitor_state(database, created.id)
    assert loaded_state is not None and loaded_state.consecutive_successes == 1

    finding = repo.save_finding(
        database,
        WebFinding(
            None,
            created.id,
            check.id,
            "content_changed",
            "P2",
            "changed",
            "{}",
            "web:1:content:abc",
            check.finished_at,
            None,
        ),
    )
    findings, fcount = repo.list_findings(database, monitor_id=created.id)
    assert fcount == 1 and findings[0].id == finding.id
    repo.mark_finding_notified(database, finding.id, now="2026-12-08T00:05:00+00:00")
    findings, _ = repo.list_findings(database, monitor_id=created.id)
    assert findings[0].notified_at == "2026-12-08T00:05:00.000+00:00"


def test_due_monitor_selection_and_claim(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    due = repo.create_monitor(database, _monitor("due", next_run_at="2026-12-08T00:00:00+00:00"))
    repo.create_monitor(
        database,
        _monitor("later", url="https://example.com/later", next_run_at="2026-12-08T01:00:00+00:00"),
    )
    repo.create_monitor(
        database,
        _monitor(
            "disabled",
            url="https://example.com/disabled",
            enabled=False,
            next_run_at="2026-12-08T00:00:00+00:00",
        ),
    )

    due_list = repo.list_due_monitors(database, now="2026-12-08T00:10:00+00:00")
    assert [m.id for m in due_list] == [due.id]

    claimed = repo.claim_due_monitor(
        database, now="2026-12-08T00:10:00+00:00", worker_id="w1", lease_seconds=60
    )
    assert claimed is not None and claimed.id == due.id
    assert claimed.next_run_at > "2026-12-08T00:10:00+00:00"
    assert (
        repo.claim_due_monitor(
            database, now="2026-12-08T00:10:30+00:00", worker_id="w2", lease_seconds=60
        )
        is None
    )


def test_concurrent_claims_only_one_winner(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    repo.create_monitor(database, _monitor())

    def claim(name: str):
        return repo.claim_due_monitor(
            database, now="2026-12-08T00:10:00+00:00", worker_id=name, lease_seconds=60
        )

    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(claim, ["w1", "w2"]))
    assert len([r for r in results if r is not None]) == 1
    assert len([r for r in results if r is None]) == 1


def test_failed_transaction_rolls_back(settings) -> None:
    database = Database(settings.db_path)
    database.initialize()
    before, _ = repo.list_monitors(database)
    with pytest.raises(sqlite3.IntegrityError):
        with database.connection() as connection:
            connection.execute("BEGIN")
            connection.execute(
                "INSERT INTO web_monitors (name,url,enabled,mode,selector,interval_seconds,timeout_seconds,"
                "expected_status_min,expected_status_max,max_bytes,max_redirects,headers_json,content_hash_algo,"
                "next_run_at,last_status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "x",
                    "https://rollback.example",
                    1,
                    "availability",
                    None,
                    60,
                    10.0,
                    200,
                    299,
                    1,
                    0,
                    "{}",
                    "sha256",
                    "t",
                    "unknown",
                    "t",
                    "t",
                ),
            )
            connection.execute(
                "INSERT INTO web_monitors (name,url,enabled,mode,selector,interval_seconds,timeout_seconds,"
                "expected_status_min,expected_status_max,max_bytes,max_redirects,headers_json,content_hash_algo,"
                "next_run_at,last_status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "x",
                    "https://rollback.example",
                    1,
                    "availability",
                    None,
                    60,
                    10.0,
                    200,
                    299,
                    1,
                    0,
                    "{}",
                    "sha256",
                    "t",
                    "unknown",
                    "t",
                    "t",
                ),
            )
            connection.commit()
    after, _ = repo.list_monitors(database)
    assert len(after) == len(before)
