"""HTML/text extraction and normalization for web monitoring."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from jarvis.core.redaction import redact_text

_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "canvas", "template"})
_TITLE_TAG = "title"
_MAX_EXCERPT_CHARS = 8192


class ExtractionError(ValueError):
    pass


@dataclass(frozen=True)
class ExtractedContent:
    url: str
    title: str | None
    normalized_text: str
    content_hash: str
    excerpt: str
    truncated: bool


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        if tag == _TITLE_TAG:
            self._in_title = True
        if tag in {
            "br",
            "p",
            "div",
            "li",
            "tr",
            "section",
            "article",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        }:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag == _TITLE_TAG:
            self._in_title = False
        if tag in {"p", "div", "li", "tr", "section", "article"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self._title_parts.append(data)
        if self._skip_depth == 0:
            self._parts.append(data)

    def title(self) -> str | None:
        value = normalize_text(" ".join(self._title_parts))
        return value or None

    def text(self) -> str:
        return "\n".join(self._parts)


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    # normalize common dynamic values conservatively
    ts = r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    text = re.sub(ts, "<ts>", text)
    text = re.sub(r"\b\d{10,13}\b", "<epoch>", text)
    text = re.sub(r"\b[0-9a-f]{32,64}\b", "<hex>", text, flags=re.IGNORECASE)
    lines: list[str] = []
    for raw_line in text.split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def extract_content(
    body: bytes | str,
    *,
    url: str,
    content_type: str | None = None,
    max_bytes: int = 262144,
    max_excerpt_chars: int = _MAX_EXCERPT_CHARS,
) -> ExtractedContent:
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if max_excerpt_chars < 1:
        raise ValueError("max_excerpt_chars must be positive")
    raw_bytes = body.encode("utf-8", errors="replace") if isinstance(body, str) else bytes(body)
    truncated = len(raw_bytes) > max_bytes
    if truncated:
        raw_bytes = raw_bytes[:max_bytes]
    charset = _charset_from_content_type(content_type)
    text = _decode_bytes(raw_bytes, charset=charset)
    if _looks_like_html(content_type, text):
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
        except Exception:
            # invalid HTML: fall back to plain text normalization
            normalized = normalize_text(_strip_tags_fallback(text))
            title = None
        else:
            normalized = normalize_text(parser.text())
            title = parser.title()
    else:
        normalized = normalize_text(text)
        title = None
    normalized = redact_text(normalized)
    title = redact_text(title) if title else None
    excerpt = normalized[:max_excerpt_chars]
    content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return ExtractedContent(
        url=url,
        title=title,
        normalized_text=normalized,
        content_hash=content_hash,
        excerpt=excerpt,
        truncated=truncated,
    )


def _charset_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    m = re.search(r"charset=([^\s;]+)", content_type, flags=re.IGNORECASE)
    if not m:
        return None
    value = m.group(1).strip("\"'").lower()
    return value or None


def _decode_bytes(data: bytes, *, charset: str | None) -> str:
    candidates = [charset] if charset else []
    candidates.extend(["utf-8", "cp1250", "iso-8859-2", "latin-1"])
    seen: set[str] = set()
    for name in candidates:
        if not name or name in seen:
            continue
        seen.add(name)
        try:
            return data.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _looks_like_html(content_type: str | None, text: str) -> bool:
    if content_type and "html" in content_type.lower():
        return True
    probe = text.lstrip()[:200].lower()
    return probe.startswith("<!doctype html") or probe.startswith("<html") or "<body" in probe


def _strip_tags_fallback(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text)
