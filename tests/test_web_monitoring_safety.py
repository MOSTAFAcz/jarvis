import pytest

from jarvis.web_monitoring.safety import (
    WebSafetyError,
    is_blocked_ip,
    normalize_url,
    resolve_pinned_targets,
    validate_redirect,
)


@pytest.mark.parametrize(
    "ip,blocked",
    [
        ("127.0.0.1", True),
        ("10.0.0.1", True),
        ("172.16.0.1", True),
        ("192.168.1.1", True),
        ("169.254.169.254", True),
        ("169.254.10.20", True),
        ("100.64.0.1", True),
        ("224.0.0.1", True),
        ("::1", True),
        ("fe80::1", True),
        ("fd00::1", True),
        ("::ffff:127.0.0.1", True),
        ("::ffff:10.0.0.5", True),
        ("8.8.8.8", False),
        ("1.1.1.1", False),
        ("2606:4700:4700::1111", False),
    ],
)
def test_blocked_ips(ip: str, blocked: bool) -> None:
    assert is_blocked_ip(ip) is blocked


def test_normalize_url_rejects_bad_schemes_and_credentials() -> None:
    with pytest.raises(WebSafetyError):
        normalize_url("file:///etc/passwd")
    with pytest.raises(WebSafetyError):
        normalize_url("ftp://example.com")
    with pytest.raises(WebSafetyError):
        normalize_url("https://user:pass@example.com/")


def test_normalize_url_rejects_local_and_metadata_hosts() -> None:
    for url in [
        "http://localhost/",
        "http://metadata.google.internal/",
        "http://service.internal/",
        "http://foo.local/",
        "http://127.0.0.1/",
        "http://[::1]/",
    ]:
        with pytest.raises(WebSafetyError):
            normalize_url(url)


def test_resolve_pinned_targets_rejects_private_dns() -> None:
    n = normalize_url("https://example.com/path")
    with pytest.raises(WebSafetyError, match="not allowed"):
        resolve_pinned_targets(n, resolver=lambda h, p: ["93.184.216.34", "10.0.0.1"])


def test_resolve_pinned_targets_rejects_all_private() -> None:
    n = normalize_url("https://example.com/path")
    with pytest.raises(WebSafetyError):
        resolve_pinned_targets(n, resolver=lambda h, p: ["127.0.0.1"])


def test_resolve_pinned_targets_accepts_public() -> None:
    n = normalize_url("https://example.com/path")
    targets = resolve_pinned_targets(n, resolver=lambda h, p: ["93.184.216.34", "93.184.216.35"])
    assert [t.ip for t in targets] == ["93.184.216.34", "93.184.216.35"]
    assert targets[0].hostname == "example.com"
    assert targets[0].port == 443


def test_validate_redirect_blocks_cross_host_and_private() -> None:
    current = normalize_url("https://example.com/a")
    with pytest.raises(WebSafetyError, match="cross-host"):
        validate_redirect(current, "https://other.com/b", allow_cross_host=False)
    with pytest.raises(WebSafetyError):
        validate_redirect(current, "http://127.0.0.1/b", allow_cross_host=True)
    same = validate_redirect(current, "/next", allow_cross_host=False)
    assert same.url == "https://example.com/next"
