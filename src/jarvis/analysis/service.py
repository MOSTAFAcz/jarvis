"""Orchestrate local incident analysis and persist the result."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jarvis.core.logging import get_logger
from jarvis.database.database import Database

from .context import SYSTEM_PROMPT, build_incident_context, build_prompt
from .models import AnalysisResult, parse_model_analysis
from .ollama import OllamaClient
from .repository import IncidentAnalysis, load_analysis, save_analysis, utc_now

_SAFE_AUDIT = re.compile(r"^[A-Za-z0-9_.:/@=-]+$")
logger = get_logger("jarvis.analysis.service")


def _safe_audit_value(value: str | None) -> str:
    if not value or not _SAFE_AUDIT.fullmatch(value):
        return "unknown"
    return value[:120]


@dataclass(frozen=True)
class IncidentAnalyzer:
    database: Database
    client: OllamaClient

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

        incident_context = build_incident_context(
            delivery_id=delivery_id,
            event=event,
            action=action,
            repository=repository,
            context=context,
            payload=payload,
        )
        result: AnalysisResult = parse_model_analysis(
            self.client.generate(system=SYSTEM_PROMPT, prompt=build_prompt(incident_context))
        )
        analysis = IncidentAnalysis(
            delivery_id=delivery_id,
            event=event,
            repository=repository,
            summary=result.summary,
            severity=result.severity,
            category=result.category,
            evidence=result.evidence,
            likely_cause=result.likely_cause,
            recommended_steps=result.recommended_steps,
            confidence=result.confidence,
            requires_human_attention=result.requires_human_attention,
            model=self.client.model,
            context_sha256=hashlib.sha256(incident_context.encode("utf-8")).hexdigest(),
            created_at=utc_now(),
        )
        stored = save_analysis(self.database, analysis)
        self._audit(
            delivery_id,
            event,
            action,
            "analysis_saved" if stored else "analysis_duplicate",
            f"severity={analysis.severity}",
        )
        logger.info(
            "event=github.analysis.%s delivery_id=%s severity=%s human_attention=%s",
            "saved" if stored else "duplicate",
            _safe_audit_value(delivery_id),
            analysis.severity,
            analysis.requires_human_attention,
        )
        return analysis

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
