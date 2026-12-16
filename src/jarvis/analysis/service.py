"""Orchestrate local incident analysis and persist the result."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jarvis.core.logging import get_logger
from jarvis.database.database import Database

from .context import (
    EXTENDED_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_extended_prompt,
    build_incident_context,
    build_prompt,
)
from .models import (
    AnalysisResult,
    AnalysisValidationError,
    ExtendedAnalysisResult,
    Recommendation,
    parse_extended_analysis,
    parse_model_analysis,
)
from .ollama import OllamaClient
from .repository import (
    IncidentAnalysis,
    RecommendationRecord,
    load_analyses_by_category,
    load_analyses_by_event,
    load_analyses_by_repository,
    load_analysis,
    save_analysis,
    save_recommendations,
    utc_now,
)

_SAFE_AUDIT = re.compile(r"^[A-Za-z0-9_.:/@=-]+$")
_MAX_HISTORICAL_ITEMS = 5
logger = get_logger("jarvis.analysis.service")


def _safe_audit_value(value: str | None) -> str:
    if not value or not _SAFE_AUDIT.fullmatch(value):
        return "unknown"
    return value[:120]


def _build_historical_context(
    database: Database,
    *,
    repository: str | None,
    event: str,
    category: str,
) -> list[dict[str, Any]]:
    """Build historical context from recent analyses."""
    historical: list[dict[str, Any]] = []
    seen_delivery_ids: set[str] = set()

    # Priority 1: Same repository, same event
    if repository:
        repo_analyses = load_analyses_by_repository(
            database, repository, limit=_MAX_HISTORICAL_ITEMS
        )
        for a in repo_analyses:
            if a["delivery_id"] not in seen_delivery_ids:
                historical.append(a)
                seen_delivery_ids.add(a["delivery_id"])
            if len(historical) >= _MAX_HISTORICAL_ITEMS:
                break

    # Priority 2: Same event type
    if len(historical) < _MAX_HISTORICAL_ITEMS:
        event_analyses = load_analyses_by_event(database, event, limit=_MAX_HISTORICAL_ITEMS)
        for a in event_analyses:
            if a["delivery_id"] not in seen_delivery_ids:
                historical.append(a)
                seen_delivery_ids.add(a["delivery_id"])
            if len(historical) >= _MAX_HISTORICAL_ITEMS:
                break

    # Priority 3: Same category
    if len(historical) < _MAX_HISTORICAL_ITEMS:
        cat_analyses = load_analyses_by_category(database, category, limit=_MAX_HISTORICAL_ITEMS)
        for a in cat_analyses:
            if a["delivery_id"] not in seen_delivery_ids:
                historical.append(a)
                seen_delivery_ids.add(a["delivery_id"])
            if len(historical) >= _MAX_HISTORICAL_ITEMS:
                break

    return historical[:_MAX_HISTORICAL_ITEMS]


def _recommendations_to_records(
    analysis_delivery_id: str,
    recommendations: tuple[Recommendation, ...],
) -> list[RecommendationRecord]:
    now = utc_now()
    return [
        RecommendationRecord(
            id=0,  # Will be assigned by DB
            analysis_delivery_id=analysis_delivery_id,
            step_order=i + 1,
            action=rec.action,
            action_type=rec.action_type,
            reasoning=rec.reasoning,
            confidence=rec.confidence,
            missing_info=rec.missing_info,
            requires_human=rec.requires_human,
            created_at=now,
        )
        for i, rec in enumerate(recommendations)
    ]


@dataclass(frozen=True)
class IncidentAnalyzer:
    database: Database
    client: OllamaClient
    use_extended_analysis: bool = True

    def analyze(
        self,
        *,
        delivery_id: str,
        event: str,
        action: str | None,
        repository: str | None,
        context: Mapping[str, Any],
        payload: Mapping[str, Any],
    ) -> IncidentAnalysis:
        existing = load_analysis(self.database, delivery_id)
        if existing is not None:
            self._audit(
                delivery_id,
                event,
                action,
                "analysis_duplicate",
                f"severity={existing.severity}",
            )
            logger.info(
                "event=github.analysis.duplicate delivery_id=%s severity=%s",
                _safe_audit_value(delivery_id),
                existing.severity,
            )
            return existing

        # Build incident context with historical data
        historical_analyses: list[dict[str, Any]] = []
        preliminary_category = "unknown"

        # First, do a quick analysis to get category for historical context lookup
        # We'll use a lightweight approach: extract category from payload if possible
        # For now, we'll do the full analysis with historical context if available

        # Try to get historical context based on repository and event
        if self.use_extended_analysis:
            # We need a category for historical lookup - use a heuristic from the payload
            preliminary_category = self._guess_category(event, payload)
            historical_analyses = _build_historical_context(
                self.database,
                repository=repository,
                event=event,
                category=preliminary_category,
            )

        incident_context = build_incident_context(
            delivery_id=delivery_id,
            event=event,
            action=action,
            repository=repository,
            context=context,
            payload=payload,
            historical_analyses=historical_analyses if historical_analyses else None,
        )

        try:
            if self.use_extended_analysis and historical_analyses:
                raw_result = self.client.generate(
                    system=EXTENDED_SYSTEM_PROMPT, prompt=build_extended_prompt(incident_context)
                )
                result: ExtendedAnalysisResult = parse_extended_analysis(raw_result)
                legacy_result = result.to_legacy_result()
                historical_used = result.historical_context_used
            else:
                raw_result = self.client.generate(
                    system=SYSTEM_PROMPT, prompt=build_prompt(incident_context)
                )
                legacy_result: AnalysisResult = parse_model_analysis(raw_result)
                historical_used = False
        except AnalysisValidationError as exc:
            self._audit(
                delivery_id,
                event,
                action,
                "analysis_validation_failed",
                str(exc)[:120],
            )
            logger.warning(
                "event=github.analysis.validation_failed delivery_id=%s error=%s",
                _safe_audit_value(delivery_id),
                exc,
            )
            raise

        analysis = IncidentAnalysis(
            delivery_id=delivery_id,
            event=event,
            repository=repository,
            summary=legacy_result.summary,
            severity=legacy_result.severity,
            category=legacy_result.category,
            evidence=legacy_result.evidence,
            likely_cause=legacy_result.likely_cause,
            recommended_steps=legacy_result.recommended_steps,
            confidence=legacy_result.confidence,
            requires_human_attention=legacy_result.requires_human_attention,
            model=self.client.model,
            context_sha256=hashlib.sha256(incident_context.encode("utf-8")).hexdigest(),
            created_at=utc_now(),
        )
        stored = save_analysis(self.database, analysis)

        # Save structured recommendations if using extended analysis
        if (
            self.use_extended_analysis
            and historical_analyses
            and isinstance(result, ExtendedAnalysisResult)
        ):
            try:
                rec_records = _recommendations_to_records(delivery_id, result.recommendations)
                save_recommendations(self.database, delivery_id, rec_records)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "event=github.analysis.recommendations_save_failed delivery_id=%s error=%s",
                    _safe_audit_value(delivery_id),
                    exc,
                )

        self._audit(
            delivery_id,
            event,
            action,
            "analysis_saved" if stored else "analysis_duplicate",
            f"severity={analysis.severity} historical_used={historical_used}",
        )
        logger.info(
            "event=github.analysis.%s delivery_id=%s severity=%s human_attention=%s historical=%s",
            "saved" if stored else "duplicate",
            _safe_audit_value(delivery_id),
            analysis.severity,
            analysis.requires_human_attention,
            historical_used,
        )
        return analysis

    def _guess_category(self, event: str, payload: Mapping[str, Any]) -> str:
        """Heuristically guess category from event and payload for historical lookup."""
        workflow_run = payload.get("workflow_run")
        if workflow_run and isinstance(workflow_run, dict):
            return "workflow_failure"
        issue = payload.get("issue")
        if issue and isinstance(issue, dict):
            return "issue"
        pull_request = payload.get("pull_request")
        if pull_request and isinstance(pull_request, dict):
            return "pull_request"
        return event

    def _audit(
        self,
        delivery_id: str,
        event: str,
        action: str | None,
        outcome: str,
        detail: str,
    ) -> None:
        with self.database.connection() as connection:
            connection.execute(
                "INSERT INTO github_audit "
                "(delivery_id, event, action, outcome, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _safe_audit_value(delivery_id),
                    _safe_audit_value(event),
                    _safe_audit_value(action) if action is not None else None,
                    outcome,
                    _safe_audit_value(detail),
                    utc_now(),
                ),
            )
            connection.commit()
