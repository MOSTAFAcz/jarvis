from __future__ import annotations

import asyncio
from dataclasses import replace

from jarvis.database.database import Database
from jarvis.infra_monitoring import repository as repo
from jarvis.infra_monitoring.models import InfraCheck, InfraTarget
from jarvis.infra_monitoring.worker import InfraMonitorWorker, InfraMonitorWorkerConfig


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


def test_worker_processes_due_target_and_stops(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    target = repo.create_target(db, _target())

    async def scenario() -> None:
        worker = InfraMonitorWorker(
            db,
            config=InfraMonitorWorkerConfig(
                poll_seconds=0.01,
                lease_seconds=60,
                max_concurrency=1,
                shutdown_timeout=2.0,
                check_timeout_seconds=5.0,
            ),
            worker_id="test-worker",
        )
        from jarvis.infra_monitoring import pipeline
        from jarvis.infra_monitoring import worker as worker_mod

        original = pipeline.process_target
        original_worker = worker_mod.process_target

        def fake_process(database, target, **kwargs):
            repo.save_check(
                database,
                InfraCheck(
                    id=None,
                    target_id=int(target.id),
                    started_at=repo.utc_now(),
                    finished_at=repo.utc_now(),
                    result="ok",
                    latency_ms=1,
                    error_kind=None,
                    error_detail=None,
                    metrics_json="{}",
                    worker_id=kwargs["worker_id"],
                    attempt=1,
                ),
            )
            repo.release_target_claim(
                database,
                target_id=int(target.id),
                next_run_at="2099-01-01T00:00:00.000+00:00",
                now=repo.utc_now(),
                last_status="up",
                worker_id=kwargs["worker_id"],
            )

        pipeline.process_target = fake_process  # type: ignore[assignment]
        worker_mod.process_target = fake_process  # type: ignore[assignment]
        try:
            await worker.start()
            for _ in range(100):
                checks, total = repo.list_checks(db, target_id=int(target.id))
                if total > 0:
                    break
                await asyncio.sleep(0.02)
            await worker.stop()
        finally:
            pipeline.process_target = original  # type: ignore[assignment]
            worker_mod.process_target = original_worker  # type: ignore[assignment]
        checks, total = repo.list_checks(db, target_id=int(target.id))
        assert total == 1
        assert worker.running is False

    asyncio.run(scenario())


def test_worker_reschedules_after_processing_exception(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    target = repo.create_target(db, _target())

    async def scenario() -> None:
        worker = InfraMonitorWorker(
            db,
            config=InfraMonitorWorkerConfig(
                poll_seconds=0.01,
                lease_seconds=60,
                max_concurrency=1,
                shutdown_timeout=2.0,
                check_timeout_seconds=0.2,
            ),
            worker_id="test-worker",
        )
        from jarvis.infra_monitoring import pipeline
        from jarvis.infra_monitoring import worker as worker_mod

        original = pipeline.process_target
        original_worker = worker_mod.process_target

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        pipeline.process_target = boom  # type: ignore[assignment]
        worker_mod.process_target = boom  # type: ignore[assignment]
        try:
            await worker.start()
            for _ in range(100):
                with db.connection() as conn:
                    row = conn.execute(
                        "SELECT outcome FROM infra_audit "
                        "WHERE target_id = ? ORDER BY id DESC LIMIT 1",
                        (int(target.id),),
                    ).fetchone()
                if row is not None and row[0] == "worker_error_rescheduled":
                    break
                await asyncio.sleep(0.02)
            await worker.stop()
        finally:
            pipeline.process_target = original  # type: ignore[assignment]
            worker_mod.process_target = original_worker  # type: ignore[assignment]

        loaded = repo.load_target(db, int(target.id))
        assert loaded is not None
        assert loaded.lease_owner is None
        with db.connection() as conn:
            outcomes = [
                r[0]
                for r in conn.execute(
                    "SELECT outcome FROM infra_audit WHERE target_id = ?",
                    (int(target.id),),
                ).fetchall()
            ]
        assert "worker_error_rescheduled" in outcomes

    asyncio.run(scenario())


def test_expired_lease_recovered_before_claim(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    target = repo.create_target(db, _target())
    assert target.id is not None
    repo.claim_due_target(
        db,
        worker_id="stale",
        lease_seconds=60,
        now="2000-01-01T00:00:00.000+00:00",
    )
    # force lease expired
    with db.connection() as conn:
        conn.execute(
            "UPDATE infra_targets SET lease_until = '2000-01-01T00:01:00.000+00:00' WHERE id = ?",
            (target.id,),
        )
        conn.commit()

    async def scenario() -> None:
        worker = InfraMonitorWorker(
            db,
            config=InfraMonitorWorkerConfig(
                poll_seconds=0.01,
                lease_seconds=60,
                max_concurrency=1,
            ),
            worker_id="new-worker",
        )
        from jarvis.infra_monitoring import pipeline
        from jarvis.infra_monitoring import worker as worker_mod

        original = pipeline.process_target
        original_worker = worker_mod.process_target
        seen = []

        def fake_process(database, claimed, **kwargs):
            seen.append(kwargs["worker_id"])
            repo.release_target_claim(
                database,
                target_id=int(claimed.id),
                next_run_at="2099-01-01T00:00:00.000+00:00",
                now=repo.utc_now(),
                last_status="up",
                worker_id=kwargs["worker_id"],
            )

        pipeline.process_target = fake_process  # type: ignore[assignment]
        worker_mod.process_target = fake_process  # type: ignore[assignment]
        try:
            await worker.start()
            for _ in range(100):
                if seen:
                    break
                await asyncio.sleep(0.02)
            await worker.stop()
        finally:
            pipeline.process_target = original  # type: ignore[assignment]
            worker_mod.process_target = original_worker  # type: ignore[assignment]
        assert seen == ["new-worker"]

    asyncio.run(scenario())


def test_worker_timeout_reschedules_target(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    target = repo.create_target(db, _target())

    async def scenario() -> None:
        worker = InfraMonitorWorker(
            db,
            config=InfraMonitorWorkerConfig(
                poll_seconds=0.01,
                lease_seconds=60,
                max_concurrency=1,
                shutdown_timeout=2.0,
                check_timeout_seconds=0.05,
            ),
            worker_id="test-worker",
        )
        from jarvis.infra_monitoring import pipeline
        from jarvis.infra_monitoring import worker as worker_mod

        original = pipeline.process_target
        original_worker = worker_mod.process_target

        def slow(*args, **kwargs):
            import time

            time.sleep(0.2)

        pipeline.process_target = slow  # type: ignore[assignment]
        worker_mod.process_target = slow  # type: ignore[assignment]
        try:
            await worker.start()
            for _ in range(100):
                with db.connection() as conn:
                    row = conn.execute(
                        "SELECT outcome FROM infra_audit WHERE target_id = ? "
                        "ORDER BY id DESC LIMIT 1",
                        (int(target.id),),
                    ).fetchone()
                if row is not None and row[0] == "worker_error_rescheduled":
                    break
                await asyncio.sleep(0.02)
            await worker.stop()
        finally:
            pipeline.process_target = original  # type: ignore[assignment]
            worker_mod.process_target = original_worker  # type: ignore[assignment]

        loaded = repo.load_target(db, int(target.id))
        assert loaded is not None
        assert loaded.lease_owner is None
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT outcome, detail FROM infra_audit WHERE target_id = ? ORDER BY id",
                (int(target.id),),
            ).fetchall()
        outcomes = [r[0] for r in rows]
        assert "worker_error_rescheduled" in outcomes
        assert any("timeout" in str(r[1]) for r in rows if r[0] == "worker_error_rescheduled")

    asyncio.run(scenario())
