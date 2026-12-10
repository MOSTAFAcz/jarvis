"""Critical tests for the M8.1 notification core."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.database.migrator import current_version
from jarvis.notifications import (
    ClaimLostError,
    NotificationDeliveryError,
    NotificationEngine,
    NotificationPolicy,
    NotificationState,
    NullAdapter,
    Priority,
    repository,
)
from jarvis.notifications.repository import retention_cleanup_notifications

T0 = "2026-11-26T15:00:00.000+00:00"


class FlakyAdapter:
    name = "flaky"

    def __init__(self) -> None:
        self.calls = 0

    def send(self, notification, delivery):
        self.calls += 1
        if self.calls == 1:
            raise NotificationDeliveryError("temporary failure")
        return "flaky-message-1"


class BrokenAdapter:
    name = "broken"

    def send(self, notification, delivery):
        raise NotificationDeliveryError("permanent failure")


def _database(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.initialize()
    return database


def _rows(database: Database, table: str) -> list[dict[str, object]]:
    with database.connection() as connection:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def _set_delivery_state(database: Database, dedupe_key: str, state: str) -> None:
    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET state = ? WHERE notification_id = "
            "(SELECT id FROM notification_events WHERE dedupe_key = ?)",
            (state, dedupe_key),
        )
        connection.commit()


def _seed_m7_analysis(database: Database, stamp: str) -> None:
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO github_events "
            "(delivery_id, event, action, repository, installation_id, payload, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("m7-delivery", "issues", "opened", "owner/repo", "185049154", "{}", stamp),
        )
        connection.execute(
            "INSERT INTO github_incident_analyses "
            "(delivery_id, event, repository, summary, severity, category, evidence_json, "
            "likely_cause, recommended_steps_json, confidence, requires_human_attention, "
            "model, context_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "m7-delivery",
                "issues",
                "owner/repo",
                "M7 analysis kept",
                "high",
                "bug",
                "[]",
                "known cause",
                "[]",
                0.9,
                1,
                "llama3.2:3b",
                "abc123",
                stamp,
            ),
        )
        connection.commit()


def test_migration_006_preserves_m7_data(settings: Settings) -> None:
    database = _database(settings)
    _seed_m7_analysis(database, T0)

    with database.connection() as connection:
        connection.execute("DROP TABLE notification_audit")
        connection.execute("DROP TABLE notification_deliveries")
        connection.execute("DROP TABLE notification_events")
        connection.execute("UPDATE app_meta SET value = '5' WHERE key = 'schema_phase'")
        connection.execute("PRAGMA user_version = 5")
        connection.commit()

    database.initialize()

    with database.connection() as connection:
        assert current_version(connection) == 10
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()[0]
        assert phase == "10"
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "github_incident_analyses",
            "notification_events",
            "notification_deliveries",
            "notification_audit",
        } <= tables
        summary = connection.execute(
            "SELECT summary FROM github_incident_analyses WHERE delivery_id = ?",
            ("m7-delivery",),
        ).fetchone()[0]
        assert summary == "M7 analysis kept"


def test_migration_007_preserves_m8_delivery(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    engine.notify(
        source="test",
        priority="P2",
        title="Preserve",
        message="Preserve M8.1 data",
        dedupe_key="test:preserve",
        now=T0,
    )
    engine.process_due(now=T0)

    with engine.database.connection() as connection:
        connection.execute("PRAGMA user_version = 6")
        connection.execute("UPDATE app_meta SET value = '6' WHERE key = 'schema_phase'")
        connection.execute("DROP TABLE IF EXISTS discord_command_state")
        connection.commit()

    engine.database.initialize()

    with engine.database.connection() as connection:
        assert current_version(connection) == 10
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()[0]
        assert phase == "10"
    delivery = _rows(engine.database, "notification_deliveries")[0]
    assert delivery["state"] == "sent"
    assert delivery["message_id"] == "null-1"
    assert delivery["attempts"] == 1
    assert delivery["lease_until"] is None
    assert delivery["worker_id"] is None
    assert delivery["claim_token"] is None


def test_notify_creates_outbox_and_delivery(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    notification = engine.notify(
        source="test",
        priority="P2",
        title="Build failed",
        message="Pipeline 42 failed",
        dedupe_key="github:workflow:42",
        now=T0,
    )

    assert notification is not None
    assert notification.id == 1
    assert notification.priority is Priority.P2
    assert notification.state.value == "queued"
    assert notification.source_key == "github:workflow:42"

    events = _rows(engine.database, "notification_events")
    deliveries = _rows(engine.database, "notification_deliveries")
    assert len(events) == 1
    assert events[0]["state"] == "queued"
    assert len(deliveries) == 1
    assert deliveries[0]["state"] == "queued"
    assert deliveries[0]["attempts"] == 0
    assert deliveries[0]["max_attempts"] == 3
    assert deliveries[0]["run_after"] == T0
    assert repository.audit_outcomes(engine.database) == ["created", "queued"]


def test_dedupe_cooldown_and_p1_priority(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    first = engine.notify(
        source="test",
        priority="P2",
        title="First",
        message="First message",
        dedupe_key="github:issue:1",
        now=T0,
    )
    assert first is not None

    skipped = engine.notify(
        source="test",
        priority="P2",
        title="Duplicate",
        message="Duplicate message",
        dedupe_key="github:issue:1",
        now="2026-11-26T15:01:00.000+00:00",
    )
    assert skipped is None
    assert len(_rows(engine.database, "notification_events")) == 1
    assert len(_rows(engine.database, "notification_deliveries")) == 1
    assert "cooldown_skipped" in repository.audit_outcomes(engine.database)

    critical = engine.notify(
        source="test",
        priority="P1",
        title="Critical",
        message="Critical message",
        dedupe_key="github:issue:1",
        now="2026-11-26T15:01:01.000+00:00",
    )
    assert critical is not None
    assert critical.id == first.id
    assert len(_rows(engine.database, "notification_events")) == 1
    assert len(_rows(engine.database, "notification_deliveries")) == 2
    assert "escalated" in repository.audit_outcomes(engine.database)

    policy = NotificationPolicy()
    assert policy.cooldown_seconds(Priority.P1, "null") == 0.0
    assert policy.cooldown_seconds(Priority.P2, "null") == 300.0
    assert policy.cooldown_seconds(Priority.P3, "null") == 1800.0


def test_p3_to_p2_escalation_bypasses_lower_priority_cooldown(
    settings: Settings,
) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    first = engine.notify(
        source="test",
        priority="P3",
        title="Info",
        message="Low priority update",
        dedupe_key="test:escalate-p3-p2",
        now=T0,
    )
    escalated = engine.notify(
        source="test",
        priority="P2",
        title="Warning",
        message="Higher priority update",
        dedupe_key="test:escalate-p3-p2",
        now="2026-11-26T15:01:00.000+00:00",
    )

    assert first is not None
    assert escalated is not None
    assert escalated.id == first.id
    assert escalated.priority is Priority.P2
    assert len(_rows(engine.database, "notification_events")) == 1
    assert len(_rows(engine.database, "notification_deliveries")) == 2
    outcomes = repository.audit_outcomes(engine.database)
    assert "escalated" in outcomes
    assert "cooldown_skipped" not in outcomes


def test_p2_to_p1_escalation_bypasses_lower_priority_cooldown(
    settings: Settings,
) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    first = engine.notify(
        source="test",
        priority="P2",
        title="Warning",
        message="Warning update",
        dedupe_key="test:escalate-p2-p1",
        now=T0,
    )
    escalated = engine.notify(
        source="test",
        priority="P1",
        title="Critical",
        message="Critical update",
        dedupe_key="test:escalate-p2-p1",
        now="2026-11-26T15:01:00.000+00:00",
    )

    assert first is not None
    assert escalated is not None
    assert escalated.id == first.id
    assert escalated.priority is Priority.P1
    assert len(_rows(engine.database, "notification_events")) == 1
    assert len(_rows(engine.database, "notification_deliveries")) == 2
    assert "escalated" in repository.audit_outcomes(engine.database)


@pytest.mark.parametrize(
    ("priority", "now"),
    [
        ("P2", "2026-11-26T15:01:00.000+00:00"),
        ("P3", "2026-11-26T15:01:00.000+00:00"),
    ],
)
def test_same_priority_repeat_keeps_cooldown(
    settings: Settings, priority: str, now: str
) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    first = engine.notify(
        source="test",
        priority=priority,
        title="First",
        message="First update",
        dedupe_key=f"test:same-{priority}",
        now=T0,
    )
    repeat = engine.notify(
        source="test",
        priority=priority,
        title="Repeat",
        message="Repeated update",
        dedupe_key=f"test:same-{priority}",
        now=now,
    )

    assert first is not None
    assert repeat is None
    assert len(_rows(engine.database, "notification_events")) == 1
    assert len(_rows(engine.database, "notification_deliveries")) == 1
    outcomes = repository.audit_outcomes(engine.database)
    assert "cooldown_skipped" in outcomes
    assert "escalated" not in outcomes


def test_retry_then_success(settings: Settings) -> None:
    adapter = FlakyAdapter()
    policy = NotificationPolicy(max_attempts=3, retry_base_seconds=10, retry_max_seconds=100)
    engine = NotificationEngine(_database(settings), adapters=[adapter], policy=policy)
    notification = engine.notify(
        source="test",
        priority="P2",
        title="Retry",
        message="Retry message",
        dedupe_key="test:retry",
        now=T0,
    )
    assert notification is not None

    assert engine.process_due(now=T0) == [1]
    delivery = _rows(engine.database, "notification_deliveries")[0]
    assert delivery["state"] == "queued"
    assert delivery["attempts"] == 1
    assert delivery["run_after"] == "2026-11-26T15:00:10.000+00:00"

    assert engine.process_due(now="2026-11-26T15:00:09.000+00:00") == []
    assert engine.process_due(now="2026-11-26T15:00:10.000+00:00") == [1]
    delivery = _rows(engine.database, "notification_deliveries")[0]
    assert delivery["state"] == "sent"
    assert delivery["message_id"] == "flaky-message-1"
    assert _rows(engine.database, "notification_events")[0]["state"] == "sent"

    outcomes = repository.audit_outcomes(engine.database)
    assert "failed" in outcomes
    assert "retry_scheduled" in outcomes
    assert "delivered" in outcomes


def test_dead_state_after_max_attempts(settings: Settings) -> None:
    policy = NotificationPolicy(max_attempts=2, retry_base_seconds=1, retry_max_seconds=1)
    engine = NotificationEngine(
        _database(settings), adapters=[BrokenAdapter()], policy=policy
    )
    notification = engine.notify(
        source="test",
        priority="P1",
        title="Dead",
        message="Dead message",
        dedupe_key="test:dead",
        now=T0,
    )
    assert notification is not None

    engine.process_due(now=T0)
    first = _rows(engine.database, "notification_deliveries")[0]
    assert first["state"] == "queued"
    assert first["attempts"] == 1

    engine.process_due(now="2026-11-26T15:00:01.000+00:00")
    final = _rows(engine.database, "notification_deliveries")[0]
    assert final["state"] == "dead"
    assert final["attempts"] == 2
    assert _rows(engine.database, "notification_events")[0]["state"] == "dead"
    assert repository.audit_outcomes(engine.database).count("failed") == 2


def test_acknowledgement_updates_delivery_and_notification(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    notification = engine.notify(
        source="test",
        priority="P3",
        title="Ack",
        message="Ack message",
        dedupe_key="test:ack",
        now=T0,
    )
    assert notification is not None
    engine.process_due(now=T0)

    assert (
        engine.acknowledge(
            1, now="2026-11-26T15:00:05.000+00:00", actor="discord-user-555"
        )
        is True
    )
    assert engine.acknowledge(999) is False
    assert _rows(engine.database, "notification_deliveries")[0]["state"] == "acknowledged"
    assert _rows(engine.database, "notification_events")[0]["state"] == "acknowledged"
    assert "acknowledged" in repository.audit_outcomes(engine.database)
    with engine.database.connection() as connection:
        detail = connection.execute(
            "SELECT detail FROM notification_audit WHERE outcome = 'acknowledged'"
        ).fetchone()[0]
    assert "actor=discord-user-555" in detail


def test_two_workers_do_not_claim_same_delivery(settings: Settings) -> None:
    database = _database(settings)
    engine = NotificationEngine(database, adapters=[NullAdapter()])
    engine.notify(
        source="test",
        priority="P1",
        title="Concurrent",
        message="Concurrent claim",
        dedupe_key="test:concurrent",
        now=T0,
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                repository.claim_due_deliveries,
                database,
                now=T0,
                worker_id=f"worker-{index}",
                lease_seconds=30,
                limit=1,
            )
            for index in (1, 2)
        ]
        results = [future.result() for future in futures]

    assert sum(len(claimed) for claimed in results) == 1
    row = _rows(database, "notification_deliveries")[0]
    assert row["state"] == "processing"
    assert row["worker_id"] in {"worker-1", "worker-2"}
    assert row["claim_token"]


def test_expired_lease_recovery_rejects_old_worker(settings: Settings) -> None:
    database = _database(settings)
    engine = NotificationEngine(database, adapters=[NullAdapter()])
    engine.notify(
        source="test",
        priority="P1",
        title="Lease",
        message="Lease recovery",
        dedupe_key="test:lease",
        now=T0,
    )
    first = repository.claim_due_deliveries(
        database, now=T0, worker_id="old-worker", lease_seconds=30, limit=1
    )
    assert len(first) == 1
    assert first[0].state is NotificationState.PROCESSING

    with database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET lease_until = ? WHERE id = 1",
            ("2026-11-26T14:59:00.000+00:00",),
        )
        connection.commit()

    second = repository.claim_due_deliveries(
        database, now=T0, worker_id="new-worker", lease_seconds=30, limit=1
    )
    assert len(second) == 1
    assert second[0].worker_id == "new-worker"
    assert second[0].attempts == 2

    with pytest.raises(ClaimLostError):
        repository.finish_delivery(
            database,
            first[0],
            state=NotificationState.SENT,
            now=T0,
            message_id="stale-message",
        )

    row = _rows(database, "notification_deliveries")[0]
    assert row["state"] == "processing"
    assert row["worker_id"] == "new-worker"


def test_acknowledgement_rejects_unconfirmed_states(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    for index, state in enumerate(("queued", "processing", "dead"), start=1):
        engine.notify(
            source="test",
            priority="P1",
            title=f"Ack {state}",
            message=f"Ack {state}",
            dedupe_key=f"test:ack-{state}",
            now=T0,
        )
        with engine.database.connection() as connection:
            connection.execute(
                "UPDATE notification_deliveries SET state = ? WHERE id = ?",
                (state, index),
            )
            connection.commit()

    assert engine.acknowledge(1) is False
    assert engine.acknowledge(2) is False
    assert engine.acknowledge(3) is False
    assert "acknowledged" not in repository.audit_outcomes(engine.database)


OLD = "2025-01-01T00:00:00.000+00:00"


def _notify_old(engine: NotificationEngine, key: str) -> None:
    engine.notify(
        source="test",
        priority="P3",
        title=key,
        message=key,
        dedupe_key=key,
        now=OLD,
    )


def _event_keys(database: Database) -> set[str]:
    return {str(event["dedupe_key"]) for event in _rows(database, "notification_events")}


def test_notification_retention_cleanup(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    # old, finished delivery - should be deleted
    _notify_old(engine, "test:old")
    _set_delivery_state(engine.database, "test:old", "sent")
    # recent - should be preserved regardless of state
    engine.notify(
        source="test",
        priority="P3",
        title="new",
        message="new",
        dedupe_key="test:new",
        now=T0,
    )
    # old but pending deliveries - must be preserved
    _notify_old(engine, "test:old-processing")
    _set_delivery_state(engine.database, "test:old-processing", "processing")
    _notify_old(engine, "test:old-queued")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 1
    keys = _event_keys(engine.database)
    assert "test:old" not in keys
    assert "test:new" in keys
    assert "test:old-processing" in keys
    assert "test:old-queued" in keys


def test_retention_preserves_queued(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:queued")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 0
    assert "test:queued" in _event_keys(engine.database)
    deliveries = _rows(engine.database, "notification_deliveries")
    assert len(deliveries) == 1
    assert deliveries[0]["state"] == "queued"


def test_retention_preserves_processing(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:processing")
    _set_delivery_state(engine.database, "test:processing", "processing")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 0
    assert "test:processing" in _event_keys(engine.database)
    deliveries = _rows(engine.database, "notification_deliveries")
    assert len(deliveries) == 1
    assert deliveries[0]["state"] == "processing"


def test_retention_deletes_sent(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:sent")
    _set_delivery_state(engine.database, "test:sent", "sent")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 1
    assert "test:sent" not in _event_keys(engine.database)
    assert _rows(engine.database, "notification_deliveries") == []


def test_retention_deletes_dead(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:dead")
    _set_delivery_state(engine.database, "test:dead", "dead")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 1
    assert "test:dead" not in _event_keys(engine.database)
    assert _rows(engine.database, "notification_deliveries") == []


def test_retention_deletes_acknowledged(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:acknowledged")
    _set_delivery_state(engine.database, "test:acknowledged", "acknowledged")

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 1
    assert "test:acknowledged" not in _event_keys(engine.database)
    assert _rows(engine.database, "notification_deliveries") == []


def test_retention_preserves_audit(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    _notify_old(engine, "test:audit")
    _set_delivery_state(engine.database, "test:audit", "sent")

    with engine.database.connection() as connection:
        row = connection.execute(
            "SELECT id FROM notification_events WHERE dedupe_key = ?",
            ("test:audit",),
        ).fetchone()
        notification_id = int(row["id"])
    audit_before = [
        dict(audit)
        for audit in _rows(engine.database, "notification_audit")
        if audit["notification_id"] == notification_id
    ]
    assert audit_before

    deleted = retention_cleanup_notifications(engine.database, older_than_days=90, now=T0)

    assert deleted == 1
    assert "test:audit" not in _event_keys(engine.database)
    audit_after = [
        dict(audit)
        for audit in _rows(engine.database, "notification_audit")
        if audit["notification_id"] == notification_id
    ]
    assert audit_after == audit_before


def test_retention_does_not_race_concurrent_claim(settings: Settings) -> None:
    database = _database(settings)
    engine = NotificationEngine(database, adapters=[NullAdapter()])
    _notify_old(engine, "test:race")

    barrier = threading.Barrier(2)

    def run_cleanup() -> int:
        barrier.wait()
        return retention_cleanup_notifications(database, older_than_days=90, now=T0)

    def run_claim() -> list:
        barrier.wait()
        return repository.claim_due_deliveries(
            database, now=T0, worker_id="race-worker", lease_seconds=30, limit=10
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        cleanup_future = pool.submit(run_cleanup)
        claim_future = pool.submit(run_claim)
        deleted = cleanup_future.result()
        claimed = claim_future.result()

    # A queued/processing delivery is always protected, so the cleanup can never
    # delete this notification regardless of how the two transactions interleave.
    assert deleted == 0
    assert "test:race" in _event_keys(database)
    assert len(claimed) == 1
    deliveries = _rows(database, "notification_deliveries")
    assert len(deliveries) == 1
    assert deliveries[0]["state"] == "processing"
    assert deliveries[0]["worker_id"] == "race-worker"


def test_notification_retention_invalid_days(settings: Settings) -> None:
    engine = NotificationEngine(_database(settings), adapters=[NullAdapter()])
    with pytest.raises(ValueError):
        retention_cleanup_notifications(engine.database, older_than_days=0)
