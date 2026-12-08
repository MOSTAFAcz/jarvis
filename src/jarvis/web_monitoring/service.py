"""Evaluation logic for web monitoring (no HTTP, no DB persistence)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jarvis.notifications.models import Priority

from .diff import ContentDiff
from .models import WebMonitor, WebMonitorState


@dataclass(frozen=True)
class FindingPlan:
    kind: str
    severity_hint: str
    priority: Priority
    summary: str
    details: dict[str, Any]
    dedupe_key: str


@dataclass(frozen=True)
class Evaluation:
    monitor_id: int
    result: str  # ok/changed/failed/blocked
    last_status: str  # up/down/changed/blocked/unknown
    http_status: int | None
    latency_ms: int | None
    content_hash: str | None
    error_kind: str | None
    error_detail: str | None
    findings: tuple[FindingPlan, ...]
    notifications: tuple[FindingPlan, ...]


def _priority_for(kind: str) -> Priority:
    if kind == "outage":
        return Priority.P1
    if kind in {"recovered", "content_changed", "status_changed", "timeout"}:
        return Priority.P2
    return Priority.P3


def _severity_for(priority: Priority) -> str:
    return priority.value


def evaluate_check(
    *,
    monitor: WebMonitor,
    previous_state: WebMonitorState | None,
    previous_status: str | None = None,
    check_ok: bool,
    http_status: int | None,
    latency_ms: int | None,
    content_hash: str | None,
    diff: ContentDiff | None,
    error_kind: str | None = None,
    error_detail: str | None = None,
    blocked: bool = False,
    now: str,
) -> Evaluation:
    """Pure evaluation: decides state/findings/notifications. No side effects."""
    prev_status = previous_status or monitor.last_status or "unknown"
    prev_failures = previous_state.consecutive_failures if previous_state is not None else 0
    prev_success = previous_state.last_success_at if previous_state is not None else None
    prev_failure = previous_state.last_failure_at if previous_state is not None else None

    findings: list[FindingPlan] = []

    if blocked:
        dedupe = f"web:{monitor.id}:blocked:{error_kind or 'policy'}"
        findings.append(
            FindingPlan(
                kind="blocked_by_policy",
                severity_hint=_severity_for(Priority.P3),
                priority=Priority.P3,
                summary=f"Monitor blocked by policy: {monitor.name}",
                details={"monitor_id": monitor.id, "url": monitor.url, "error_kind": error_kind},
                dedupe_key=dedupe,
            )
        )
        return Evaluation(
            monitor_id=int(monitor.id or 0),
            result="blocked",
            last_status="blocked",
            http_status=http_status,
            latency_ms=latency_ms,
            content_hash=content_hash,
            error_kind=error_kind,
            error_detail=error_detail,
            findings=tuple(findings),
            notifications=tuple(findings),  # P3, outbox/cooldown handles noise
        )

    if not check_ok:
        kind = "timeout" if error_kind == "timeout" else "outage"
        # only emit outage finding on transition into down/unknown->down
        transitioned = prev_status != "down"
        incident_key = prev_success or prev_failure or "initial"
        dedupe = f"web:{monitor.id}:{kind}:{incident_key}"
        if transitioned:
            findings.append(
                FindingPlan(
                    kind=kind,
                    severity_hint=_severity_for(_priority_for(kind)),
                    priority=_priority_for(kind),
                    summary=f"Monitor down: {monitor.name}",
                    details={
                        "monitor_id": monitor.id,
                        "url": monitor.url,
                        "http_status": http_status,
                        "error_kind": error_kind,
                        "previous_status": prev_status,
                    },
                    dedupe_key=dedupe,
                )
            )
        return Evaluation(
            monitor_id=int(monitor.id or 0),
            result="failed",
            last_status="down",
            http_status=http_status,
            latency_ms=latency_ms,
            content_hash=content_hash,
            error_kind=error_kind,
            error_detail=error_detail,
            findings=tuple(findings),
            notifications=tuple(findings),
        )

    # success path
    # recovery
    if prev_status == "down":
        incident_key = prev_failure or prev_success or "initial"
        findings.append(
            FindingPlan(
                kind="recovered",
                severity_hint=_severity_for(Priority.P2),
                priority=Priority.P2,
                summary=f"Monitor recovered: {monitor.name}",
                details={
                    "monitor_id": monitor.id,
                    "url": monitor.url,
                    "http_status": http_status,
                    "previous_failures": prev_failures,
                },
                dedupe_key=f"web:{monitor.id}:recovered:{incident_key}",
            )
        )

    # status change (within up states)
    prev_http = previous_state.last_http_status if previous_state is not None else None
    if prev_http is not None and http_status is not None and prev_http != http_status:
        findings.append(
            FindingPlan(
                kind="status_changed",
                severity_hint=_severity_for(Priority.P2),
                priority=Priority.P2,
                summary=f"Monitor status changed: {monitor.name}",
                details={
                    "monitor_id": monitor.id,
                    "url": monitor.url,
                    "old_http_status": prev_http,
                    "new_http_status": http_status,
                },
                dedupe_key=f"web:{monitor.id}:status:{prev_http}:{http_status}",
            )
        )

    content_changed = bool(diff and diff.changed and diff.old_hash is not None)
    if content_changed and diff is not None:
        findings.append(
            FindingPlan(
                kind="content_changed",
                severity_hint=_severity_for(Priority.P2),
                priority=Priority.P2,
                summary=f"Monitor content changed: {monitor.name}",
                details={
                    "monitor_id": monitor.id,
                    "url": monitor.url,
                    "old_hash": diff.old_hash,
                    "new_hash": diff.new_hash,
                    "summary": diff.summary,
                },
                dedupe_key=f"web:{monitor.id}:content:{diff.old_hash}:{diff.new_hash}",
            )
        )

    result = "changed" if content_changed else "ok"
    last_status = "changed" if content_changed else "up"
    return Evaluation(
        monitor_id=int(monitor.id or 0),
        result=result,
        last_status=last_status,
        http_status=http_status,
        latency_ms=latency_ms,
        content_hash=content_hash,
        error_kind=None,
        error_detail=None,
        findings=tuple(findings),
        notifications=tuple(findings),
    )


def enqueue_findings(
    notifier: Any,
    *,
    findings: tuple[FindingPlan, ...] | list[FindingPlan],
    source: str = "web-monitoring",
    adapters: list[str] | tuple[str, ...] = ("discord",),
    now: str | None = None,
) -> list[Any]:
    """Thin integration layer over existing NotificationEngine."""
    created = []
    for finding in findings:
        notification = notifier.notify(
            source=source,
            priority=finding.priority,
            title=finding.summary[:200],
            message=_message_for(finding),
            dedupe_key=finding.dedupe_key,
            adapters=list(adapters),
            now=now,
        )
        if notification is not None:
            created.append(notification)
    return created


def _message_for(finding: FindingPlan) -> str:
    details = finding.details
    lines = [finding.summary]
    for key in (
        "url",
        "http_status",
        "error_kind",
        "old_http_status",
        "new_http_status",
        "summary",
    ):
        if key in details and details[key] is not None:
            lines.append(f"{key}: {details[key]}")
    lines.append("Human review required; no automatic action was taken.")
    return "\n".join(lines)[:2000]
