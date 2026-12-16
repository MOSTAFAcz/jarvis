from __future__ import annotations

from dataclasses import dataclass, field, replace

import pytest

from jarvis.database.database import Database
from jarvis.infra_monitoring import repository as repo
from jarvis.infra_monitoring.collectors import ProbeResult
from jarvis.infra_monitoring.models import InfraTarget
from jarvis.infra_monitoring.pipeline import process_target
from jarvis.notifications.models import Priority
from jarvis.notifications.service import NotificationEngine

NOW = "2026-12-08T00:00:00.000+00:00"


def _target(**overrides: object) -> InfraTarget:
    now = repo.utc_now()
    base = InfraTarget(
        id=None,
        name="gateway",
        kind="tcp",
        address="192.168.1.1",
        port=443,
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5.0,
        failure_threshold=2,
        thresholds_json="{}",
        next_run_at=now,
        last_status="unknown",
        created_at=now,
        updated_at=now,
    )
    return replace(base, **overrides)


@dataclass
class StubNotifier:
    calls: list[dict[str, object]] = field(default_factory=list)

    def notify(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(dict(kwargs))
        return {"delivery_id": len(self.calls), "duplicate": False, "adapters": ["discord"]}


@pytest.fixture
def database(settings) -> Database:
    db = Database(settings.db_path)
    db.initialize()
    return db


def _claimed(database: Database, target: InfraTarget, *, worker_id: str = "w1") -> InfraTarget:
    created = repo.create_target(database, target)
    now = repo.utc_now()
    claimed = repo.claim_due_target(database, worker_id=worker_id, lease_seconds=120, now=now)
    assert claimed is not None and claimed.id == created.id
    return claimed


def _claim_next(database: Database, worker_id: str = "w1") -> InfraTarget:
    now = repo.utc_now()
    with database.connection() as connection:
        connection.execute(
            "UPDATE infra_targets SET next_run_at = ?, "
            "lease_until = NULL, lease_owner = NULL WHERE enabled = 1",
            (now,),
        )
        connection.commit()
    claimed = repo.claim_due_target(database, worker_id=worker_id, lease_seconds=120, now=now)
    assert claimed is not None
    return claimed


def test_failed_probe_reaches_down_after_threshold_and_notifies_once(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target())
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")

    process_target(database, target, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: bad}) # noqa: E501
    state = repo.load_target_state(database, int(target.id))
    assert state is not None
    assert state.consecutive_failures == 1
    assert repo.load_target(database, int(target.id)).last_status == "unknown"
    assert notifier.calls == []

    claimed = _claim_next(database)
    process_target(database, claimed, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: bad}) # noqa: E501
    state = repo.load_target_state(database, int(target.id))
    assert state is not None and state.consecutive_failures == 2
    assert repo.load_target(database, int(target.id)).last_status == "down"
    assert len(notifier.calls) == 1
    call = notifier.calls[0]
    assert call["source"] == "infra-monitoring"
    assert call["priority"] == Priority.P1
    assert "down" in str(call["title"]).lower()
    findings, total = repo.list_findings(database, target_id=int(target.id))
    assert total == 1
    assert findings[0].kind == "outage"
    assert findings[0].notified_at is not None


def test_recovery_notifies_and_resets_counters(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target())
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")
    ok = ProbeResult(ok=True, latency_ms=12)
    for i in range(2):
        current = target if i == 0 else _claim_next(database)
        process_target(database, current, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: bad}) # noqa: E501

    claimed = _claim_next(database)
    process_target(database, claimed, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: ok}) # noqa: E501
    state = repo.load_target_state(database, int(target.id))
    assert state is not None
    assert state.consecutive_failures == 0 and state.consecutive_successes == 1
    assert repo.load_target(database, int(target.id)).last_status == "up"
    assert len(notifier.calls) == 2
    assert notifier.calls[1]["priority"] == Priority.P2
    assert "Recovered" in str(notifier.calls[1]["title"])


