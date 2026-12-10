"""SQLite repository for web monitoring (no network/worker logic)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from jarvis.core.redaction import redact_text
from jarvis.database.database import Database

from .models import WebCheck, WebFinding, WebMonitor, WebMonitorState

_SAFE_TEXT = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:/@=- ")
_MODES = frozenset({"availability", "content", "selector"})
_RESULTS = frozenset({"ok", "changed", "failed", "blocked"})
_KINDS = frozenset(
    {"outage", "recovered", "content_changed", "status_changed", "timeout", "blocked_by_policy"}
)
_SEVERITIES = frozenset({"P1", "P2", "P3"})
_STATUSES = frozenset({"unknown", "up", "down", "changed", "blocked"})


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def timestamp(value: datetime | str | None = None) -> str:
    moment = datetime.now(UTC) if value is None else value
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def _safe_text(value: object, limit: int) -> str | None:
    if value is None:
        return None
    text = redact_text(" ".join(str(value).split()))
    if not text or len(text) > limit:
        return None
    if not all(ch in _SAFE_TEXT for ch in text):
        # allow broader unicode for names/summaries but keep control chars out
        if any(ord(ch) < 32 for ch in text):
            return None
    return text


def _safe_detail(value: object, limit: int = 500) -> str | None:
    if value is None:
        return None
    text = redact_text(" ".join(str(value).split()))
    if not text:
        return None
    return text[:limit]


def _json_text(value: str, name: str) -> str:
    try:
        json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    return value


def _monitor_row(row: Mapping[str, Any]) -> WebMonitor:
    keys = set(row.keys())
    return WebMonitor(
        id=int(row["id"]),
        name=str(row["name"]),
        url=str(row["url"]),
        enabled=bool(row["enabled"]),
        mode=str(row["mode"]),
        selector=str(row["selector"]) if row["selector"] is not None else None,
        interval_seconds=int(row["interval_seconds"]),
        timeout_seconds=float(row["timeout_seconds"]),
        expected_status_min=int(row["expected_status_min"]),
        expected_status_max=int(row["expected_status_max"]),
        max_bytes=int(row["max_bytes"]),
        max_redirects=int(row["max_redirects"]),
        headers_json=str(row["headers_json"]),
        content_hash_algo=str(row["content_hash_algo"]),
        next_run_at=str(row["next_run_at"]),
        last_status=str(row["last_status"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        lease_until=str(row["lease_until"])
        if "lease_until" in keys and row["lease_until"] is not None
        else None,
        lease_owner=str(row["lease_owner"])
        if "lease_owner" in keys and row["lease_owner"] is not None
        else None,
    )


def _state_row(row: Mapping[str, Any]) -> WebMonitorState:
    return WebMonitorState(
        monitor_id=int(row["monitor_id"]),
        last_check_at=str(row["last_check_at"]) if row["last_check_at"] is not None else None,
        last_success_at=str(row["last_success_at"]) if row["last_success_at"] is not None else None,
        last_failure_at=str(row["last_failure_at"]) if row["last_failure_at"] is not None else None,
        consecutive_failures=int(row["consecutive_failures"]),
        consecutive_successes=int(row["consecutive_successes"]),
        last_http_status=int(row["last_http_status"])
        if row["last_http_status"] is not None
        else None,
        last_latency_ms=int(row["last_latency_ms"]) if row["last_latency_ms"] is not None else None,
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        last_content_hash=str(row["last_content_hash"])
        if row["last_content_hash"] is not None
        else None,
        last_etag=str(row["last_etag"]) if row["last_etag"] is not None else None,
        last_modified=str(row["last_modified"]) if row["last_modified"] is not None else None,
        last_snapshot_excerpt=str(row["last_snapshot_excerpt"])
        if row["last_snapshot_excerpt"] is not None
        else None,
        updated_at=str(row["updated_at"]),
    )


def _check_row(row: Mapping[str, Any]) -> WebCheck:
    return WebCheck(
        id=int(row["id"]),
        monitor_id=int(row["monitor_id"]),
        started_at=str(row["started_at"]),
        finished_at=str(row["finished_at"]),
        result=str(row["result"]),
        http_status=int(row["http_status"]) if row["http_status"] is not None else None,
        latency_ms=int(row["latency_ms"]) if row["latency_ms"] is not None else None,
        final_url=str(row["final_url"]) if row["final_url"] is not None else None,
        content_hash=str(row["content_hash"]) if row["content_hash"] is not None else None,
        content_length=int(row["content_length"]) if row["content_length"] is not None else None,
        error_kind=str(row["error_kind"]) if row["error_kind"] is not None else None,
        error_detail=str(row["error_detail"]) if row["error_detail"] is not None else None,
        response_fingerprint=str(row["response_fingerprint"])
        if row["response_fingerprint"] is not None
        else None,
        worker_id=str(row["worker_id"]) if row["worker_id"] is not None else None,
        attempt=int(row["attempt"]),
    )


def _finding_row(row: Mapping[str, Any]) -> WebFinding:
    return WebFinding(
        id=int(row["id"]),
        monitor_id=int(row["monitor_id"]),
        check_id=int(row["check_id"]) if row["check_id"] is not None else None,
        kind=str(row["kind"]),
        severity_hint=str(row["severity_hint"]),
        summary=str(row["summary"]),
        details_json=str(row["details_json"]),
        dedupe_key=str(row["dedupe_key"]),
        created_at=str(row["created_at"]),
        notified_at=str(row["notified_at"]) if row["notified_at"] is not None else None,
    )


def _validate_monitor(m: WebMonitor) -> None:
    if not m.name.strip() or len(m.name) > 200:
        raise ValueError("name must be between 1 and 200 characters")
    if not m.url.strip() or len(m.url) > 2048:
        raise ValueError("url must be between 1 and 2048 characters")
    if m.mode not in _MODES:
        raise ValueError("invalid mode")
    if m.selector is not None and (not m.selector.strip() or len(m.selector) > 500):
        raise ValueError("selector must be 1..500 chars when set")
    if m.interval_seconds < 60:
        raise ValueError("interval_seconds must be >= 60")
    if m.timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if not (100 <= m.expected_status_min <= 599 and 100 <= m.expected_status_max <= 599):
        raise ValueError("expected status bounds must be HTTP status codes")
    if m.expected_status_min > m.expected_status_max:
        raise ValueError("expected_status_min must be <= expected_status_max")
    if m.max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if not (0 <= m.max_redirects <= 10):
        raise ValueError("max_redirects must be between 0 and 10")
    _json_text(m.headers_json, "headers_json")
    if m.content_hash_algo != "sha256":
        raise ValueError("content_hash_algo must be sha256")
    if m.last_status not in _STATUSES:
        raise ValueError("invalid last_status")


def create_monitor(database: Database, monitor: WebMonitor) -> WebMonitor:
    _validate_monitor(monitor)
    now = utc_now()
    created = monitor.created_at or now
    updated = monitor.updated_at or now
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO web_monitors (name, url, enabled, mode, selector, interval_seconds, "
            "timeout_seconds, expected_status_min, expected_status_max, max_bytes, max_redirects, "
            "headers_json, content_hash_algo, next_run_at, last_status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                monitor.name.strip(),
                monitor.url.strip(),
                int(monitor.enabled),
                monitor.mode,
                monitor.selector.strip() if monitor.selector else None,
                monitor.interval_seconds,
                monitor.timeout_seconds,
                monitor.expected_status_min,
                monitor.expected_status_max,
                monitor.max_bytes,
                monitor.max_redirects,
                monitor.headers_json,
                monitor.content_hash_algo,
                monitor.next_run_at,
                monitor.last_status,
                created,
                updated,
            ),
        )
        monitor_id = int(cursor.lastrowid)
        connection.execute(
            "INSERT OR IGNORE INTO web_monitor_state (monitor_id, updated_at) VALUES (?, ?)",
            (monitor_id, updated),
        )
        connection.commit()
    loaded = load_monitor(database, monitor_id)
    if loaded is None:
        raise RuntimeError("monitor insert did not produce a readable row")
    return loaded


def load_monitor(database: Database, monitor_id: int) -> WebMonitor | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, name, url, enabled, mode, selector, interval_seconds, "
            "timeout_seconds, expected_status_min, expected_status_max, max_bytes, "
            "max_redirects, headers_json, content_hash_algo, next_run_at, last_status, "
            "created_at, updated_at, lease_until, lease_owner "
            "FROM web_monitors WHERE id = ?",
            (monitor_id,),
        ).fetchone()
    return None if row is None else _monitor_row(row)


def list_monitors(
    database: Database, *, enabled: bool | None = None, limit: int = 100, offset: int = 0
) -> tuple[list[WebMonitor], int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    where = ""
    params: list[Any] = []
    if enabled is not None:
        where = "WHERE enabled = ?"
        params.append(int(enabled))
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM web_monitors {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT id, name, url, enabled, mode, selector, interval_seconds, "
            "timeout_seconds, expected_status_min, expected_status_max, max_bytes, "
            "max_redirects, headers_json, content_hash_algo, next_run_at, last_status, "
            "created_at, updated_at, lease_until, lease_owner "
            f"FROM web_monitors {where} ORDER BY id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_monitor_row(row) for row in rows], total


def list_due_monitors(
    database: Database, *, now: str | None = None, limit: int = 100
) -> list[WebMonitor]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    stamp = timestamp(now)
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT id, name, url, enabled, mode, selector, interval_seconds, "
            "timeout_seconds, expected_status_min, expected_status_max, max_bytes, "
            "max_redirects, headers_json, content_hash_algo, next_run_at, last_status, "
            "created_at, updated_at, lease_until, lease_owner "
            "FROM web_monitors WHERE enabled = 1 AND next_run_at <= ? "
            "AND (lease_until IS NULL OR lease_until <= ?) "
            "ORDER BY next_run_at, id LIMIT ?",
            (stamp, stamp, limit),
        ).fetchall()
    return [_monitor_row(row) for row in rows]


def claim_due_monitor(
    database: Database,
    *,
    now: str | None = None,
    worker_id: str,
    lease_seconds: float = 60.0,
) -> WebMonitor | None:
    """Atomically claim one due monitor with an explicit lease.

    ``next_run_at`` remains the schedule; ``lease_until``/``lease_owner`` prevent
    duplicate concurrent processing. Caller must finalize with
    ``release_monitor_claim()``.
    """
    if not worker_id.strip() or len(worker_id) > 128:
        raise ValueError("worker_id must be 1..128 chars")
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    stamp = timestamp(now)
    lease_until = timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=lease_seconds))
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id FROM web_monitors WHERE enabled = 1 AND next_run_at <= ? "
            "AND (lease_until IS NULL OR lease_until <= ?) "
            "ORDER BY next_run_at, id LIMIT 1",
            (stamp, stamp),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        monitor_id = int(row["id"])
        updated = connection.execute(
            "UPDATE web_monitors SET lease_until = ?, lease_owner = ?, updated_at = ? "
            "WHERE id = ? AND enabled = 1 AND next_run_at <= ? "
            "AND (lease_until IS NULL OR lease_until <= ?)",
            (lease_until, worker_id, stamp, monitor_id, stamp, stamp),
        )
        if updated.rowcount != 1:
            connection.commit()
            return None
        connection.execute(
            "INSERT INTO web_audit (monitor_id, outcome, detail, created_at) VALUES (?, ?, ?, ?)",
            (
                monitor_id,
                "claimed",
                _safe_detail(f"worker_id={worker_id} lease_until={lease_until}", 200),
                stamp,
            ),
        )
        claimed = connection.execute(
            "SELECT id, name, url, enabled, mode, selector, interval_seconds, "
            "timeout_seconds, expected_status_min, expected_status_max, max_bytes, "
            "max_redirects, headers_json, content_hash_algo, next_run_at, last_status, "
            "created_at, updated_at, lease_until, lease_owner "
            "FROM web_monitors WHERE id = ?",
            (monitor_id,),
        ).fetchone()
        connection.commit()
    return None if claimed is None else _monitor_row(claimed)


def monitor_lease_owned(
    database: Database, *, monitor_id: int, worker_id: str, now: str | None = None
) -> bool:
    stamp = timestamp(now)
    with database.connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM web_monitors WHERE id = ? AND lease_owner = ? "
            "AND lease_until IS NOT NULL AND lease_until > ?",
            (monitor_id, worker_id, stamp),
        ).fetchone()
    return row is not None


def renew_monitor_lease(
    database: Database,
    *,
    monitor_id: int,
    worker_id: str,
    lease_seconds: float = 60.0,
    now: str | None = None,
) -> bool:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    stamp = timestamp(now)
    lease_until = timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=lease_seconds))
    with database.connection() as connection:
        cur = connection.execute(
            "UPDATE web_monitors SET lease_until = ?, updated_at = ? "
            "WHERE id = ? AND lease_owner = ? AND (lease_until IS NULL OR lease_until > ?)",
            (lease_until, stamp, monitor_id, worker_id, stamp),
        )
        connection.commit()
        return cur.rowcount == 1


def release_monitor_claim(
    database: Database,
    *,
    monitor_id: int,
    next_run_at: str,
    now: str | None = None,
    last_status: str | None = None,
    worker_id: str | None = None,
) -> WebMonitor | None:
    stamp = timestamp(now)
    fields = ["next_run_at = ?", "lease_until = NULL", "lease_owner = NULL", "updated_at = ?"]
    params: list[Any] = [next_run_at, stamp]
    if last_status is not None:
        if last_status not in _STATUSES:
            raise ValueError("invalid last_status")
        fields.append("last_status = ?")
        params.append(last_status)
    where = "id = ?"
    params.append(monitor_id)
    if worker_id is not None:
        where += " AND (lease_owner = ? OR lease_owner IS NULL)"
        params.append(worker_id)
    with database.connection() as connection:
        connection.execute(f"UPDATE web_monitors SET {', '.join(fields)} WHERE {where}", params)
        connection.commit()
    return load_monitor(database, monitor_id)


def save_check(database: Database, check: WebCheck) -> WebCheck:
    if check.result not in _RESULTS:
        raise ValueError("invalid result")
    if check.attempt < 1:
        raise ValueError("attempt must be >= 1")
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO web_checks (monitor_id, started_at, finished_at, result, "
            "http_status, latency_ms, final_url, content_hash, content_length, "
            "error_kind, error_detail, response_fingerprint, worker_id, attempt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                check.monitor_id,
                check.started_at,
                check.finished_at,
                check.result,
                check.http_status,
                check.latency_ms,
                _safe_detail(check.final_url, 2048),
                check.content_hash,
                check.content_length,
                _safe_detail(check.error_kind, 64),
                _safe_detail(check.error_detail, 500),
                _safe_detail(check.response_fingerprint, 256),
                _safe_detail(check.worker_id, 128),
                check.attempt,
            ),
        )
        check_id = int(cursor.lastrowid)
        row = connection.execute(
            "SELECT id, monitor_id, started_at, finished_at, result, http_status, "
            "latency_ms, final_url, content_hash, content_length, error_kind, "
            "error_detail, response_fingerprint, worker_id, attempt "
            "FROM web_checks WHERE id = ?",
            (check_id,),
        ).fetchone()
        connection.commit()
    if row is None:
        raise RuntimeError("check insert did not produce a readable row")
    return _check_row(row)


def load_check(database: Database, check_id: int) -> WebCheck | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, monitor_id, started_at, finished_at, result, http_status, "
            "latency_ms, final_url, content_hash, content_length, error_kind, "
            "error_detail, response_fingerprint, worker_id, attempt "
            "FROM web_checks WHERE id = ?",
            (check_id,),
        ).fetchone()
    return None if row is None else _check_row(row)


def list_checks(
    database: Database,
    *,
    monitor_id: int | None = None,
    result: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[WebCheck], int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    clauses: list[str] = []
    params: list[Any] = []
    if monitor_id is not None:
        clauses.append("monitor_id = ?")
        params.append(monitor_id)
    if result is not None:
        if result not in _RESULTS:
            raise ValueError("invalid result")
        clauses.append("result = ?")
        params.append(result)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM web_checks {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT id, monitor_id, started_at, finished_at, result, http_status, "
            "latency_ms, final_url, content_hash, content_length, error_kind, "
            "error_detail, response_fingerprint, worker_id, attempt "
            f"FROM web_checks {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_check_row(row) for row in rows], total


def upsert_monitor_state(database: Database, state: WebMonitorState) -> WebMonitorState:
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO web_monitor_state (monitor_id, last_check_at, last_success_at, "
            "last_failure_at, consecutive_failures, consecutive_successes, "
            "last_http_status, last_latency_ms, last_error, last_content_hash, "
            "last_etag, last_modified, last_snapshot_excerpt, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(monitor_id) DO UPDATE SET "
            "last_check_at=excluded.last_check_at, last_success_at=excluded.last_success_at, "
            "last_failure_at=excluded.last_failure_at, "
            "consecutive_failures=excluded.consecutive_failures, "
            "consecutive_successes=excluded.consecutive_successes, "
            "last_http_status=excluded.last_http_status, "
            "last_latency_ms=excluded.last_latency_ms, "
            "last_error=excluded.last_error, "
            "last_content_hash=excluded.last_content_hash, "
            "last_etag=excluded.last_etag, "
            "last_modified=excluded.last_modified, "
            "last_snapshot_excerpt=excluded.last_snapshot_excerpt, "
            "updated_at=excluded.updated_at",
            (
                state.monitor_id,
                state.last_check_at,
                state.last_success_at,
                state.last_failure_at,
                state.consecutive_failures,
                state.consecutive_successes,
                state.last_http_status,
                state.last_latency_ms,
                _safe_detail(state.last_error, 500),
                state.last_content_hash,
                _safe_detail(state.last_etag, 256),
                _safe_detail(state.last_modified, 256),
                _safe_detail(state.last_snapshot_excerpt, 8192),
                state.updated_at,
            ),
        )
        row = connection.execute(
            "SELECT monitor_id, last_check_at, last_success_at, last_failure_at, "
            "consecutive_failures, consecutive_successes, last_http_status, "
            "last_latency_ms, last_error, last_content_hash, last_etag, last_modified, "
            "last_snapshot_excerpt, updated_at "
            "FROM web_monitor_state WHERE monitor_id = ?",
            (state.monitor_id,),
        ).fetchone()
        connection.commit()
    if row is None:
        raise RuntimeError("state upsert did not produce a readable row")
    return _state_row(row)


def load_monitor_state(database: Database, monitor_id: int) -> WebMonitorState | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT monitor_id, last_check_at, last_success_at, last_failure_at, "
            "consecutive_failures, consecutive_successes, last_http_status, "
            "last_latency_ms, last_error, last_content_hash, last_etag, last_modified, "
            "last_snapshot_excerpt, updated_at "
            "FROM web_monitor_state WHERE monitor_id = ?",
            (monitor_id,),
        ).fetchone()
    return None if row is None else _state_row(row)


def save_finding(database: Database, finding: WebFinding) -> WebFinding:
    if finding.kind not in _KINDS:
        raise ValueError("invalid kind")
    if finding.severity_hint not in _SEVERITIES:
        raise ValueError("invalid severity_hint")
    if not finding.summary.strip() or len(finding.summary) > 500:
        raise ValueError("summary must be 1..500 chars")
    if not finding.dedupe_key.strip() or len(finding.dedupe_key) > 300:
        raise ValueError("dedupe_key must be 1..300 chars")
    _json_text(finding.details_json, "details_json")
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO web_findings (monitor_id, check_id, kind, severity_hint, summary, details_json, "  # noqa: E501
            "dedupe_key, created_at, notified_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                finding.monitor_id,
                finding.check_id,
                finding.kind,
                finding.severity_hint,
                _safe_detail(finding.summary, 500),
                finding.details_json,
                finding.dedupe_key.strip(),
                finding.created_at,
                finding.notified_at,
            ),
        )
        finding_id = int(cursor.lastrowid)
        row = connection.execute(
            "SELECT id, monitor_id, check_id, kind, severity_hint, summary, details_json, dedupe_key, created_at, notified_at "  # noqa: E501
            "FROM web_findings WHERE id = ?",
            (finding_id,),
        ).fetchone()
        connection.commit()
    if row is None:
        raise RuntimeError("finding insert did not produce a readable row")
    return _finding_row(row)


def list_findings(
    database: Database,
    *,
    monitor_id: int | None = None,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[WebFinding], int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    clauses: list[str] = []
    params: list[Any] = []
    if monitor_id is not None:
        clauses.append("monitor_id = ?")
        params.append(monitor_id)
    if kind is not None:
        if kind not in _KINDS:
            raise ValueError("invalid kind")
        clauses.append("kind = ?")
        params.append(kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM web_findings {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            "SELECT id, monitor_id, check_id, kind, severity_hint, summary, details_json, dedupe_key, created_at, notified_at "  # noqa: E501
            f"FROM web_findings {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_finding_row(row) for row in rows], total


def mark_finding_notified(database: Database, finding_id: int, *, now: str | None = None) -> None:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute(
            "UPDATE web_findings SET notified_at = COALESCE(notified_at, ?) WHERE id = ?",
            (stamp, finding_id),
        )
        connection.commit()


def finding_exists(database: Database, *, monitor_id: int, dedupe_key: str) -> bool:
    return (
        load_finding_by_dedupe(database, monitor_id=monitor_id, dedupe_key=dedupe_key) is not None
    )


def load_finding_by_dedupe(
    database: Database, *, monitor_id: int, dedupe_key: str
) -> WebFinding | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, monitor_id, check_id, kind, severity_hint, summary, details_json, dedupe_key, created_at, notified_at "  # noqa: E501
            "FROM web_findings WHERE monitor_id = ? AND dedupe_key = ? LIMIT 1",
            (monitor_id, dedupe_key),
        ).fetchone()
    return None if row is None else _finding_row(row)


def insert_audit(
    database: Database,
    *,
    monitor_id: int | None,
    check_id: int | None,
    outcome: str,
    detail: str | None,
    now: str | None = None,
) -> int:
    stamp = timestamp(now)
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO web_audit ("
            "monitor_id, check_id, outcome, detail, created_at"
            ") VALUES (?, ?, ?, ?, ?)",
            (
                monitor_id,
                check_id,
                _safe_detail(outcome, 64) or "unknown",
                _safe_detail(detail, 500),
                stamp,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)


def web_monitoring_schema_ready(database: Database) -> bool:
    required = {
        "web_monitors",
        "web_monitor_state",
        "web_checks",
        "web_findings",
        "web_audit",
    }
    with database.connection() as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return required.issubset({str(row["name"]) for row in rows})


def web_monitoring_counts(database: Database) -> dict[str, int]:
    with database.connection() as connection:
        monitors = int(connection.execute("SELECT COUNT(*) FROM web_monitors").fetchone()[0])
        due = int(
            connection.execute(
                "SELECT COUNT(*) FROM web_monitors WHERE enabled = 1 AND next_run_at <= ?",
                (utc_now(),),
            ).fetchone()[0]
        )
        checks = int(connection.execute("SELECT COUNT(*) FROM web_checks").fetchone()[0])
        findings = int(connection.execute("SELECT COUNT(*) FROM web_findings").fetchone()[0])
    return {"monitors": monitors, "due_monitors": due, "checks": checks, "findings": findings}


def recover_expired_monitor_leases(database: Database, *, now: str | None = None) -> int:
    stamp = timestamp(now)
    with database.connection() as connection:
        cur = connection.execute(
            "UPDATE web_monitors SET lease_until = NULL, lease_owner = NULL, updated_at = ? "
            "WHERE lease_until IS NOT NULL AND lease_until <= ?",
            (stamp, stamp),
        )
        if cur.rowcount:
            connection.execute(
                "INSERT INTO web_audit (monitor_id, outcome, detail, created_at) "
                "SELECT id, 'lease_recovered', 'expired lease cleared', ? FROM web_monitors "
                "WHERE updated_at = ? AND lease_until IS NULL AND lease_owner IS NULL",
                (stamp, stamp),
            )
        connection.commit()
        return int(cur.rowcount or 0)


def retention_cleanup_web_monitoring(
    database: Database, *, older_than_days: int = 90, now: str | None = None
) -> dict[str, int]:
    if older_than_days < 1:
        raise ValueError("older_than_days must be >= 1")
    stamp = timestamp(now)
    cutoff = timestamp(datetime.fromisoformat(stamp) - timedelta(days=older_than_days))
    with database.connection() as connection:
        # Only delete old notified findings. Never touch audit/monitors/state.
        finding_cur = connection.execute(
            "DELETE FROM web_findings WHERE created_at < ? AND notified_at IS NOT NULL",
            (cutoff,),
        )
        # Only delete old checks not referenced by any remaining finding.
        check_cur = connection.execute(
            "DELETE FROM web_checks WHERE finished_at < ? AND id NOT IN ("
            "SELECT check_id FROM web_findings WHERE check_id IS NOT NULL)",
            (cutoff,),
        )
        connection.commit()
        return {
            "web_findings_deleted": int(finding_cur.rowcount or 0),
            "web_checks_deleted": int(check_cur.rowcount or 0),
        }
