"""SQLite repository for infrastructure monitoring (no probes/worker logic)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from jarvis.core.redaction import redact_text
from jarvis.database.database import Database

from .models import (
    FINDING_KINDS,
    KINDS,
    RESULTS,
    STATUSES,
    InfraCheck,
    InfraFinding,
    InfraTarget,
    InfraTargetState,
)
from .safety import InfraSafetyError, validate_address, validate_port
from .thresholds import HostThresholds

_TARGET_COLUMNS = (
    "id, name, kind, address, port, enabled, interval_seconds, timeout_seconds, "
    "failure_threshold, thresholds_json, next_run_at, last_status, created_at, "
    "updated_at, lease_until, lease_owner"
)
_STATE_COLUMNS = (
    "target_id, last_check_at, last_success_at, last_failure_at, consecutive_failures, "
    "consecutive_degraded, consecutive_successes, last_result, last_metrics_json, updated_at"
)
_CHECK_COLUMNS = (
    "id, target_id, started_at, finished_at, result, latency_ms, error_kind, "
    "error_detail, metrics_json, worker_id, attempt"
)
_FINDING_COLUMNS = (
    "id, target_id, check_id, kind, severity_hint, summary, details_json, dedupe_key, "
    "created_at, notified_at"
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def timestamp(value: datetime | str | None = None) -> str:
    moment = datetime.now(UTC) if value is None else value
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def _safe_detail(value: object, limit: int = 500) -> str | None:
    if value is None:
        return None
    text = redact_text(" ".join(str(value).split()))
    if not text:
        return None
    return text[:limit]


def _json_object(value: str, name: str) -> str:
    try:
        loaded = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"{name} must be a JSON object")
    return json.dumps(loaded, ensure_ascii=False, sort_keys=True)


def _validate_target(target: InfraTarget) -> None:
    if target.kind not in KINDS:
        raise ValueError("invalid target kind")
    name = target.name.strip()
    if not name or len(name) > 100:
        raise ValueError("name must be 1..100 characters")
    try:
        validate_address(target.kind, target.address)
        validate_port(target.kind, target.port)
    except InfraSafetyError as exc:
        raise ValueError(str(exc)) from exc
    if target.interval_seconds < 30:
        raise ValueError("interval_seconds must be at least 30")
    if not 0 < target.timeout_seconds <= 300:
        raise ValueError("timeout_seconds must be between 0 and 300")
    if not 1 <= target.failure_threshold <= 10:
        raise ValueError("failure_threshold must be between 1 and 10")
    _json_object(target.thresholds_json, "thresholds_json")
    if target.kind == "host":
        HostThresholds.from_json(target.thresholds_json)
    if target.last_status not in STATUSES:
        raise ValueError("invalid last_status")


def _target_row(row: Mapping[str, Any]) -> InfraTarget:
    return InfraTarget(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        address=str(row["address"]),
        port=None if row["port"] is None else int(row["port"]),
        enabled=bool(row["enabled"]),
        interval_seconds=int(row["interval_seconds"]),
        timeout_seconds=float(row["timeout_seconds"]),
        failure_threshold=int(row["failure_threshold"]),
        thresholds_json=str(row["thresholds_json"]),
        next_run_at=str(row["next_run_at"]),
        last_status=str(row["last_status"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        lease_until=None if row["lease_until"] is None else str(row["lease_until"]),
        lease_owner=None if row["lease_owner"] is None else str(row["lease_owner"]),
    )


def _state_row(row: Mapping[str, Any]) -> InfraTargetState:
    return InfraTargetState(
        target_id=int(row["target_id"]),
        last_check_at=None if row["last_check_at"] is None else str(row["last_check_at"]),
        last_success_at=(
            None if row["last_success_at"] is None else str(row["last_success_at"])
        ),
        last_failure_at=(
            None if row["last_failure_at"] is None else str(row["last_failure_at"])
        ),
        consecutive_failures=int(row["consecutive_failures"]),
        consecutive_degraded=int(row["consecutive_degraded"]),
        consecutive_successes=int(row["consecutive_successes"]),
        last_result=None if row["last_result"] is None else str(row["last_result"]),
        last_metrics_json=(
            None if row["last_metrics_json"] is None else str(row["last_metrics_json"])
        ),
        updated_at=str(row["updated_at"]),
    )


def _check_row(row: Mapping[str, Any]) -> InfraCheck:
    return InfraCheck(
        id=int(row["id"]),
        target_id=int(row["target_id"]),
        started_at=str(row["started_at"]),
        finished_at=str(row["finished_at"]),
        result=str(row["result"]),
        latency_ms=None if row["latency_ms"] is None else int(row["latency_ms"]),
        error_kind=None if row["error_kind"] is None else str(row["error_kind"]),
        error_detail=None if row["error_detail"] is None else str(row["error_detail"]),
        metrics_json=str(row["metrics_json"]),
        worker_id=None if row["worker_id"] is None else str(row["worker_id"]),
        attempt=int(row["attempt"]),
    )


def _finding_row(row: Mapping[str, Any]) -> InfraFinding:
    return InfraFinding(
        id=int(row["id"]),
        target_id=int(row["target_id"]),
        check_id=None if row["check_id"] is None else int(row["check_id"]),
        kind=str(row["kind"]),
        severity_hint=str(row["severity_hint"]),
        summary=str(row["summary"]),
        details_json=str(row["details_json"]),
        dedupe_key=str(row["dedupe_key"]),
        created_at=str(row["created_at"]),
        notified_at=None if row["notified_at"] is None else str(row["notified_at"]),
    )


def create_target(database: Database, target: InfraTarget) -> InfraTarget:
    _validate_target(target)
    now = utc_now()
    created = target.created_at or now
    updated = target.updated_at or now
    next_run = target.next_run_at or now
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO infra_targets (name, kind, address, port, enabled, "
            "interval_seconds, timeout_seconds, failure_threshold, thresholds_json, "
            "next_run_at, last_status, created_at, updated_at) VALUES (?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                target.name.strip(),
                target.kind,
                target.address.strip(),
                target.port,
                int(target.enabled),
                target.interval_seconds,
                target.timeout_seconds,
                target.failure_threshold,
                target.thresholds_json,
                next_run,
                target.last_status,
                created,
                updated,
            ),
        )
        target_id = int(cursor.lastrowid)
        connection.execute(
            "INSERT OR IGNORE INTO infra_target_state (target_id, updated_at) VALUES (?, ?)",
            (target_id, updated),
        )
        connection.commit()
    loaded = load_target(database, target_id)
    if loaded is None:
        raise RuntimeError("target insert did not produce a readable row")
    return loaded


def ensure_target(database: Database, target: InfraTarget) -> InfraTarget:
    """Insert a bootstrap target if an identical identity does not exist yet."""
    _validate_target(target)
    now = utc_now()
    with database.connection() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO infra_targets (name, kind, address, port, enabled, "
            "interval_seconds, timeout_seconds, failure_threshold, thresholds_json, "
            "next_run_at, last_status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                target.name.strip(),
                target.kind,
                target.address.strip(),
                target.port,
                int(target.enabled),
                target.interval_seconds,
                target.timeout_seconds,
                target.failure_threshold,
                target.thresholds_json,
                target.next_run_at or now,
                target.last_status,
                target.created_at or now,
                target.updated_at or now,
            ),
        )
        connection.commit()
    found = find_target(
        database, kind=target.kind, address=target.address.strip(), port=target.port
    )
    if found is None:
        raise RuntimeError("target bootstrap did not produce a readable row")
    return found


def find_target(
    database: Database, *, kind: str, address: str, port: int | None
) -> InfraTarget | None:
    with database.connection() as connection:
        row = connection.execute(
            f"SELECT {_TARGET_COLUMNS} FROM infra_targets "
            "WHERE kind = ? AND address = ? AND COALESCE(port, 0) = COALESCE(?, 0)",
            (kind, address, port),
        ).fetchone()
    return None if row is None else _target_row(row)


def load_target(database: Database, target_id: int) -> InfraTarget | None:
    with database.connection() as connection:
        row = connection.execute(
            f"SELECT {_TARGET_COLUMNS} FROM infra_targets WHERE id = ?", (target_id,)
        ).fetchone()
    return None if row is None else _target_row(row)


def list_targets(
    database: Database, *, enabled: bool | None = None, limit: int = 100, offset: int = 0
) -> tuple[list[InfraTarget], int]:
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
                f"SELECT COUNT(*) AS count FROM infra_targets {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            f"SELECT {_TARGET_COLUMNS} FROM infra_targets {where} ORDER BY id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_target_row(row) for row in rows], total


def list_due_targets(
    database: Database, *, now: str | None = None, limit: int = 100
) -> list[InfraTarget]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    stamp = timestamp(now)
    with database.connection() as connection:
        rows = connection.execute(
            f"SELECT {_TARGET_COLUMNS} FROM infra_targets WHERE enabled = 1 "
            "AND next_run_at <= ? AND (lease_until IS NULL OR lease_until <= ?) "
            "ORDER BY next_run_at, id LIMIT ?",
            (stamp, stamp, limit),
        ).fetchall()
    return [_target_row(row) for row in rows]


def claim_due_target(
    database: Database,
    *,
    worker_id: str,
    lease_seconds: float = 120.0,
    now: str | None = None,
) -> InfraTarget | None:
    if not worker_id.strip() or len(worker_id) > 128:
        raise ValueError("worker_id must be 1..128 chars")
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    stamp = timestamp(now)
    lease_until = timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=lease_seconds))
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id FROM infra_targets WHERE enabled = 1 AND next_run_at <= ? "
            "AND (lease_until IS NULL OR lease_until <= ?) ORDER BY next_run_at, id LIMIT 1",
            (stamp, stamp),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        target_id = int(row["id"])
        updated = connection.execute(
            "UPDATE infra_targets SET lease_until = ?, lease_owner = ?, updated_at = ? "
            "WHERE id = ? AND enabled = 1 AND next_run_at <= ? "
            "AND (lease_until IS NULL OR lease_until <= ?)",
            (lease_until, worker_id, stamp, target_id, stamp, stamp),
        )
        if updated.rowcount != 1:
            connection.commit()
            return None
        connection.execute(
            "INSERT INTO infra_audit (target_id, outcome, detail, created_at) "
            "VALUES (?, ?, ?, ?)",
            (
                target_id,
                "claimed",
                _safe_detail(f"worker_id={worker_id} lease_until={lease_until}", 200),
                stamp,
            ),
        )
        claimed = connection.execute(
            f"SELECT {_TARGET_COLUMNS} FROM infra_targets WHERE id = ?", (target_id,)
        ).fetchone()
        connection.commit()
    return None if claimed is None else _target_row(claimed)


def target_lease_owned(
    database: Database, *, target_id: int, worker_id: str, now: str | None = None
) -> bool:
    stamp = timestamp(now)
    with database.connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM infra_targets WHERE id = ? AND lease_owner = ? "
            "AND lease_until IS NOT NULL AND lease_until > ?",
            (target_id, worker_id, stamp),
        ).fetchone()
    return row is not None


def renew_target_lease(
    database: Database,
    *,
    target_id: int,
    worker_id: str,
    lease_seconds: float = 120.0,
    now: str | None = None,
) -> bool:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    stamp = timestamp(now)
    lease_until = timestamp(datetime.fromisoformat(stamp) + timedelta(seconds=lease_seconds))
    with database.connection() as connection:
        cur = connection.execute(
            "UPDATE infra_targets SET lease_until = ?, updated_at = ? "
            "WHERE id = ? AND lease_owner = ? AND (lease_until IS NULL OR lease_until > ?)",
            (lease_until, stamp, target_id, worker_id, stamp),
        )
        connection.commit()
        return cur.rowcount == 1


def release_target_claim(
    database: Database,
    *,
    target_id: int,
    next_run_at: str,
    now: str | None = None,
    last_status: str | None = None,
    worker_id: str | None = None,
) -> InfraTarget | None:
    stamp = timestamp(now)
    fields = ["next_run_at = ?", "lease_until = NULL", "lease_owner = NULL", "updated_at = ?"]
    params: list[Any] = [next_run_at, stamp]
    if last_status is not None:
        if last_status not in STATUSES:
            raise ValueError("invalid last_status")
        fields.append("last_status = ?")
        params.append(last_status)
    where = "id = ?"
    params.append(target_id)
    if worker_id is not None:
        where += " AND (lease_owner = ? OR lease_owner IS NULL)"
        params.append(worker_id)
    with database.connection() as connection:
        connection.execute(f"UPDATE infra_targets SET {', '.join(fields)} WHERE {where}", params)
        connection.commit()
    return load_target(database, target_id)


def recover_expired_target_leases(database: Database, *, now: str | None = None) -> int:
    stamp = timestamp(now)
    with database.connection() as connection:
        recovered = [
            int(row["id"])
            for row in connection.execute(
                "SELECT id FROM infra_targets WHERE lease_until IS NOT NULL AND lease_until <= ?",
                (stamp,),
            ).fetchall()
        ]
        if recovered:
            connection.executemany(
                "UPDATE infra_targets SET lease_until = NULL, lease_owner = NULL, updated_at = ? "
                "WHERE id = ?",
                [(stamp, target_id) for target_id in recovered],
            )
            connection.executemany(
                "INSERT INTO infra_audit (target_id, outcome, detail, created_at) "
                "VALUES (?, 'lease_recovered', 'expired lease cleared', ?)",
                [(target_id, stamp) for target_id in recovered],
            )
        connection.commit()
        return len(recovered)


def load_target_state(database: Database, target_id: int) -> InfraTargetState | None:
    with database.connection() as connection:
        row = connection.execute(
            f"SELECT {_STATE_COLUMNS} FROM infra_target_state WHERE target_id = ?", (target_id,)
        ).fetchone()
    return None if row is None else _state_row(row)


def upsert_target_state(database: Database, state: InfraTargetState) -> InfraTargetState:
    if state.last_result is not None and state.last_result not in RESULTS:
        raise ValueError("invalid last_result")
    _json_object(state.last_metrics_json or "{}", "last_metrics_json")
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO infra_target_state (target_id, last_check_at, last_success_at, "
            "last_failure_at, consecutive_failures, consecutive_degraded, "
            "consecutive_successes, last_result, last_metrics_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(target_id) DO UPDATE SET "
            "last_check_at = excluded.last_check_at, "
            "last_success_at = excluded.last_success_at, "
            "last_failure_at = excluded.last_failure_at, "
            "consecutive_failures = excluded.consecutive_failures, "
            "consecutive_degraded = excluded.consecutive_degraded, "
            "consecutive_successes = excluded.consecutive_successes, "
            "last_result = excluded.last_result, "
            "last_metrics_json = excluded.last_metrics_json, "
            "updated_at = excluded.updated_at",
            (
                state.target_id,
                state.last_check_at,
                state.last_success_at,
                state.last_failure_at,
                state.consecutive_failures,
                state.consecutive_degraded,
                state.consecutive_successes,
                state.last_result,
                state.last_metrics_json,
                state.updated_at,
            ),
        )
        connection.commit()
    loaded = load_target_state(database, state.target_id)
    if loaded is None:
        raise RuntimeError("state upsert did not produce a readable row")
    return loaded


def save_check(database: Database, check: InfraCheck) -> InfraCheck:
    if check.result not in RESULTS:
        raise ValueError("invalid result")
    if check.attempt < 1:
        raise ValueError("attempt must be >= 1")
    _json_object(check.metrics_json, "metrics_json")
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO infra_checks (target_id, started_at, finished_at, result, "
            "latency_ms, error_kind, error_detail, metrics_json, worker_id, attempt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                check.target_id,
                check.started_at,
                check.finished_at,
                check.result,
                check.latency_ms,
                _safe_detail(check.error_kind, 64),
                _safe_detail(check.error_detail, 500),
                check.metrics_json,
                _safe_detail(check.worker_id, 128),
                check.attempt,
            ),
        )
        check_id = int(cursor.lastrowid)
        row = connection.execute(
            f"SELECT {_CHECK_COLUMNS} FROM infra_checks WHERE id = ?", (check_id,)
        ).fetchone()
        connection.commit()
    if row is None:
        raise RuntimeError("check insert did not produce a readable row")
    return _check_row(row)


def list_checks(
    database: Database,
    *,
    target_id: int | None = None,
    result: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[InfraCheck], int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    clauses: list[str] = []
    params: list[Any] = []
    if target_id is not None:
        clauses.append("target_id = ?")
        params.append(target_id)
    if result is not None:
        if result not in RESULTS:
            raise ValueError("invalid result")
        clauses.append("result = ?")
        params.append(result)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM infra_checks {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            f"SELECT {_CHECK_COLUMNS} FROM infra_checks {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_check_row(row) for row in rows], total


def save_finding(database: Database, finding: InfraFinding) -> InfraFinding:
    if finding.kind not in FINDING_KINDS:
        raise ValueError("invalid finding kind")
    if finding.severity_hint not in {"P1", "P2", "P3"}:
        raise ValueError("invalid severity_hint")
    _json_object(finding.details_json, "details_json")
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO infra_findings (target_id, check_id, kind, severity_hint, summary, "
            "details_json, dedupe_key, created_at, notified_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                finding.target_id,
                finding.check_id,
                finding.kind,
                finding.severity_hint,
                _safe_detail(finding.summary, 500) or "finding",
                finding.details_json,
                _safe_detail(finding.dedupe_key, 200) or "dedupe",
                finding.created_at,
                finding.notified_at,
            ),
        )
        finding_id = int(cursor.lastrowid)
        row = connection.execute(
            f"SELECT {_FINDING_COLUMNS} FROM infra_findings WHERE id = ?", (finding_id,)
        ).fetchone()
        connection.commit()
    if row is None:
        raise RuntimeError("finding insert did not produce a readable row")
    return _finding_row(row)


def load_finding_by_dedupe(
    database: Database, *, target_id: int, dedupe_key: str
) -> InfraFinding | None:
    with database.connection() as connection:
        row = connection.execute(
            f"SELECT {_FINDING_COLUMNS} FROM infra_findings "
            "WHERE target_id = ? AND dedupe_key = ? LIMIT 1",
            (target_id, dedupe_key),
        ).fetchone()
    return None if row is None else _finding_row(row)


def mark_finding_notified(database: Database, finding_id: int, *, now: str | None = None) -> None:
    stamp = timestamp(now)
    with database.connection() as connection:
        connection.execute(
            "UPDATE infra_findings SET notified_at = ? WHERE id = ? AND notified_at IS NULL",
            (stamp, finding_id),
        )
        connection.commit()


def list_findings(
    database: Database,
    *,
    target_id: int | None = None,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[InfraFinding], int]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    clauses: list[str] = []
    params: list[Any] = []
    if target_id is not None:
        clauses.append("target_id = ?")
        params.append(target_id)
    if kind is not None:
        if kind not in FINDING_KINDS:
            raise ValueError("invalid finding kind")
        clauses.append("kind = ?")
        params.append(kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with database.connection() as connection:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) AS count FROM infra_findings {where}", params
            ).fetchone()["count"]
        )
        rows = connection.execute(
            f"SELECT {_FINDING_COLUMNS} FROM infra_findings {where} "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [_finding_row(row) for row in rows], total


def insert_audit(
    database: Database,
    *,
    target_id: int | None,
    check_id: int | None,
    outcome: str,
    detail: str | None,
    now: str | None = None,
) -> int:
    stamp = timestamp(now)
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO infra_audit (target_id, check_id, outcome, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                target_id,
                check_id,
                _safe_detail(outcome, 64) or "unknown",
                _safe_detail(detail, 500),
                stamp,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)


def infra_schema_ready(database: Database) -> bool:
    required = {
        "infra_targets",
        "infra_target_state",
        "infra_checks",
        "infra_findings",
        "infra_audit",
    }
    with database.connection() as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return required.issubset({str(row["name"]) for row in rows})


def infra_counts(database: Database) -> dict[str, int]:
    with database.connection() as connection:
        targets = int(connection.execute("SELECT COUNT(*) FROM infra_targets").fetchone()[0])
        due = int(
            connection.execute(
                "SELECT COUNT(*) FROM infra_targets WHERE enabled = 1 AND next_run_at <= ?",
                (utc_now(),),
            ).fetchone()[0]
        )
        checks = int(connection.execute("SELECT COUNT(*) FROM infra_checks").fetchone()[0])
        findings = int(connection.execute("SELECT COUNT(*) FROM infra_findings").fetchone()[0])
        open_findings = int(
            connection.execute(
                "SELECT COUNT(*) FROM infra_findings WHERE notified_at IS NULL"
            ).fetchone()[0]
        )
    return {
        "targets": targets,
        "due_targets": due,
        "checks": checks,
        "findings": findings,
        "unnotified_findings": open_findings,
    }


def retention_cleanup_infra_monitoring(
    database: Database, *, older_than_days: int = 90, now: str | None = None
) -> dict[str, int]:
    if older_than_days < 1:
        raise ValueError("older_than_days must be >= 1")
    stamp = timestamp(now)
    cutoff = timestamp(datetime.fromisoformat(stamp) - timedelta(days=older_than_days))
    with database.connection() as connection:
        finding_cur = connection.execute(
            "DELETE FROM infra_findings WHERE created_at < ? AND notified_at IS NOT NULL",
            (cutoff,),
        )
        check_cur = connection.execute(
            "DELETE FROM infra_checks WHERE finished_at < ? AND id NOT IN ("
            "SELECT check_id FROM infra_findings WHERE check_id IS NOT NULL)",
            (cutoff,),
        )
        connection.commit()
        return {
            "infra_findings_deleted": int(finding_cur.rowcount or 0),
            "infra_checks_deleted": int(check_cur.rowcount or 0),
        }
