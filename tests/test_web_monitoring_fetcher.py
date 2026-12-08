import http.client
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jarvis.web_monitoring import fetcher
from jarvis.web_monitoring.fetcher import fetch_url
from jarvis.web_monitoring.safety import WebSafetyError, resolve_pinned_targets


class _Handler(BaseHTTPRequestHandler):
    body = b"ok"
    status = 200
    extra_headers: dict[str, str] = {}

    def do_GET(self):  # noqa: N802
        data = self.body
        self.send_response(self.status)
        for k, v in self.extra_headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return


def _server(handler):
    srv = HTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t


def test_fetch_uses_pinned_ip_no_unprotected_dns(monkeypatch) -> None:
    class H(_Handler):
        body = b"hello"

    srv, _ = _server(H)
    port = srv.server_port
    try:

        def fake_resolve(normalized, resolver=None):
            return [
                fetcher.PinnedTarget(
                    normalized.hostname,
                    normalized.port,
                    "93.184.216.34",
                    normalized.scheme,
                    normalized.path,
                )
            ]

        seen: dict[str, object] = {}
        real_socket = socket.socket

        class FakeSocket:
            def __init__(self, family=-1, type=-1, proto=-1, fileno=None):
                self._sock = real_socket(family, type, proto, fileno)

            def settimeout(self, value):
                return self._sock.settimeout(value)

            def connect(self, address):
                seen["address"] = address
                host, port_ = address
                return self._sock.connect(("127.0.0.1", port))

            def close(self):
                return self._sock.close()

            def __getattr__(self, name):
                return getattr(self._sock, name)

        def forbidden_getaddrinfo(*args, **kwargs):
            raise AssertionError("DNS resolution must not happen during pinned connect")

        monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
        monkeypatch.setattr(fetcher.socket, "socket", FakeSocket)
        monkeypatch.setattr(fetcher.socket, "getaddrinfo", forbidden_getaddrinfo)
        res = fetch_url("http://example.com/", max_bytes=100)
        assert res.body == b"hello"
        assert seen["address"] == ("93.184.216.34", 80)
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_blocks_private_resolution() -> None:
    with pytest.raises(WebSafetyError):
        fetch_url("https://example.com/", resolver=lambda h, p: ["127.0.0.1"])


def test_fetch_rejects_cross_host_redirect(monkeypatch) -> None:
    class H(_Handler):
        status = 302
        extra_headers = {"Location": "https://other.example/"}

    srv, _ = _server(H)
    port = srv.server_port
    try:

        def fake_resolve(normalized, resolver=None):
            return [
                fetcher.PinnedTarget(
                    normalized.hostname,
                    normalized.port,
                    "93.184.216.34",
                    normalized.scheme,
                    normalized.path,
                )
            ]

        def fake_build(target, timeout, context):
            return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)

        monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
        monkeypatch.setattr(fetcher, "_build_connection", fake_build)
        with pytest.raises(WebSafetyError, match="cross-host redirect"):
            fetch_url("http://example.com/", max_redirects=2)
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_size_limit(monkeypatch) -> None:
    class H(_Handler):
        body = b"0123456789"

    srv, _ = _server(H)
    port = srv.server_port
    try:

        def fake_resolve(normalized, resolver=None):
            return [
                fetcher.PinnedTarget(
                    normalized.hostname,
                    normalized.port,
                    "93.184.216.34",
                    normalized.scheme,
                    normalized.path,
                )
            ]

        def fake_build(target, timeout, context):
            return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)

        monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
        monkeypatch.setattr(fetcher, "_build_connection", fake_build)
        res = fetch_url("http://example.com/", max_bytes=5)
        assert res.body == b"01234"
        assert res.truncated is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_timeout(monkeypatch) -> None:
    def fake_resolve(normalized, resolver=None):
        return [
            fetcher.PinnedTarget(
                normalized.hostname,
                normalized.port,
                "93.184.216.34",
                normalized.scheme,
                normalized.path,
            )
        ]

    class Boom:
        def request(self, *a, **k):
            raise TimeoutError("timed out")

        def close(self):
            return None

    monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
    monkeypatch.setattr(fetcher, "_build_connection", lambda *a, **k: Boom())
    with pytest.raises(TimeoutError):
        fetch_url("http://example.com/", timeout_seconds=0.01)


def test_fetch_redirect_to_private_blocked(monkeypatch) -> None:
    class H(_Handler):
        status = 302
        extra_headers = {"Location": "http://127.0.0.1/private"}

    srv, _ = _server(H)
    port = srv.server_port
    try:

        def fake_resolve(normalized, resolver=None):
            if normalized.hostname == "example.com":
                return [
                    fetcher.PinnedTarget(
                        normalized.hostname,
                        normalized.port,
                        "93.184.216.34",
                        normalized.scheme,
                        normalized.path,
                    )
                ]
            return resolve_pinned_targets(normalized, resolver=lambda h, p: ["127.0.0.1"])

        def fake_build(target, timeout, context):
            return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)

        monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
        monkeypatch.setattr(fetcher, "_build_connection", fake_build)
        with pytest.raises(WebSafetyError):
            fetch_url("http://example.com/", max_redirects=2, allow_cross_host_redirects=True)
    finally:
        srv.shutdown()
        srv.server_close()


def test_tls_context_used_for_https(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_resolve(normalized, resolver=None):
        return [
            fetcher.PinnedTarget(
                normalized.hostname,
                normalized.port,
                "93.184.216.34",
                normalized.scheme,
                normalized.path,
            )
        ]

    class FakeConn:
        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            raise ssl.SSLCertVerificationError("cert failed")

        def close(self):
            return None

    def fake_build(target, timeout, context):
        seen["context"] = context
        seen["sni"] = target.hostname
        return FakeConn()

    monkeypatch.setattr(fetcher, "resolve_pinned_targets", fake_resolve)
    monkeypatch.setattr(fetcher, "_build_connection", fake_build)
    with pytest.raises(ssl.SSLCertVerificationError):
        fetch_url("https://example.com/")
    assert isinstance(seen["context"], ssl.SSLContext)
