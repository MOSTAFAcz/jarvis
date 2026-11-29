"""Validated local model output for GitHub incident analysis."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from jarvis.core.redaction import redact_text

SEVERITIES = frozenset({"low", "medium", "high", "critical"})

MODEL_FIELDS = frozenset(
    {
        "summary",
        "severity",
        "category",
        "evidence",
        "likely_cause",
        "recommended_steps",
        "confidence",
        "requires_human_attention",
    }
)


class AnalysisValidationError(RuntimeError):
    retryable = False


@dataclass(frozen=True)
class AnalysisResult:
    summary: str
    severity: str
    category: str
    evidence: tuple[str, ...]
    likely_cause: str
    recommended_steps: tuple[str, ...]
    confidence: float
    requires_human_attention: bool

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["evidence"] = list(self.evidence)
        data["recommended_steps"] = list(self.recommended_steps)
        return data


def _clean_text(value: object, name: str, limit: int) -> str:
    if not isinstance(value, str):
        raise AnalysisValidationError(f"{name} must be a string")
    text = redact_text(" ".join(value.split())).strip()
    if not text:
        raise AnalysisValidationError(f"{name} must not be empty")
    if len(text) > limit:
        raise AnalysisValidationError(f"{name} must be at most {limit} characters")
    return text


def _clean_list(value: object, name: str, item_limit: int, max_items: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= max_items:
        raise AnalysisValidationError(
            f"{name} must be a list with between 1 and {max_items} items"
        )
    items = tuple(_clean_text(item, name, item_limit) for item in value)
    if len(set(items)) != len(items):
        raise AnalysisValidationError(f"{name} must not contain duplicates")
    return items


def parse_model_analysis(value: object) -> AnalysisResult:
    if not isinstance(value, dict):
        raise AnalysisValidationError("analysis response must be a JSON object")
    if set(value) != MODEL_FIELDS:
        raise AnalysisValidationError("analysis response has missing or unexpected fields")

    severity = _clean_text(value["severity"], "severity", 16).lower()
    if severity not in SEVERITIES:
        raise AnalysisValidationError("severity must be low, medium, high, or critical")

    confidence = value["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise AnalysisValidationError("confidence must be a number")
    number = float(confidence)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise AnalysisValidationError("confidence must be between 0 and 1")

    attention = value["requires_human_attention"]
    if not isinstance(attention, bool):
        raise AnalysisValidationError("requires_human_attention must be a boolean")

    return AnalysisResult(
        summary=_clean_text(value["summary"], "summary", 240),
        severity=severity,
        category=_clean_text(value["category"], "category", 80),
        evidence=_clean_list(value["evidence"], "evidence", 300, 8),
        likely_cause=_clean_text(value["likely_cause"], "likely_cause", 600),
        recommended_steps=_clean_list(value["recommended_steps"], "recommended_steps", 300, 8),
        confidence=number,
        requires_human_attention=attention,
    )
