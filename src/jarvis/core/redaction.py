"""Text redaction helpers for logs and administrative views."""

from __future__ import annotations

import re

_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}", re.IGNORECASE),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}", re.IGNORECASE),
    re.compile(r"-----BEGIN[^-]*PRIVATE KEY-----.*?-----END[^-]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?\S+"),
    re.compile(r"(?i)(token\s*[:=]\s*)\S+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)


def redact_text(value: str) -> str:
    for pattern in _PATTERNS:
        value = pattern.sub("[redacted]", value)
    return value
