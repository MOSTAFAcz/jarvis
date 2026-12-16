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

EXTENDED_MODEL_FIELDS = frozenset(
    {
        "summary",
        "severity",
        "category",
        "evidence",
        "likely_cause",
        "recommendations",
        "confidence",
        "requires_human_attention",
        "historical_context_used",
    }
)

ACTION_TYPES = frozenset({"investigate", "monitor", "configure", "escalate", "document"})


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


@dataclass(frozen=True)
class Recommendation:
    action: str
    action_type: str
    reasoning: str
    confidence: float
    missing_info: str | None
    requires_human: bool

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        return data


@dataclass(frozen=True)
class ExtendedAnalysisResult:
    summary: str
    severity: str
    category: str
    evidence: tuple[str, ...]
    likely_cause: str
    recommendations: tuple[Recommendation, ...]
    confidence: float
    requires_human_attention: bool
    historical_context_used: bool

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["evidence"] = list(self.evidence)
        data["recommendations"] = [r.to_dict() for r in self.recommendations]
        return data

    def to_legacy_result(self) -> AnalysisResult:
        """Convert to legacy AnalysisResult for backward compatibility."""
        return AnalysisResult(
            summary=self.summary,
            severity=self.severity,
            category=self.category,
            evidence=self.evidence,
            likely_cause=self.likely_cause,
            recommended_steps=tuple(r.action for r in self.recommendations),
            confidence=self.confidence,
            requires_human_attention=self.requires_human_attention,
        )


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


def _parse_recommendation(value: object, index: int) -> Recommendation:
    if not isinstance(value, dict):
        raise AnalysisValidationError(f"recommendations[{index}] must be an object")
    required = {"action", "action_type", "reasoning", "confidence", "requires_human"}
    if not required.issubset(value.keys()):
        raise AnalysisValidationError(f"recommendations[{index}] missing required fields")

    action = _clean_text(value["action"], f"recommendations[{index}].action", 300)
    action_type = _clean_text(
        value["action_type"], f"recommendations[{index}].action_type", 32
    ).lower()
    if action_type not in ACTION_TYPES:
        raise AnalysisValidationError(
            "recommendations["
            f"{index}].action_type must be one of: {', '.join(sorted(ACTION_TYPES))}"
        )
    reasoning = _clean_text(value["reasoning"], f"recommendations[{index}].reasoning", 500)
    confidence = value["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise AnalysisValidationError(f"recommendations[{index}].confidence must be a number")
    conf_val = float(confidence)
    if not math.isfinite(conf_val) or not 0.0 <= conf_val <= 1.0:
        raise AnalysisValidationError(
            f"recommendations[{index}].confidence must be between 0 and 1"
        )
    requires_human = value["requires_human"]
    if not isinstance(requires_human, bool):
        raise AnalysisValidationError(f"recommendations[{index}].requires_human must be a boolean")
    missing_info = value.get("missing_info")
    if missing_info is not None:
        missing_info = _clean_text(missing_info, f"recommendations[{index}].missing_info", 300)

    return Recommendation(
        action=action,
        action_type=action_type,
        reasoning=reasoning,
        confidence=conf_val,
        missing_info=missing_info,
        requires_human=requires_human,
    )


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


def parse_extended_analysis(value: object) -> ExtendedAnalysisResult:
    if not isinstance(value, dict):
        raise AnalysisValidationError("extended analysis response must be a JSON object")
    if set(value) != EXTENDED_MODEL_FIELDS:
        raise AnalysisValidationError("extended analysis response has missing or unexpected fields")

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

    historical_used = value["historical_context_used"]
    if not isinstance(historical_used, bool):
        raise AnalysisValidationError("historical_context_used must be a boolean")

    recommendations_raw = value["recommendations"]
    if not isinstance(recommendations_raw, list) or not 1 <= len(recommendations_raw) <= 8:
        raise AnalysisValidationError("recommendations must be a list with 1-8 items")
    recommendations = tuple(_parse_recommendation(r, i) for i, r in enumerate(recommendations_raw))

    return ExtendedAnalysisResult(
        summary=_clean_text(value["summary"], "summary", 240),
        severity=severity,
        category=_clean_text(value["category"], "category", 80),
        evidence=_clean_list(value["evidence"], "evidence", 300, 8),
        likely_cause=_clean_text(value["likely_cause"], "likely_cause", 600),
        recommendations=recommendations,
        confidence=number,
        requires_human_attention=attention,
        historical_context_used=historical_used,
    )
