"""Single-target processing pipeline for infrastructure monitoring."""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from jarvis.core.logging import get_logger
from jarvis.database.database import Database
from jarvis.notifications.service import NotificationEngine

from . import repository as repo
from .collectors import ProbeResult, build_probe, run_command
from .models import InfraCheck, InfraFinding, InfraTargetState
from .service import counters_after, evaluate_probe

logger = get_logger("jarvis.infra_monitoring.pipeline")

Probe = Callable[[Any], ProbeResult]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _add_seconds(stamp: str, seconds: float) -> str:
    base = datetime.fromisoformat(stamp)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return (base.astimezone(UTC) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _backoff_seconds(failures: int, interval_seconds: int) -> float:
    base = min(max(interval_seconds, 30), 300)
    exp = min(max(failures - 1, 0), 5)
    delay = min(3600.0, base * (2**exp))
    return delay + random.uniform(0, min(30.0, delay / 10))


def process_target(
    database: Database,
    target: Any,
    *,
    worker_id: str,
    notifier: NotificationEngine | None,
    probes: Mapping[str, Probe] | None = None,
    runner: Callable[..., Any] = run_command,
    lease_seconds: int = 120,
) -> None:
    state = repo.load_target_state(database, int(target.id))
    probe: Probe
    if probes is not None and target.kind in probes:
        probe = probes[target.kind]
    else:
        probe = build_probe(target, runner=runner)

    started = _now()
    try:
        result = probe(target)
    except Exception as exc:  # noqa: BLE001 - a probe must never crash the worker
        logger.exception("event=infra_monitor.probe_error target_id=%s", target.id)
        result = ProbeResult(
            ok=False,
            unavailable=True,
            error_kind="probe_error",
            error_detail=type(exc).__name__,
        )
    finished = _now()

    evaluation = evaluate_probe(
        target=target,
        previous_state=state,
        probe=result,
        now=finished,
    )

    if not repo.target_lease_owned(
        database, target_id=int(target.id), worker_id=worker_id, now=finished
    ):
        logger.warning(
            "event=infra_monitor.lease_lost target_id=%s worker_id=%s outcome=discard_results",
            target.id,
            worker_id,
        )
        return

    check = repo.save_check(
        database,
        InfraCheck(
            id=None,
            target_id=int(target.id),
            started_at=started,
            finished_at=finished,
            result=evaluation.result,
            latency_ms=evaluation.latency_ms,
            error_kind=evaluation.error_kind,
            error_detail=evaluation.error_detail,
            metrics_json=json.dumps(evaluation.metrics, ensure_ascii=False, sort_keys=True),
            worker_id=worker_id,
            attempt=1,
        ),
    )

    failures, degraded, successes, last_success, last_failure = counters_after(
        previous_state=state,
        evaluation=evaluation,
        probe=result,
        now=finished,
    )
    repo.upsert_target_state(
        database,
        InfraTargetState(
            target_id=int(target.id),
            last_check_at=finished,
            last_success_at=last_success,
            last_failure_at=last_failure,
            consecutive_failures=failures,
            consecutive_degraded=degraded,
            consecutive_successes=successes,
            last_result=evaluation.result,
            last_metrics_json=json.dumps(evaluation.metrics, ensure_ascii=False, sort_keys=True),
            updated_at=finished,
        ),
    )

    for finding in evaluation.findings:
        existing = repo.load_finding_by_dedupe(
            database, target_id=int(target.id), dedupe_key=finding.dedupe_key
        )
        if existing is None:
            saved = repo.save_finding(
                database,
                InfraFinding(
                    id=None,
                    target_id=int(target.id),
                    check_id=check.id,
                    kind=finding.kind,
                    severity_hint=finding.severity_hint,
                    summary=finding.summary,
                    details_json=json.dumps(finding.details, ensure_ascii=False),
                    dedupe_key=finding.dedupe_key,
                    created_at=finished,
                    notified_at=None,
                ),
            )
            repo.insert_audit(
                database,
                target_id=int(target.id),
                check_id=check.id,
                outcome=f"finding:{finding.kind}",
                detail=finding.summary,
                now=finished,
            )
            target_finding = saved
        else:
            target_finding = existing

        if notifier is not None and target_finding.notified_at is None:
            try:
                notifier.notify(
                    source="infra-monitoring",
                    priority=finding.severity_hint,
                    title=f"{finding.kind.title()}: {finding.summary}",
                    message=finding.summary,
                    dedupe_key=finding.dedupe_key,
                    adapters=("discord",),
                    recipient="default",
                    now=finished,
                )
                repo.mark_finding_notified(database, int(target_finding.id), now=finished)
            except Exception:  # noqa: BLE001
                logger.exception("event=infra_monitor.notify_error target_id=%s", target.id)

    if evaluation.result == "failed":
        delay = _backoff_seconds(max(1, failures), int(target.interval_seconds))
    elif evaluation.result == "degraded":
        delay = max(int(target.interval_seconds), 60)
    else:
        delay = max(int(target.interval_seconds), 30)
    next_run_at = _add_seconds(finished, delay)
    released = repo.release_target_claim(
        database,
        target_id=int(target.id),
        next_run_at=next_run_at,
        now=finished,
        last_status=evaluation.status,
        worker_id=worker_id,
    )
    if released is None or released.lease_owner is not None:
        logger.warning(
            "event=infra_monitor.release_not_owned target_id=%s worker_id=%s",
            target.id,
            worker_id,
        )
    repo.insert_audit(
        database,
        target_id=int(target.id),
        check_id=check.id,
        outcome="check_completed",
        detail=f"result={evaluation.result} status={evaluation.status} next_run_at={next_run_at}",
        now=finished,
    )
