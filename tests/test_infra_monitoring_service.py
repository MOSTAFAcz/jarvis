from __future__ import annotations

from dataclasses import replace

from jarvis.infra_monitoring.collectors import ProbeResult
from jarvis.infra_monitoring.models import InfraTarget, InfraTargetState
from jarvis.infra_monitoring.service import evaluate_probe
from jarvis.notifications.models import Priority


def _target(**overrides: object) -> InfraTarget:
    base = InfraTarget(
        id=1,
        name="gateway",
        kind="tcp",
        address="192.168.1.1",
        port=443,
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5.0,
        failure_threshold=2,
        thresholds_json="{}",
        next_run_at="2026-12-08T00:00:00.000+00:00",
        last_status="unknown",
        created_at="2026-12-08T00:00:00.000+00:00",
        updated_at="2026-12-08T00:00:00.000+00:00",
    )
    return replace(base, **overrides)


def _state(**overrides: object) -> InfraTargetState:
    base = InfraTargetState(
        target_id=1,
        last_check_at=None,
        last_success_at=None,
        last_failure_at=None,
        consecutive_failures=0,
        consecutive_degraded=0,
        consecutive_successes=0,
        last_result=None,
        last_metrics_json=None,
        updated_at="2026-12-08T00:00:00.000+00:00",
    )
    return replace(base, **overrides)


def test_failed_first_probe_stays_unknown() -> None:
    t = _target()
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")
    e = evaluate_probe(t, None, bad, "t1")
    assert e.status == "unknown"
    assert e.result == "failed"
    assert e.findings == []


def test_two_failures_reach_down_and_outage() -> None:
    t = _target(failure_threshold=2)
    bad = ProbeResult(ok=False, error_kind="network_error", error_detail="refused")
    e1 = evaluate_probe(t, None, bad, "t1")
    assert e1.status == "unknown"
    assert e1.findings == []

    st = _state(consecutive_failures=1, last_failure_at="t1")
    e2 = evaluate_probe(t, st, bad, "t2")
    assert e2.status == "down"
    assert len(e2.findings) == 1
    assert e2.findings[0].kind == "outage"
    assert e2.findings[0].severity_hint == Priority.P1


def test_recovery_notifies_and_resets() -> None:
    t = _target(last_status="down")
    st = _state(consecutive_failures=2, last_failure_at="t2", last_result="failed")
    okp = ProbeResult(ok=True)
    e = evaluate_probe(t, st, okp, "t3")
    assert e.status == "up"
    assert e.result == "ok"
    assert len(e.findings) == 1
    assert e.findings[0].kind == "recovered"
    assert e.findings[0].severity_hint == Priority.P2


def test_degraded_threshold_finding() -> None:
    t = _target(kind="host", address="local", port=None, failure_threshold=2)
    st = _state(consecutive_degraded=1, last_result="degraded")
    deg = ProbeResult(ok=True, degraded=True, error_kind="threshold", error_detail="cpu_percent", metrics={"breaches": ["cpu_percent"]}) # noqa: E501
    e = evaluate_probe(t, st, deg, "t1")
    assert e.status == "degraded"
    assert e.result == "degraded"
    assert len(e.findings) == 1
    assert e.findings[0].kind == "threshold"
    assert e.findings[0].severity_hint == Priority.P2


def test_unavailable_probe_no_status_change() -> None:
    t = _target(last_status="down")
    st = _state(consecutive_failures=2, last_result="failed")
    un = ProbeResult(ok=False, unavailable=True, error_kind="probe_unavailable")
    e = evaluate_probe(t, st, un, "t1")
    assert e.status == "down"
    assert e.result == "unknown"
    assert e.findings == []
