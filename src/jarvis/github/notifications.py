"""Map GitHub incidents and local analysis results to Notification Core priorities."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jarvis.core.redaction import redact_text
from jarvis.notifications.models import Priority

_PRIORITY_RANK = {Priority.P3: 1, Priority.P2: 2, Priority.P1: 3}
_CRITICAL_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled", "action_required"})
_ATTENTION_ACTIONS = frozenset({"opened", "reopened", "created"})


def _clean(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def analysis_priority(analysis: Any | None) -> Priority | None:
    if analysis is None:
        return None
    severity = _clean(getattr(analysis, "severity", ""), 16).lower()
    attention = bool(getattr(analysis, "requires_human_attention", False))
    if severity == "critical" or attention:
        return Priority.P1
    if severity == "high":
        return Priority.P2
    if severity in {"medium", "low"}:
        return Priority.P3
    return None


def fallback_priority(
    *, event: str, action: str | None, context: Mapping[str, Any]
) -> Priority:
    if event == "workflow_run":
        run = context.get("workflow_run")
        if isinstance(run, Mapping):
            conclusion = _clean(run.get("conclusion"), 32).lower()
            status = _clean(run.get("status"), 32).lower()
            if conclusion in _CRITICAL_CONCLUSIONS or status in _CRITICAL_CONCLUSIONS:
                return Priority.P1
            if conclusion == "success":
                return Priority.P3
        return Priority.P2
    if (
        event in {"issues", "pull_request", "issue_comment"}
        and _clean(action, 32).lower() in _ATTENTION_ACTIONS
    ):
        return Priority.P2
    return Priority.P3


def incident_priority(
    *, event: str, action: str | None, context: Mapping[str, Any], analysis: Any | None
) -> Priority:
    baseline = fallback_priority(event=event, action=action, context=context)
    detected = analysis_priority(analysis)
    if detected is None or _PRIORITY_RANK[detected] <= _PRIORITY_RANK[baseline]:
        return baseline
    return detected


def is_higher(candidate: Priority, current: Priority | None) -> bool:
    return current is None or _PRIORITY_RANK[candidate] > _PRIORITY_RANK[current]


def dedupe_key(delivery_id: str) -> str:
    return f"github:{_clean(delivery_id, 180)}"


def api_failure_dedupe_key(*, event: str, repository: str | None) -> str:
    return (
        f"github-api:{_clean(event, 32) or 'unknown'}:"
        f"{_clean(repository, 120) or 'unknown'}"
    )


def api_failure_notification_text(
    *,
    delivery_id: str,
    event: str,
    action: str | None,
    repository: str | None,
) -> tuple[str, str]:
    title = (
        f"GitHub API context unavailable: "
        f"{_clean(repository, 120) or 'unknown repository'}"
    )
    lines = [
        f"delivery={_clean(delivery_id, 120)}",
        f"event={_clean(event, 32)} action={_clean(action, 32) or 'none'}",
        f"repository={_clean(repository, 120) or 'unknown'}",
        "context fetch failed; incident status is unknown",
        "no automatic incident conclusion was made",
        "Human review required; no automatic action was taken.",
    ]
    return _clean(title, 200), redact_text("\n".join(lines))[:2000]


def notification_text(
    *,
    delivery_id: str,
    event: str,
    action: str | None,
    repository: str | None,
    analysis: Any | None,
) -> tuple[str, str]:
    title = f"GitHub {_clean(event, 32)}: {_clean(repository, 120) or 'unknown repository'}"
    lines = [
        f"delivery={_clean(delivery_id, 120)}",
        f"event={_clean(event, 32)} action={_clean(action, 32) or 'none'}",
        f"repository={_clean(repository, 120) or 'unknown'}",
        "Human review required; no automatic action was taken.",
    ]
    if analysis is not None:
        severity = _clean(getattr(analysis, "severity", ""), 16) or "unknown"
        confidence = getattr(analysis, "confidence", None)
        confidence_text = f" confidence={_clean(confidence, 8)}" if confidence is not None else ""
        lines.append(f"analysis severity={severity}{confidence_text}")
        summary = _clean(getattr(analysis, "summary", ""), 500)
        if summary:
            lines.append(f"summary: {summary}")
        attention = bool(getattr(analysis, "requires_human_attention", False))
        if attention:
            lines.append("requires_human_attention=true")
        steps = getattr(analysis, "recommended_steps", ())
        if isinstance(steps, (tuple, list)):
            recommended = "; ".join(_clean(step, 160) for step in list(steps)[:3])
            if recommended:
                lines.append(f"recommended: {recommended}")
    return _clean(title, 200), redact_text("\n".join(lines))[:2000]


__all__ = [
    "analysis_priority",
    "api_failure_dedupe_key",
    "api_failure_notification_text",
    "dedupe_key",
    "fallback_priority",
    "incident_priority",
    "is_higher",
    "notification_text",
]
