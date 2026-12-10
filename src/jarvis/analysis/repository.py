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
