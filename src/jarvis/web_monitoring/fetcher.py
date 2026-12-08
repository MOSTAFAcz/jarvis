"""Safe HTTP fetcher for web monitoring (no JS/cookies/auth)."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass

from .safety import (
    PinnedTarget,
    WebSafetyError,
    default_resolver,
    normalize_url,
    resolve_pinned_targets,
    validate_redirect,
)

_ALLOWED_METHODS = frozenset({"GET", "HEAD"})



class FetchLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    elapsed_ms: int
    content_length: int | None
    truncated: bool


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        timeout: float,
        tls: bool,
        sni: str | None,
        context: ssl.SSLContext | None,
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip
        self._tls = tls
        self._sni = sni
        self._context = context

    def connect(self) -> None:
        # Connect to the pinned IP only; no hostname DNS resolution.
        ip = ipaddress.ip_address(self._pinned_ip)
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect((self._pinned_ip, self.port))
            if self._tls:
                assert self._context is not None
                sock = self._context.wrap_socket(sock, server_hostname=self._sni)
            self.sock = sock
        except Exception:
            sock.close()
            raise


def _build_connection(
    target: PinnedTarget, *, timeout: float, context: ssl.SSLContext | None
) -> http.client.HTTPConnection:
    if target.scheme == "https":
        return _PinnedHTTPConnection(
            target.hostname,
            target.port,
            pinned_ip=target.ip,
            timeout=timeout,
            tls=True,
            sni=target.hostname,
            context=context,
        )
    return _PinnedHTTPConnection(
        target.hostname,
        target.port,
        pinned_ip=target.ip,
        timeout=timeout,
        tls=False,
        sni=None,
        context=None,
    )


def _read_limited(response: http.client.HTTPResponse, max_bytes: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    truncated = False
    while True:
        chunk = response.read(min(65536, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            chunks.append(chunk[: max(0, max_bytes - (total - len(chunk)))])
            truncated = True
            # drain not necessary; we will close connection
            break
        chunks.append(chunk)
        if total == max_bytes:
            # peek one byte to detect truncation
            extra = response.read(1)
            if extra:
                truncated = True
            break
    return b"".join(chunks), truncated


def fetch_url(
    raw_url: str,
    *,
    method: str = "GET",
    timeout_seconds: float = 10.0,
    max_bytes: int = 262144,
    max_redirects: int = 3,
    allow_cross_host_redirects: bool = False,
    user_agent: str = "JarvisWebMonitor/1.0",
    resolver: Callable[[str, int], list[str]] = default_resolver,
    ssl_context_factory: Callable[[], ssl.SSLContext] = ssl.create_default_context,
) -> FetchResult:
    if method.upper() not in _ALLOWED_METHODS:
        raise ValueError("method must be GET or HEAD")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if max_redirects < 0:
        raise ValueError("max_redirects must be >= 0")

    current = normalize_url(raw_url)
    method_u = method.upper()
    redirects = 0
    while True:
        targets = resolve_pinned_targets(current, resolver=resolver)
        result: FetchResult | None = None
        last_error: Exception | None = None
        for target in targets:
            context = ssl_context_factory() if target.scheme == "https" else None
            conn = _build_connection(target, timeout=timeout_seconds, context=context)
            started = time.monotonic()
            try:
                path = target.path or "/"
                host_header = (
                    current.hostname
                    if current.port in (80, 443)
                    else f"{current.hostname}:{current.port}"
                )
                headers = {
                    "Host": host_header,
                    "User-Agent": user_agent,
                    "Accept": "text/html,text/plain,application/xml;q=0.9,*/*;q=0.1",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                }
                conn.request(method_u, path, body=None, headers=headers)
                response = conn.getresponse()
                location = response.getheader("Location")
                status = int(response.status)
                # Redirect handling before reading body
                if status in {301, 302, 303, 307, 308}:
                    response.read()  # drain small
                    conn.close()
                    if not location:
                        raise FetchLimitError("redirect response missing Location header")
                    redirects += 1
                    if redirects > max_redirects:
                        raise FetchLimitError("too many redirects")
                    next_url = validate_redirect(
                        current, location, allow_cross_host=allow_cross_host_redirects
                    )
                    # re-validate DNS for redirect target on next loop
                    current = next_url
                    result = None
                    last_error = None
                    break  # break target loop, continue while loop
                body = b"" if method_u == "HEAD" else b""
                truncated = False
                if method_u != "HEAD":
                    body, truncated = _read_limited(response, max_bytes)
                elapsed_ms = int((time.monotonic() - started) * 1000)
                headers_out = {k.lower(): v for k, v in response.getheaders()}
                cl = headers_out.get("content-length")
                content_length = int(cl) if cl and cl.isdigit() else (len(body) if body else None)
                conn.close()
                result = FetchResult(
                    url=normalize_url(raw_url).url,
                    final_url=current.url,
                    status_code=status,
                    headers=headers_out,
                    body=body,
                    elapsed_ms=elapsed_ms,
                    content_length=content_length,
                    truncated=truncated,
                )
                last_error = None
                break
            except (WebSafetyError, FetchLimitError):
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            except Exception as exc:  # try next resolved IP for connect errors
                last_error = exc
                try:
                    conn.close()
                except Exception:
                    pass
                continue
        if result is not None:
            return result
        if last_error is not None:
            raise last_error
        # redirect case continues while-loop
        continue
