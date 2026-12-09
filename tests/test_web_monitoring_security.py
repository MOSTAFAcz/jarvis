from __future__ import annotations

import socket
import threading

import pytest

from jarvis.web_monitoring.fetcher import fetch_url
from jarvis.web_monitoring.robots import RobotsPolicy
from jarvis.web_monitoring.safety import WebSafetyError, normalize_url, resolve_pinned_targets


def test_normalize_url_rejects_credentials_and_bad_schemes() -> None:
    with pytest.raises(WebSafetyError):
        normalize_url("ftp://example.com/")
    with pytest.raises(WebSafetyError):
        normalize_url("https://user:pass@example.com/")
    with pytest.raises(WebSafetyError):
        normalize_url("http://localhost/")


def test_resolve_pinned_targets_blocks_mixed_public_private() -> None:
    def resolver(host, port):
        return ["93.184.216.34", "127.0.0.1"]

    with pytest.raises(WebSafetyError):
        resolve_pinned_targets(normalize_url("https://example.com/"), resolver=resolver)


def test_resolve_pinned_targets_blocks_ipv6_loopback() -> None:
    def resolver(host, port):
        return ["::1"]

    with pytest.raises(WebSafetyError):
        resolve_pinned_targets(normalize_url("https://example.com/"), resolver=resolver)


def test_fetch_uses_pinned_ip_not_hostname(monkeypatch) -> None:
    seen = {}

    class FakeConn:
        def __init__(self, host, port, timeout=None, **kwargs):
            seen["host"] = host
            seen["port"] = port
            seen["kwargs"] = kwargs

        def request(self, method, path, body=None, headers=None):
            seen["method"] = method
            seen["path"] = path
            seen["headers"] = headers

        def getresponse(self):
            class Resp:
                status = 200

                def getheader(self, name, default=None):
                    return None

                def getheaders(self):
                    return [("Content-Type", "text/plain")]

                def read(self, n=-1):
                    return b"" if n == 1 else b"ok"

            return Resp()

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr("jarvis.web_monitoring.fetcher._PinnedHTTPConnection", FakeConn)
    res = fetch_url(
        "http://example.com/test",
        resolver=lambda h, p: ["93.184.216.34"],
    )
    assert res.status_code == 200
    assert seen["kwargs"]["pinned_ip"] == "93.184.216.34"
    assert seen["kwargs"]["tls"] is False
    assert seen["headers"]["Host"] == "example.com"


def test_fetch_rejects_cross_host_redirect(monkeypatch) -> None:
    class FakeConn:
        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            pass

        def getresponse(self):
            class Resp:
                status = 302

                def getheader(self, name, default=None):
                    if name.lower() == "location":
                        return "http://127.0.0.1/"
                    return default

                def getheaders(self):
                    return []

                def read(self, n=-1):
                    return b""

            return Resp()

        def close(self):
            pass

    monkeypatch.setattr("jarvis.web_monitoring.fetcher._PinnedHTTPConnection", FakeConn)
    with pytest.raises(WebSafetyError):
        fetch_url("http://example.com/", resolver=lambda h, p: ["93.184.216.34"])


def test_fetch_caps_body_size(monkeypatch) -> None:
    class FakeConn:
        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            pass

        def getresponse(self):
            class Resp:
                status = 200

                def getheader(self, name, default=None):
                    return None

                def getheaders(self):
                    return [("Content-Type", "text/plain")]

                def read(self, n=-1):
                    # simulate endless body
                    if n == -1:
                        return b"x" * 9999
                    return b"x" * n

            return Resp()

        def close(self):
            pass

    monkeypatch.setattr("jarvis.web_monitoring.fetcher._PinnedHTTPConnection", FakeConn)
    res = fetch_url("http://example.com/", resolver=lambda h, p: ["93.184.216.34"], max_bytes=10)
    assert len(res.body) == 10
    assert res.truncated is True


def test_robots_conservative_on_error() -> None:
    policy = RobotsPolicy(ttl_seconds=60)

    def boom(*a, **k):
        raise RuntimeError("boom")

    allowed, reason = policy.is_allowed(
        "https://example.com/page", fetcher=boom, resolver=lambda h, p: ["93.184.216.34"]
    )
    assert allowed is False
    assert reason == "robots_error"


def test_robots_unsafe_target_denied() -> None:
    policy = RobotsPolicy(ttl_seconds=60)
    allowed, reason = policy.is_allowed("http://127.0.0.1/page")
    assert allowed is False


def test_pinned_connection_uses_pinned_ip_socket() -> None:
    # Real local server proves connection goes to pinned IP, not DNS hostname.
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received = {}

    def handler():
        conn, _ = server.accept()
        data = conn.recv(4096)
        received["data"] = data
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"  # noqa: E501
        )
        conn.close()

    t = threading.Thread(target=handler, daemon=True)
    t.start()
    try:
        # Call connection primitive directly (safety layer would block loopback; this verifies socket pinning).  # noqa: E501
        from jarvis.web_monitoring.fetcher import _PinnedHTTPConnection

        conn = _PinnedHTTPConnection(
            "example.com",
            port,
            pinned_ip="127.0.0.1",
            timeout=2.0,
            tls=False,
            sni=None,
            context=None,
        )
        conn.request("GET", "/pinned", headers={"Host": "example.com"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 200
        assert body == b"ok"
        assert b"Host: example.com" in received["data"]
        assert b"GET /pinned" in received["data"]
    finally:
        server.close()
        t.join(timeout=2)
