from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from jarvis.database.database import Database
from jarvis.infra_monitoring import repository as repo
from jarvis.infra_monitoring.models import InfraCheck, InfraFinding, InfraTarget, InfraTargetState
from jarvis.infra_monitoring.thresholds import HostThresholds

NOW = "2026-12-08T00:00:00.000+00:00"


def _stamp(offset_seconds: int = 0) -> str:
    base = datetime(2026, 12, 8, tzinfo=UTC)
    return (base + timedelta(seconds=offset_seconds)).isoformat(timespec="milliseconds")


def _target(name: str = "gateway", **overrides: object) -> InfraTarget:
    base = InfraTarget(
        id=None,
        name=name,
        kind="tcp",
        address="192.168.1.1",
        port=80,
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5.0,
        failure_threshold=2,
        thresholds_json="{}",
        next_run_at=NOW,
        last_status="unknown",
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(base, **overrides)


def _state(target_id: int, **overrides: object) -> InfraTargetState:
    base = InfraTargetState(
        target_id=target_id,
        last_check_at=None,
        last_success_at=None,
        last_failure_at=None,
        consecutive_failures=0,
        consecutive_degraded=0,
        consecutive_successes=0,
        last_result=None,
        last_metrics_json=None,
        updated_at=NOW,
    )
    return replace(base, **overrides)


@pytest.fixture
def database(settings) -> Database:
    db = Database(settings.db_path)
    db.initialize()
    return db


def test_migration_010_to_012_preserves_existing_data(database: Database) -> None:
    stamp = NOW
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events (delivery_id,event,action,repository,installation_id,payload,received_at) "  # noqa: E501
            "VALUES (?,?,?,?,?,?,?)",
            ("d1", "push", None, "owner/repo", "1", "{}", stamp),
        )
        for table in (
            "infra_targets",
            "infra_target_state",
            "infra_checks",
            "infra_findings",
            "infra_audit",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 10")
        connection.execute("UPDATE app_meta SET value = '10' WHERE key = 'schema_phase'")
        connection.commit()

    database.initialize()

    with database.connection() as connection:
        from jarvis.database.migrator import current_version
        assert current_version(connection) == 12
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()[0]
        assert phase == "12"
        assert connection.execute("SELECT COUNT(*) FROM github_events").fetchone()[0] == 1
        collect = repo.infra_counts(database)
        assert collect["targets"] == 0
    assert repo.infra_schema_ready(database) is True


def test_create_and_find_target_roundtrip(database: Database) -> None:
    created = repo.create_target(database, _target())
    assert created.id is not None
    assert created.lease_until is None
    assert repo.find_target(database, kind="tcp", address="192.168.1.1", port=80) == created
    assert repo.load_target(database, created.id) == created
    assert repo.load_target_state(database, created.id) is not None


def test_ensure_target_is_idempotent_by_identity(database: Database) -> None:
    first = repo.ensure_target(database, _target())
    second = repo.ensure_target(database, _target(name="renamed"))
    assert first.id == second.id
    targets, total = repo.list_targets(database)
    assert total == 1
    assert targets[0].name == "gateway"


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "http"},
        {"name": ""},
        {"name": "x" * 101},
        {"address": "169.254.169.254"},
        {"address": "metadata.google.internal"},
        {"kind": "tcp", "port": None},
        {"kind": "tcp", "port": 0},
        {"kind": "host", "port": 80},
        {"interval_seconds": 10},
        {"timeout_seconds": 0},
        {"failure_threshold": 0},
        {"thresholds_json": "[]"},
        {"thresholds_json": "{"},
        {"last_status": "broken"},
    ],
)
def test_create_target_validates_input(
    database: Database, overrides: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        repo.create_target(database, _target(**overrides))


def test_host_target_accepts_threshold_json(database: Database) -> None:
    target = repo.create_target(
        database,
        _target(kind="host", address="local", port=None, thresholds_json=HostThresholds(cpu_percent=70).to_json()), # noqa: E501
    )
    assert target.kind == "host"
    assert HostThresholds.from_json(target.thresholds_json).cpu_percent == 70


def test_claim_lease_renew_release_and_recover(database: Database) -> None:
    target = repo.create_target(database, _target())
    assert target.id is not None
    claimed = repo.claim_due_target(database, worker_id="w1", lease_seconds=60, now=NOW)
    assert claimed is not None and claimed.lease_owner == "w1"
    assert repo.claim_due_target(database, worker_id="w2", lease_seconds=60, now=NOW) is None
    assert repo.target_lease_owned(database, target_id=target.id, worker_id="w1", now=NOW)
    assert not repo.target_lease_owned(database, target_id=target.id, worker_id="w2", now=NOW)
    assert repo.renew_target_lease(
        database, target_id=target.id, worker_id="w1", lease_seconds=60, now=NOW
    )
    assert not repo.renew_target_lease(
        database, target_id=target.id, worker_id="w2", lease_seconds=60, now=NOW
    )
    released = repo.release_target_claim(
        database, target_id=target.id, next_run_at=_stamp(60), now=NOW, last_status="up"
    )
    assert released is not None
    assert released.lease_owner is None and released.last_status == "up"

    repo.claim_due_target(database, worker_id="w1", lease_seconds=60, now=_stamp(60))
    recovered = repo.recover_expired_target_leases(database, now=_stamp(180))
    assert recovered == 1
    loaded = repo.load_target(database, target.id)
    assert loaded is not None and loaded.lease_owner is None and loaded.lease_until is None
    with database.connection() as connection:
        outcomes = [
            row[0]
            for row in connection.execute(
                "SELECT outcome FROM infra_audit ORDER BY id"
            ).fetchall()
        ]
    assert outcomes.count("claimed") == 2
    assert outcomes.count("lease_recovered") == 1


def test_state_check_and_finding_roundtrip(database: Database) -> None:
    target = repo.create_target(database, _target())
    assert target.id is not None
    state = repo.upsert_target_state(
        database,
        _state(
            target.id,
            last_check_at=NOW,
            last_result="failed",
            consecutive_failures=1,
            last_metrics_json='{"latency_ms": 12}',
        ),
    )
    assert state.consecutive_failures == 1
    check = repo.save_check(
        database,
        InfraCheck(
            id=None,
            target_id=target.id,
            started_at=NOW,
            finished_at=NOW,
            result="failed",
            latency_ms=12,
            error_kind="connection_refused",
            error_detail="token=secret refused",
            metrics_json="{}",
            worker_id="w1",
            attempt=1,
        ),
    )
    assert check.id is not None
    assert check.error_detail is not None
    assert "secret" not in check.error_detail

    finding = repo.save_finding(
        database,
        InfraFinding(
            id=None,
            target_id=target.id,
            check_id=check.id,
            kind="outage",
            severity_hint="P1",
            summary="gateway is down",
            details_json="{}",
            dedupe_key="infra:1:outage:1",
            created_at=NOW,
            notified_at=None,
        ),
    )
    assert finding.id is not None
    assert repo.load_finding_by_dedupe(
        database, target_id=target.id, dedupe_key="infra:1:outage:1"
    ) == finding
    repo.mark_finding_notified(database, finding.id, now=_stamp(30))
    reloaded = repo.load_finding_by_dedupe(
        database, target_id=target.id, dedupe_key="infra:1:outage:1"
    )
    assert reloaded is not None and reloaded.notified_at is not None

    checks, check_total = repo.list_checks(database, target_id=target.id, result="failed")
    assert check_total == 1 and checks[0].id == check.id
    findings, finding_total = repo.list_findings(database, target_id=target.id, kind="outage")
    assert finding_total == 1 and findings[0].id == finding.id

    counts = repo.infra_counts(database)
    assert counts == {
        "targets": 1,
        "due_targets": 1,
        "checks": 1,
        "findings": 1,
        "unnotified_findings": 0,
    }


def test_retention_deletes_notified_findings_and_unreferenced_checks(
    database: Database,
) -> None:
    target = repo.create_target(database, _target())
    assert target.id is not None
    old = "2026-01-01T00:00:00.000+00:00"
    recent = "2026-12-01T00:00:00.000+00:00"

    def _check(finished: str) -> InfraCheck:
        return repo.save_check(
            database,
            InfraCheck(
                id=None,
                target_id=target.id,
                started_at=finished,
                finished_at=finished,
                result="ok",
                latency_ms=1,
                error_kind=None,
                error_detail=None,
                metrics_json="{}",
                worker_id="w1",
                attempt=1,
            ),
        )

    def _finding(check_id: int, stamp: str, notified: str | None) -> InfraFinding:
        return repo.save_finding(
            database,
            InfraFinding(
                id=None,
                target_id=target.id,
                check_id=check_id,
                kind="recovered",
                severity_hint="P2",
                summary="recovered",
                details_json="{}",
                dedupe_key=f"k-{check_id}-{stamp}",
                created_at=stamp,
                notified_at=notified,
            ),
        )

    old_check = _check(old)
    recent_check = _check(recent)
    assert old_check.id is not None and recent_check.id is not None
    _finding(old_check.id, old, old)
    _finding(recent_check.id, recent, recent)
    unnotified = _check(old)
    assert unnotified.id is not None
    _finding(unnotified.id, old, None)

    result = repo.retention_cleanup_infra_monitoring(
        database, older_than_days=90, now="2026-12-11T00:00:00.000+00:00"
    )
    assert result == {"infra_findings_deleted": 1, "infra_checks_deleted": 1}
    checks, _ = repo.list_checks(database)
    assert {check.id for check in checks} == {recent_check.id, unnotified.id}
    findings, _ = repo.list_findings(database)
    assert {finding.check_id for finding in findings} == {recent_check.id, unnotified.id}


def test_schema_ready_returns_false_when_tables_missing(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    with db.connection() as connection:
        connection.execute("DROP TABLE infra_findings")
        connection.commit()
    assert repo.infra_schema_ready(db) is False
