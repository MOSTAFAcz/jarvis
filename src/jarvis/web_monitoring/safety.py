"""SSRF and fetch safety policy for web monitoring."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from jarvis.core.redaction import redact_text

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})


class WebSafetyError(ValueError):
    pass


@dataclass(frozen=True)
class NormalizedURL:
    url: str
    scheme: str
    hostname: str
    port: int
    path: str

    @property
    def origin(self) -> str:
        default = 443 if self.scheme == "https" else 80
        suffix = "" if self.port == default else f":{self.port}"
        return f"{self.scheme}://{self.hostname}{suffix}"


@dataclass(frozen=True)
class PinnedTarget:
    hostname: str
    port: int
    ip: str
    scheme: str
    path: str


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def is_blocked_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = ipaddress.ip_address(value)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        any(
            (
                ip.is_private,
                ip.is_loopback,
                ip.is_link_local,
                ip.is_multicast,
                ip.is_reserved,
                ip.is_unspecified,
            )
        )
        or not ip.is_global
    )


def normalize_url(raw: object) -> NormalizedURL:
    if not isinstance(raw, str) or not raw.strip():
        raise WebSafetyError("url must be a non-empty string")
    text = raw.strip()
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise WebSafetyError("invalid url") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise WebSafetyError("only http/https URLs are allowed")
    if not parts.hostname:
        raise WebSafetyError("url hostname is required")
    if parts.username is not None or parts.password is not None:
        raise WebSafetyError("url credentials are not allowed")
    hostname = parts.hostname.strip().lower().rstrip(".")
    if not hostname or any(ord(ch) < 32 for ch in hostname):
        raise WebSafetyError("invalid hostname")
    if (
        hostname in _BLOCKED_HOSTNAMES
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise WebSafetyError("hostname is not allowed")
    try:
        port = parts.port or _default_port(scheme)
    except ValueError as exc:
        raise WebSafetyError("invalid url port") from exc
    if not 1 <= port <= 65535:
        raise WebSafetyError("invalid url port")
    # block literal IPs early
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None and is_blocked_ip(ip):
        raise WebSafetyError("IP address is not allowed")
    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    if parts.query:
        path = f"{path}?{parts.query}"
    host = hostname if port == _default_port(scheme) else f"{hostname}:{port}"
    normalized = urlunsplit((scheme, host, parts.path or "/", parts.query, ""))
    return NormalizedURL(url=normalized, scheme=scheme, hostname=hostname, port=port, path=path)


Resolver = Callable[[str, int], list[str]]


def default_resolver(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    results: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        ip = str(sockaddr[0])
        if ip not in seen:
            seen.add(ip)
            results.append(ip)
    return results


def resolve_pinned_targets(
    normalized: NormalizedURL,
    *,
    resolver: Resolver = default_resolver,
) -> list[PinnedTarget]:
    # literal IP host: no DNS, but still policy-checked
    try:
        literal = ipaddress.ip_address(normalized.hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if is_blocked_ip(literal):
            raise WebSafetyError("IP address is not allowed")
        return [
            PinnedTarget(
                hostname=normalized.hostname,
                port=normalized.port,
                ip=str(literal),
                scheme=normalized.scheme,
                path=normalized.path,
            )
        ]

    try:
        resolved = resolver(normalized.hostname, normalized.port)
    except WebSafetyError:
        raise
    except Exception as exc:
        raise WebSafetyError("DNS resolution failed") from exc
    if not resolved:
        raise WebSafetyError("DNS resolution returned no addresses")
    targets: list[PinnedTarget] = []
    for ip_text in resolved:
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise WebSafetyError("DNS resolution returned invalid address") from exc
        if is_blocked_ip(ip):
            raise WebSafetyError("resolved address is not allowed")
        targets.append(
            PinnedTarget(
                hostname=normalized.hostname,
                port=normalized.port,
                ip=str(ip),
                scheme=normalized.scheme,
                path=normalized.path,
            )
        )
    return targets


def validate_redirect(
    current: NormalizedURL, location: str, *, allow_cross_host: bool = False
) -> NormalizedURL:
    if (
        not isinstance(location, str)
        or not location.strip()
        or any(ord(ch) < 32 for ch in location)
    ):
        raise WebSafetyError("invalid redirect location")
    raw = location.strip()
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise WebSafetyError("invalid redirect location") from exc
    if parts.scheme and parts.scheme.lower() not in _ALLOWED_SCHEMES:
        raise WebSafetyError("redirect scheme is not allowed")
    # resolve relative redirects
    if not parts.scheme and not parts.netloc:
        suffix = "" if current.port == _default_port(current.scheme) else f":{current.port}"
        origin = f"{current.scheme}://{current.hostname}{suffix}"
        if raw.startswith("/"):
            joined = f"{origin}{raw}"
        else:
            parent = current.path.rsplit("?", 1)[0].rsplit("/", 1)[0]
            joined = f"{origin}{parent}/{raw}"
        target = normalize_url(joined)
    else:
        target = normalize_url(raw)
    if not allow_cross_host:
        same_origin = (target.scheme, target.hostname, target.port) == (
            current.scheme,
            current.hostname,
            current.port,
        )
        if not same_origin:
            raise WebSafetyError("cross-host redirect is not allowed")
    return target


def safe_url_for_log(url: str) -> str:
    try:
        n = normalize_url(url)
        return redact_text(n.origin + urlsplit(n.url).path)
    except Exception:
        return "invalid-url"
