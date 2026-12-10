"""Diff/evaluation helpers for extracted web content."""

from __future__ import annotations

from dataclasses import dataclass

from .extractor import ExtractedContent


@dataclass(frozen=True)
class ContentDiff:
    changed: bool
    old_hash: str | None
    new_hash: str
    old_length: int
    new_length: int
    summary: str


def diff_content(previous: ExtractedContent | None, current: ExtractedContent) -> ContentDiff:
    old_hash = previous.content_hash if previous is not None else None
    old_len = len(previous.normalized_text) if previous is not None else 0
    new_len = len(current.normalized_text)
    changed = old_hash != current.content_hash
    if previous is None:
        summary = "initial snapshot captured"
    elif not changed:
        summary = "no content change"
    else:
        delta = new_len - old_len
        sign = "+" if delta >= 0 else ""
        summary = f"content changed ({sign}{delta} chars)"
    return ContentDiff(
        changed=changed,
        old_hash=old_hash,
        new_hash=current.content_hash,
        old_length=old_len,
        new_length=new_len,
        summary=summary,
    )
