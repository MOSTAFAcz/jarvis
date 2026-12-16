"""Durable storage for local incident analysis results."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from jarvis.database.database import Database


@dataclass(frozen=True)
class IncidentAnalysis:
    delivery_id: str
    event: str
    repository: str | None
    summary: str
    severity: str
    category: str
    evidence: tuple[str, ...]
    likely_cause: str
    recommended_steps: tuple[str, ...]
    confidence: float
    requires_human_attention: bool
    model: str
    context_sha256: str
    created_at: str


@dataclass(frozen=True)
class RecurringPattern:
    id: int
    pattern_key: str
    repository: str | None
    event: str
    category: str
    first_seen_at: str
    last_seen_at: str
    occurrence_count: int
    severity_trend: str
    typical_severity: str
    confidence: float
    evidence_summary: str
    recommended_action: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TrendSnapshot:
    id: int
    period_start: str
    period_end: str
    repository: str | None
    total_incidents: int
    critical_count: int
    high_count: int
    medium_count: int
    low_count: int
    top_categories: list[dict[str, Any]]
    top_repositories: list[dict[str, Any]]
    avg_confidence: float
    human_attention_rate: float
    created_at: str


@dataclass(frozen=True)
class RecommendationRecord:
    id: int
    analysis_delivery_id: str
    step_order: int
    action: str
    action_type: str
    reasoning: str
    confidence: float
    missing_info: str | None
    requires_human: bool
    created_at: str


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _encode(items: tuple[str, ...]) -> str:
    return json.dumps(list(items), ensure_ascii=False, separators=(",", ":"))


def _decode(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, str):
        raise ValueError(f"invalid {name}")
    data = json.loads(value)
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError(f"invalid {name}")
    return tuple(data)


def save_analysis(database: Database, analysis: IncidentAnalysis) -> bool:
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT OR IGNORE INTO github_incident_analyses "
            "(delivery_id, event, repository, summary, severity, category, evidence_json, "
            "likely_cause, recommended_steps_json, confidence, requires_human_attention, "
            "model, context_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                analysis.delivery_id,
                analysis.event,
                analysis.repository,
                analysis.summary,
                analysis.severity,
                analysis.category,
                _encode(analysis.evidence),
                analysis.likely_cause,
                _encode(analysis.recommended_steps),
                analysis.confidence,
                int(analysis.requires_human_attention),
                analysis.model,
                analysis.context_sha256,
                analysis.created_at,
            ),
        )
        connection.commit()
    return cursor.rowcount == 1


def load_analysis(database: Database, delivery_id: str) -> IncidentAnalysis | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT delivery_id, event, repository, summary, severity, category, evidence_json, "
            "likely_cause, recommended_steps_json, confidence, requires_human_attention, "
            "model, context_sha256, created_at "
            "FROM github_incident_analyses WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
    if row is None:
        return None
    return _from_row(row)


def _from_row(row: Mapping[str, Any]) -> IncidentAnalysis:
    return IncidentAnalysis(
        delivery_id=str(row["delivery_id"]),
        event=str(row["event"]),
        repository=str(row["repository"]) if row["repository"] is not None else None,
        summary=str(row["summary"]),
        severity=str(row["severity"]),
        category=str(row["category"]),
        evidence=_decode(row["evidence_json"], "evidence_json"),
        likely_cause=str(row["likely_cause"]),
        recommended_steps=_decode(row["recommended_steps_json"], "recommended_steps_json"),
        confidence=float(row["confidence"]),
        requires_human_attention=bool(row["requires_human_attention"]),
        model=str(row["model"]),
        context_sha256=str(row["context_sha256"]),
        created_at=str(row["created_at"]),
    )


def analysis_count(database: Database) -> int:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS count FROM github_incident_analyses"
        ).fetchone()
    return int(row["count"])


def load_recent_analyses(
    database: Database,
    *,
    repository: str | None = None,
    event: str | None = None,
    category: str | None = None,
    limit: int = 10,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Load recent analyses for historical context."""
    query = (
        "SELECT delivery_id, event, repository, summary, severity, category, "
        "likely_cause, confidence, created_at "
        "FROM github_incident_analyses WHERE 1=1"
    )
    params: list[Any] = []
    if repository:
        query += " AND repository = ?"
        params.append(repository)
    if event:
        query += " AND event = ?"
        params.append(event)
    if category:
        query += " AND category = ?"
        params.append(category)
    if since:
        query += " AND created_at >= ?"
        params.append(since)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)

    with database.connection() as connection:
        rows = connection.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def load_analyses_by_repository(
    database: Database,
    repository: str,
    *,
    limit: int = 20,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Load recent analyses for a specific repository."""
    return load_recent_analyses(database, repository=repository, limit=limit, since=since)


def load_analyses_by_category(
    database: Database,
    category: str,
    *,
    limit: int = 20,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Load recent analyses for a specific category."""
    return load_recent_analyses(database, category=category, limit=limit, since=since)


def load_analyses_by_event(
    database: Database,
    event: str,
    *,
    limit: int = 20,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Load recent analyses for a specific event type."""
    return load_recent_analyses(database, event=event, limit=limit, since=since)


# Recurring patterns

def save_recurring_pattern(
    database: Database,
    pattern: RecurringPattern,
) -> bool:
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT OR REPLACE INTO ai_recurring_patterns "
            "(pattern_key, repository, event, category, first_seen_at, last_seen_at, "
            "occurrence_count, severity_trend, typical_severity, confidence, "
            "evidence_summary, recommended_action, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pattern.pattern_key,
                pattern.repository,
                pattern.event,
                pattern.category,
                pattern.first_seen_at,
                pattern.last_seen_at,
                pattern.occurrence_count,
                pattern.severity_trend,
                pattern.typical_severity,
                pattern.confidence,
                pattern.evidence_summary,
                pattern.recommended_action,
                pattern.created_at,
                pattern.updated_at,
            ),
        )
        connection.commit()
    return cursor.rowcount > 0


def load_recurring_pattern(
    database: Database,
    pattern_key: str,
) -> RecurringPattern | None:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT id, pattern_key, repository, event, category, first_seen_at, last_seen_at, "
            "occurrence_count, severity_trend, typical_severity, confidence, evidence_summary, "
            "recommended_action, created_at, updated_at "
            "FROM ai_recurring_patterns WHERE pattern_key = ?",
            (pattern_key,),
        ).fetchone()
    if row is None:
        return None
    return _pattern_from_row(row)


def load_recurring_patterns(
    database: Database,
    *,
    repository: str | None = None,
    event: str | None = None,
    category: str | None = None,
    limit: int = 20,
) -> list[RecurringPattern]:
    query = (
        "SELECT id, pattern_key, repository, event, category, first_seen_at, last_seen_at, "
        "occurrence_count, severity_trend, typical_severity, confidence, evidence_summary, "
        "recommended_action, created_at, updated_at "
        "FROM ai_recurring_patterns WHERE 1=1"
    )
    params: list[Any] = []
    if repository:
        query += " AND repository = ?"
        params.append(repository)
    if event:
        query += " AND event = ?"
        params.append(event)
    if category:
        query += " AND category = ?"
        params.append(category)
    query += " ORDER BY last_seen_at DESC LIMIT ?"
    params.append(limit)

    with database.connection() as connection:
        rows = connection.execute(query, params).fetchall()
    return [_pattern_from_row(row) for row in rows]


def _pattern_from_row(row: Mapping[str, Any]) -> RecurringPattern:
    return RecurringPattern(
        id=int(row["id"]),
        pattern_key=str(row["pattern_key"]),
        repository=str(row["repository"]) if row["repository"] is not None else None,
        event=str(row["event"]),
        category=str(row["category"]),
        first_seen_at=str(row["first_seen_at"]),
        last_seen_at=str(row["last_seen_at"]),
        occurrence_count=int(row["occurrence_count"]),
        severity_trend=str(row["severity_trend"]),
        typical_severity=str(row["typical_severity"]),
        confidence=float(row["confidence"]),
        evidence_summary=str(row["evidence_summary"]),
        recommended_action=(
            str(row["recommended_action"]) if row["recommended_action"] is not None else None
        ),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


# Trend snapshots

def save_trend_snapshot(
    database: Database,
    snapshot: TrendSnapshot,
) -> bool:
    with database.connection() as connection:
        cursor = connection.execute(
            "INSERT INTO ai_trend_snapshots "
            "(period_start, period_end, repository, total_incidents, critical_count, "
            "high_count, medium_count, low_count, top_categories_json, "
            "top_repositories_json, avg_confidence, human_attention_rate, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                snapshot.period_start,
                snapshot.period_end,
                snapshot.repository,
                snapshot.total_incidents,
                snapshot.critical_count,
                snapshot.high_count,
                snapshot.medium_count,
                snapshot.low_count,
                json.dumps(snapshot.top_categories, ensure_ascii=False, separators=(",", ":")),
                json.dumps(snapshot.top_repositories, ensure_ascii=False, separators=(",", ":")),
                snapshot.avg_confidence,
                snapshot.human_attention_rate,
                snapshot.created_at,
            ),
        )
        connection.commit()
    return cursor.rowcount == 1


def load_latest_trend_snapshot(
    database: Database,
    repository: str | None = None,
) -> TrendSnapshot | None:
    query = (
        "SELECT id, period_start, period_end, repository, total_incidents, critical_count, "
        "high_count, medium_count, low_count, top_categories_json, top_repositories_json, "
        "avg_confidence, human_attention_rate, created_at "
        "FROM ai_trend_snapshots WHERE 1=1"
    )
    params: list[Any] = []
    if repository:
        query += " AND repository = ?"
        params.append(repository)
    query += " ORDER BY period_start DESC LIMIT 1"

    with database.connection() as connection:
        row = connection.execute(query, params).fetchone()
    if row is None:
        return None
    return _trend_from_row(row)


def _trend_from_row(row: Mapping[str, Any]) -> TrendSnapshot:
    return TrendSnapshot(
        id=int(row["id"]),
        period_start=str(row["period_start"]),
        period_end=str(row["period_end"]),
        repository=str(row["repository"]) if row["repository"] is not None else None,
        total_incidents=int(row["total_incidents"]),
        critical_count=int(row["critical_count"]),
        high_count=int(row["high_count"]),
        medium_count=int(row["medium_count"]),
        low_count=int(row["low_count"]),
        top_categories=json.loads(row["top_categories_json"]),
        top_repositories=json.loads(row["top_repositories_json"]),
        avg_confidence=float(row["avg_confidence"]),
        human_attention_rate=float(row["human_attention_rate"]),
        created_at=str(row["created_at"]),
    )


# Recommendations

def save_recommendations(
    database: Database,
    analysis_delivery_id: str,
    recommendations: list[RecommendationRecord],
) -> bool:
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "DELETE FROM ai_recommendations WHERE analysis_delivery_id = ?",
                (analysis_delivery_id,),
            )
            for rec in recommendations:
                connection.execute(
                    "INSERT INTO ai_recommendations "
                    "(analysis_delivery_id, step_order, action, action_type, reasoning, "
                    "confidence, missing_info, requires_human, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rec.analysis_delivery_id,
                        rec.step_order,
                        rec.action,
                        rec.action_type,
                        rec.reasoning,
                        rec.confidence,
                        rec.missing_info,
                        int(rec.requires_human),
                        rec.created_at,
                    ),
                )
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
    return True


def load_recommendations(
    database: Database,
    analysis_delivery_id: str,
) -> list[RecommendationRecord]:
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT id, analysis_delivery_id, step_order, action, action_type, reasoning, "
            "confidence, missing_info, requires_human, created_at "
            "FROM ai_recommendations WHERE analysis_delivery_id = ? ORDER BY step_order",
            (analysis_delivery_id,),
        ).fetchall()
    return [_recommendation_from_row(row) for row in rows]


def _recommendation_from_row(row: Mapping[str, Any]) -> RecommendationRecord:
    return RecommendationRecord(
        id=int(row["id"]),
        analysis_delivery_id=str(row["analysis_delivery_id"]),
        step_order=int(row["step_order"]),
        action=str(row["action"]),
        action_type=str(row["action_type"]),
        reasoning=str(row["reasoning"]),
        confidence=float(row["confidence"]),
        missing_info=str(row["missing_info"]) if row["missing_info"] is not None else None,
        requires_human=bool(row["requires_human"]),
        created_at=str(row["created_at"]),
    )
