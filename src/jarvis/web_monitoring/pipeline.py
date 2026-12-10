"""Single-monitor processing pipeline for web monitoring."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from jarvis.analysis.ollama import OllamaClient
from jarvis.analysis.web_monitoring import WebMonitoringAnalyzer
from jarvis.core.logging import get_logger
from jarvis.core.redaction import redact_text
from jarvis.database.database import Database
from jarvis.notifications.models import Priority
from jarvis.notifications.service import NotificationEngine

from . import repository as repo
from .diff import diff_content
from .extractor import ExtractedContent, extract_content
from .fetcher import FetchLimitError, fetch_url
from .models import WebCheck, WebFinding, WebMonitorState
from .robots import RobotsPolicy
from .safety import WebSafetyError
from .service import enqueue_findings, evaluate_check

logger = get_logger("jarvis.web_monitoring.pipeline")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _add_seconds(stamp: str, seconds: float) -> str:
    base = datetime.fromisoformat(stamp)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return (base.astimezone(UTC) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _backoff_seconds(failures: int, interval_seconds: int) -> float:
    base = min(max(interval_seconds, 60), 300)
    exp = min(max(failures - 1, 0), 5)
    delay = min(3600.0, base * (2**exp))
    return delay + random.uniform(0, min(30.0, delay / 10))


_PRIORITY_RANK = {Priority.P3: 1, Priority.P2: 2, Priority.P1: 3}


def _priority_from_severity(severity: str) -> Priority:
    if severity == "critical":
        return Priority.P1
    if severity in {"high", "medium"}:
        return Priority.P2
    return Priority.P3


def _classify_error(exc: Exception) -> tuple[str, str, bool, bool]:
    msg = redact_text(" ".join(str(exc).split()))[:200] or type(exc).__name__
    if isinstance(exc, WebSafetyError):
        low = msg.lower()
        blocked = "not allowed" in low or "blocked" in low or "unsafe" in low
        return ("ssrf_blocked" if blocked else "policy_error"), msg, False, True
    if isinstance(exc, FetchLimitError):
        low = msg.lower()
        if "too many redirects" in low:
            return "redirect_limit", msg, False, False
        return "fetch_limit", msg, False, False
    name = type(exc).__name__.lower()
    low = msg.lower()
    if "timeout" in name or "timed out" in low:
        return "timeout", msg, True, False
    if "ssl" in name or "cert" in low or "tls" in low:
        return "tls_error", msg, False, False
    if (
        "gaierror" in name
        or "dns" in low
        or "resolution" in low
        or "name or service not known" in low
    ):
        return "dns_error", msg, True, False
    if "conn" in name or "socket" in name or "network" in name or "reset" in low:
        return "network_error", msg, True, False
    return "fetch_error", msg, False, False


def process_monitor(
    database: Database,
    monitor: Any,
    *,
    worker_id: str,
    notifier: NotificationEngine | None,
    robots_policy: RobotsPolicy | None = None,
    max_attempts: int = 3,
    lease_seconds: int = 120,
    ollama_client: OllamaClient | None = None,
) -> None:
    robots = robots_policy or RobotsPolicy(
        user_agent=getattr(monitor, "user_agent", "JarvisWebMonitor/1.0")
    )
    state = repo.load_monitor_state(database, int(monitor.id))
    analyzer = WebMonitoringAnalyzer(database, client=ollama_client)
    started = _now()
    http_status = None
    latency_ms = None
    content_hash = None
    error_kind = None
    error_detail = None
    diff = None
    extracted = None
    blocked = False
    check_ok = False

    try:
        allowed, reason = robots.is_allowed(
            monitor.url,
            timeout_seconds=min(float(monitor.timeout_seconds), 10.0),
            max_bytes=65536,
        )
        if not allowed:
            blocked = True
            error_kind = "robots_disallowed"
            error_detail = redact_text(reason)[:200]
        else:
            for attempt in range(1, max(1, max_attempts) + 1):
                try:
                    repo.renew_monitor_lease(
                        database,
                        monitor_id=int(monitor.id),
                        worker_id=worker_id,
                        lease_seconds=lease_seconds,
                    )
                    fetch = fetch_url(
                        monitor.url,
                        timeout_seconds=float(monitor.timeout_seconds),
                        max_bytes=int(monitor.max_bytes),
                        max_redirects=int(monitor.max_redirects),
                        allow_cross_host_redirects=False,
                        user_agent=repo._safe_detail(
                            getattr(monitor, "user_agent", "JarvisWebMonitor/1.0"), 200
                        )
                        or "JarvisWebMonitor/1.0",
                    )
                    http_status = fetch.status_code
                    latency_ms = fetch.elapsed_ms
                    extracted = extract_content(
                        fetch.body,
                        url=fetch.final_url,
                        content_type=fetch.headers.get("content-type"),
                        max_bytes=int(monitor.max_bytes),
                    )
                    content_hash = extracted.content_hash
                    prev_extracted = None
                    if state and state.last_snapshot_excerpt and state.last_content_hash:
                        prev_extracted = ExtractedContent(
                            url=monitor.url,
                            title=None,
                            normalized_text=state.last_snapshot_excerpt,
                            content_hash=state.last_content_hash,
                            excerpt=state.last_snapshot_excerpt,
                            truncated=False,
                        )
                    diff = diff_content(prev_extracted, extracted)
                    if (
                        monitor.expected_status_min
                        <= fetch.status_code
                        <= monitor.expected_status_max
                    ):
                        check_ok = True
                        error_kind = None
                        error_detail = None
                    else:
                        check_ok = False
                        error_kind = "http_status"
                        error_detail = f"unexpected status {fetch.status_code}"
                    break
                except Exception as exc:  # noqa: BLE001
                    kind, detail, retryable, is_blocked = _classify_error(exc)
                    error_kind = kind
                    error_detail = detail
                    blocked = is_blocked
                    if is_blocked or not retryable or attempt >= max_attempts:
                        break
    except Exception as exc:  # noqa: BLE001
        kind, detail, _retryable, is_blocked = _classify_error(exc)
        error_kind = kind
        error_detail = detail
        blocked = is_blocked

    finished = _now()
    evaluation = evaluate_check(
        monitor=monitor,
        previous_state=state,
        previous_status=monitor.last_status,
        check_ok=check_ok,
        http_status=http_status,
        latency_ms=latency_ms,
        content_hash=content_hash,
        diff=diff,
        error_kind=error_kind,
        error_detail=error_detail,
        blocked=blocked,
        now=finished,
    )

    if not repo.monitor_lease_owned(
        database, monitor_id=int(monitor.id), worker_id=worker_id, now=finished
    ):
        logger.warning(
            "event=web_monitor.lease_lost monitor_id=%s worker_id=%s outcome=discard_results",
            monitor.id,
            worker_id,
        )
        return

    check = repo.save_check(
        database,
        WebCheck(
            id=None,
            monitor_id=int(monitor.id),
            started_at=started,
            finished_at=finished,
            result=evaluation.result,
            http_status=http_status,
            latency_ms=latency_ms,
            final_url=monitor.url,
            content_hash=content_hash,
            content_length=len(extracted.normalized_text) if extracted else None,
            error_kind=evaluation.error_kind,
            error_detail=evaluation.error_detail,
            response_fingerprint=None,
            worker_id=worker_id,
            attempt=1,
        ),
    )

    prev_failures = state.consecutive_failures if state else 0
    prev_successes = state.consecutive_successes if state else 0
    if evaluation.result in {"ok", "changed"}:
        failures = 0
        successes = prev_successes + 1
        last_success = finished
        last_failure = state.last_failure_at if state else None
    else:
        failures = prev_failures + 1
        successes = 0
        last_success = state.last_success_at if state else None
        last_failure = finished

    repo.upsert_monitor_state(
        database,
        WebMonitorState(
            monitor_id=int(monitor.id),
            last_check_at=finished,
            last_success_at=last_success,
            last_failure_at=last_failure,
            consecutive_failures=failures,
            consecutive_successes=successes,
            last_http_status=http_status,
            last_latency_ms=latency_ms,
            last_error=evaluation.error_detail,
            last_content_hash=content_hash
            if content_hash is not None
            else (state.last_content_hash if state else None),
            last_etag=state.last_etag if state else None,
            last_modified=state.last_modified if state else None,
            last_snapshot_excerpt=(
                extracted.excerpt if extracted else (state.last_snapshot_excerpt if state else None)
            ),
            updated_at=finished,
        ),
    )

    for finding in evaluation.findings:
        existing = repo.load_finding_by_dedupe(
            database, monitor_id=int(monitor.id), dedupe_key=finding.dedupe_key
        )
        if existing is None:
            saved = repo.save_finding(
                database,
                WebFinding(
                    id=None,
                    monitor_id=int(monitor.id),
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
                monitor_id=int(monitor.id),
                check_id=check.id,
                outcome=f"finding:{finding.kind}",
                detail=finding.summary,
                now=finished,
            )
            target = saved
        else:
            target = existing

        # Incident analysis (WP-10B): analyze finding before notification.
        analysis = None
        if notifier is not None and target.notified_at is None:
            analysis = analyzer.analyze_finding(
                finding_id=int(target.id),
                monitor_id=int(monitor.id),
                monitor_name=monitor.name,
                monitor_url=monitor.url,
                finding_kind=finding.kind,
                finding_summary=finding.summary,
                finding_details=finding.details,
                previous_status=monitor.last_status,
                http_status=http_status,
                content_hash=content_hash,
                error_kind=evaluation.error_kind,
                error_detail=evaluation.error_detail,
            )

        if notifier is not None and target.notified_at is None:
            try:
                effective_finding = finding
                if analysis is not None and analysis.requires_human_attention:
                    analyzed_priority = _priority_from_severity(analysis.severity)
                    if (
                        _PRIORITY_RANK[analyzed_priority]
                        > _PRIORITY_RANK[finding.priority]
                    ):
                        effective_finding = replace(finding, priority=analyzed_priority)
                enqueue_findings(notifier, findings=[effective_finding], now=finished)
                repo.mark_finding_notified(database, int(target.id), now=finished)
            except Exception:  # noqa: BLE001
                logger.exception("event=web_monitor.notify_error monitor_id=%s", monitor.id)

    if evaluation.result in {"failed"} and not blocked:
        delay = _backoff_seconds(failures, int(monitor.interval_seconds))
    elif blocked:
        delay = max(int(monitor.interval_seconds), 300)
    else:
        delay = max(int(monitor.interval_seconds), 60)
    next_run_at = _add_seconds(finished, delay)
    released = repo.release_monitor_claim(
        database,
        monitor_id=int(monitor.id),
        next_run_at=next_run_at,
        now=finished,
        last_status=evaluation.last_status,
        worker_id=worker_id,
    )
    if released is None or released.lease_owner is not None:
        logger.warning(
            "event=web_monitor.release_not_owned monitor_id=%s worker_id=%s", monitor.id, worker_id
        )
    repo.insert_audit(
        database,
        monitor_id=int(monitor.id),
        check_id=check.id,
        outcome="check_completed",
        detail=f"result={evaluation.result} next_run_at={next_run_at}",
        now=finished,
    )
