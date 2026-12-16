"""Finding evaluation and outbox enqueuing for infrastructure monitoring."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jarvis.notifications.models import Priority

from .collectors import ProbeResult
from .models import InfraTarget, InfraTargetState

KIND_PRIORITY = {
    "outage": Priority.P1,
    "service_down": Priority.P1,
    "recovered": Priority.P2,
    "threshold": Priority.P2,
    "degraded": Priority.P2,
    "dns_failure": Priority.P2,
    "service_up": Priority.P2,
    "probe_unavailable": Priority.P3,
}


@dataclass(frozen=True)
class FindingPlan:
    kind: str
    severity_hint: str
    summary: str
    details: dict[str, object]
    dedupe_key: str


@dataclass(frozen=True)
class Evaluation:
    status: str
    result: str
    findings: list[FindingPlan]
    latency_ms: int | None
    error_kind: str | None
    error_detail: str | None
    metrics: dict[str, object]


def _priority_for(kind: str) -> Priority:
    return KIND_PRIORITY.get(kind, Priority.P3)


def _plan(
    *,
    kind: str,
    summary: str,
    details: dict[str, object],
    dedupe_key: str,
    status: str,
) -> tuple[str, FindingPlan]:
    return status, FindingPlan(
        kind=kind,
        severity_hint=_priority_for(kind),
        summary=summary,
        details=details,
        dedupe_key=dedupe_key,
    )


def _failure_kind(target: InfraTarget) -> str:
    return "service_down" if target.kind == "service" else "outage"


def evaluate_probe(
    target: InfraTarget,
    previous_state: InfraTargetState | None,
    probe: ProbeResult,
    now: str,
) -> Evaluation:
    """Evaluate a probe result against previous state, producing status and findings."""
    if probe.unavailable:
        return Evaluation(
            status=target.last_status,
            result="unknown",
            findings=[],
            latency_ms=None,
            error_kind=probe.error_kind,
            error_detail=probe.error_detail,
            metrics=probe.metrics,
        )

    failures = previous_state.consecutive_failures if previous_state else 0
    degraded = previous_state.consecutive_degraded if previous_state else 0
    successes = previous_state.consecutive_successes if previous_state else 0

    if probe.degraded:
        failures = 0
        degraded = (degraded + 1) if previous_state else 1
        status = "degraded"
        findings = []
        if degraded >= target.failure_threshold:
            findings.append(
                FindingPlan(
                    kind="threshold",
                    severity_hint=_priority_for("threshold"),
                    summary=f"{target.name} threshold breached",
                    details=probe.metrics,
                    dedupe_key=f"infra:{target.id}:threshold",
                )
            )
        return Evaluation(
            status=status,
            result="degraded",
            findings=findings,
            latency_ms=probe.latency_ms,
            error_kind=probe.error_kind,
            error_detail=probe.error_detail,
            metrics=probe.metrics,
        )

    if probe.ok:
        successes += 1
        failures = 0
        degraded = 0
        previous_status = previous_state.last_result if previous_state else "unknown"
        status = "up"
        findings = []
        if previous_status in {"down", "failed"}:
            findings.append(
                FindingPlan(
                    kind="recovered",
                    severity_hint=_priority_for("recovered"),
                    summary=f"{target.name} recovered",
                    details=probe.metrics,
                    dedupe_key=f"infra:{target.id}:recovered",
                )
            )
        elif previous_status == "degraded":
            findings.append(
                FindingPlan(
                    kind="service_up",
                    severity_hint=_priority_for("service_up"),
                    summary=f"{target.name} restored",
                    details=probe.metrics,
                    dedupe_key=f"infra:{target.id}:service_up",
                )
            )
        return Evaluation(
            status=status,
            result="ok",
            findings=findings,
            latency_ms=probe.latency_ms,
            error_kind=None,
            error_detail=None,
            metrics=probe.metrics,
        )

    # probe ok=False, result=failed
    failures += 1
    degraded = 0
    previous_status = previous_state.last_result if previous_state else "unknown"
    status = (
        "down"
        if failures >= target.failure_threshold
        else (previous_state.last_result if previous_state else "unknown")
    )
    findings = []
    if status == "down":
        findings.append(
            FindingPlan(
                kind=_failure_kind(target),
                severity_hint=_priority_for(_failure_kind(target)),
                summary=f"{target.name} is down",
                details=probe.metrics,
                dedupe_key=f"infra:{target.id}:{_failure_kind(target)}",
            )
        )
    return Evaluation(
        status=status,
        result="failed",
        findings=findings,
        latency_ms=probe.latency_ms,
        error_kind=probe.error_kind,
        error_detail=probe.error_detail,
        metrics=probe.metrics,
    )


def counters_after(
    previous_state: InfraTargetState | None,
    evaluation: Evaluation,
    probe: ProbeResult,
    now: str,
) -> tuple[int, int, int, str | None, str | None]:
    failures = previous_state.consecutive_failures if previous_state else 0
    degraded = previous_state.consecutive_degraded if previous_state else 0
    successes = previous_state.consecutive_successes if previous_state else 0
    last_success = previous_state.last_success_at if previous_state else None
    last_failure = previous_state.last_failure_at if previous_state else None

    if evaluation.result == "ok":
        failures = 0
        degraded = 0
        successes = (successes + 1) if previous_state else 1
        last_success = now
        last_failure = None
    elif evaluation.result == "degraded":
        failures = 0
        degraded = (degraded + 1) if previous_state else 1
        last_success = None
        last_failure = None
    elif evaluation.result == "unknown":
        # Unavailable probes do not count as failures; preserve existing counters
        pass
    else:
        failures = (failures + 1) if previous_state else 1
        degraded = 0
        last_success = None
        last_failure = now
    return failures, degraded, successes, last_success, last_failure


def enqueue_findings(
    notifier: Any,
    findings: list[FindingPlan],
    now: str,
) -> None:
    """Best-effort notification via NotificationEngine; caller marks notified."""
    from jarvis.notifications.service import NotificationEngine

    if not isinstance(notifier, NotificationEngine):
        return
    for finding in findings:
        try:
            notifier.notify(
                source="infra-monitoring",
                priority=finding.severity_hint,
                title=f"{finding.kind.title()}: {finding.summary}",
                message=finding.summary,
                dedupe_key=finding.dedupe_key,
                adapters=("discord",),
                recipient="default",
            )
        except Exception:  # noqa: BLE001
            pass
