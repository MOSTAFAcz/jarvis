from jarvis.web_monitoring.diff import diff_content
from jarvis.web_monitoring.extractor import extract_content


def test_extract_normalizes_whitespace_and_title() -> None:
    html = b"""<html><head><title>  Hello   World </title>
    <script>var a = 1;</script><style>body{}</style></head>
    <body><h1>Main</h1><p>Some   text</p><p>More text</p></body></html>"""
    out = extract_content(html, url="https://example.com", content_type="text/html; charset=utf-8")
    assert out.title == "Hello World"
    assert "var a = 1" not in out.normalized_text
    assert "Main" in out.normalized_text
    assert "Some text" in out.normalized_text
    assert out.content_hash


def test_hash_stable_for_equivalent_content() -> None:
    a = extract_content(
        b"<html><body><p>Hello   world</p></body></html>", url="u", content_type="text/html"
    )
    b = extract_content(
        b"<html><body><p>Hello world</p></body></html>", url="u", content_type="text/html"
    )
    assert a.content_hash == b.content_hash


def test_dynamic_values_normalized_conservatively() -> None:
    a = extract_content(
        b"<p>Time 2026-12-08T10:00:00Z id 1234567890123</p>", url="u", content_type="text/html"
    )
    b = extract_content(
        b"<p>Time 2026-12-09T11:22:33Z id 9999999999999</p>", url="u", content_type="text/html"
    )
    assert a.content_hash == b.content_hash


def test_invalid_html_fallback() -> None:
    out = extract_content(b"<html><body><p>ok", url="u", content_type="text/html")
    assert "ok" in out.normalized_text


def test_encoding_fallback() -> None:
    body = "Žluťoučký kůň".encode("cp1250")
    out = extract_content(body, url="u", content_type="text/html; charset=cp1250")
    assert "Žluťoučký kůň" in out.normalized_text


def test_size_limit_marks_truncated() -> None:
    out = extract_content(b"abcdefghij", url="u", content_type="text/plain", max_bytes=5)
    assert out.truncated is True
    assert out.excerpt == "abcde"


def test_diff_detects_change() -> None:
    a = extract_content(b"<p>one</p>", url="u", content_type="text/html")
    b = extract_content(b"<p>two</p>", url="u", content_type="text/html")
    d = diff_content(a, b)
    assert d.changed is True
    assert d.old_hash == a.content_hash
    assert d.new_hash == b.content_hash