def test_unavailable_probe_does_not_notify_or_change_status(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target(last_status="down"))
    unavailable = ProbeResult(ok=False, unavailable=True, error_kind="probe_unavailable", error_detail="ping missing") # noqa: E501
    process_target(database, target, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: unavailable}) # noqa: E501
    assert notifier.calls == []
    assert repo.load_target(database, int(target.id)).last_status == "down"
    findings, total = repo.list_findings(database)
    assert total == 0
    state = repo.load_target_state(database, int(target.id))
    assert state is not None and state.last_result == "unknown"
    assert state.consecutive_failures == 0


def test_duplicate_finding_is_not_re_notified(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target(failure_threshold=1))
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")
    process_target(database, target, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: bad}) # noqa: E501
    assert len(notifier.calls) == 1
    claimed = _claim_next(database)
    process_target(database, claimed, worker_id="w1", notifier=notifier, probes={"tcp": lambda t: bad}) # noqa: E501
    assert len(notifier.calls) == 1
    findings, total = repo.list_findings(database)
    assert total == 1


def test_degraded_threshold_notifies_once_and_clears_on_healthy(database: Database) -> None:
    notifier = StubNotifier()
    host = _claimed(
        database,
        _target(kind="host", address="local", port=None, name="host", thresholds_json="{}"),
    )
    degraded = ProbeResult(ok=True, degraded=True, error_kind="threshold", error_detail="cpu_percent", metrics={"cpu_percent": 99.0, "breaches": ["cpu_percent"]}) # noqa: E501
    healthy = ProbeResult(ok=True, metrics={"cpu_percent": 1.0})

    process_target(database, host, worker_id="w1", notifier=notifier, probes={"host": lambda t: degraded}) # noqa: E501
    assert notifier.calls == []
    claimed = _claim_next(database)
    process_target(database, claimed, worker_id="w1", notifier=notifier, probes={"host": lambda t: degraded}) # noqa: E501
    assert len(notifier.calls) == 1
    assert notifier.calls[0]["priority"] == Priority.P2
    assert repo.load_target(database, int(host.id)).last_status == "degraded"

    claimed = _claim_next(database)
    process_target(database, claimed, worker_id="w1", notifier=notifier, probes={"host": lambda t: healthy}) # noqa: E501
    assert len(notifier.calls) == 2
    assert notifier.calls[1]["priority"] == Priority.P2
    assert repo.load_target(database, int(host.id)).last_status == "up"


def test_lease_lost_discards_results(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target())
    released = repo.release_target_claim(
        database,
        target_id=int(target.id),
        next_run_at="2099-01-01T00:00:00.000+00:00",
        now=repo.utc_now(),
    )
    assert released is not None
    process_target(
        database,
        target,
        worker_id="w1",
        notifier=notifier,
        probes={"tcp": lambda t: ProbeResult(ok=True)},
    )
    checks, total = repo.list_checks(database)
    assert total == 0
    assert notifier.calls == []


def test_real_notification_engine_enqueues_outbox_delivery(database: Database) -> None:
    class FakeDiscord:
        name = "discord"

        def send(self, notification, delivery):
            return "msg-1"

    engine = NotificationEngine(database, adapters=[FakeDiscord()])
    target = _claimed(database, _target(failure_threshold=1))
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")
    process_target(database, target, worker_id="w1", notifier=engine, probes={"tcp": lambda t: bad})

    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT e.source, e.priority, d.state, d.adapter
            FROM notification_deliveries d
            JOIN notification_events e ON e.id = d.notification_id
            ORDER BY d.id DESC LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert row["source"] == "infra-monitoring"
    assert row["priority"] == "P1"
    assert row["state"] == "queued"
    assert row["adapter"] == "discord"


def test_probe_exception_becomes_unavailable_and_does_not_crash(database: Database) -> None:
    notifier = StubNotifier()
    target = _claimed(database, _target())

    def boom(_target):  # noqa: ANN001
        raise RuntimeError("boom")

    process_target(database, target, worker_id="w1", notifier=notifier, probes={"tcp": boom})
    state = repo.load_target_state(database, int(target.id))
    assert state is not None
    assert state.last_result == "unknown"
    checks, total = repo.list_checks(database, target_id=int(target.id))
    assert total == 1
    assert checks[0].error_kind == "probe_error"
    assert notifier.calls == []
