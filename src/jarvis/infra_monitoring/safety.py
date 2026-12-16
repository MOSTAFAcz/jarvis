"""Target validation and SSRF-lite policy for server/network monitoring.

Unlike web monitoring, local network targets (loopback, RFC1918, link-local) are
legitimate: the assistant exists to watch its own LAN and gateway. The policy
therefore allows private ranges but always blocks cloud metadata endpoints and
obviously malformed target strings.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable

from jarvis.core.redaction import redact_text

_HOST_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,253}$")
_SERVICE_RE = re.compile(r"^[A-Za-z0-9_.@:-]{1,128}$")
_FORBIDDEN_HOSTNAMES = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
    }
)
_FORBIDDEN_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)


class InfraSafetyError(ValueError):
    pass


def is_forbidden_ip(
    value: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    ip = (
        value
        if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address))
        else ipaddress.ip_address(value)
    )
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip in _FORBIDDEN_IPS


def validate_address(kind: str, address: object) -> str:
    """Validate and normalize a target address for the given target kind."""
    if not isinstance(address, str):
        raise InfraSafetyError("address must be a string")
    text = address.strip()
    if not text or any(ord(ch) < 33 for ch in text):
        raise InfraSafetyError("address must be non-empty without control characters")
    if "://" in text or "@" in text:
        raise InfraSafetyError("address must not contain schemes or credentials")
    lowered = text.lower().rstrip(".")
    if lowered in _FORBIDDEN_HOSTNAMES or lowered.endswith(".internal"):
        if lowered != "jarvis.internal":
            raise InfraSafetyError("address is a forbidden metadata hostname")
    if kind == "service":
        if not _SERVICE_RE.match(text):
            raise InfraSafetyError("service unit name contains unsupported characters")
        return text
    if kind in {"host", "tcp", "dns", "icmp"}:
        if len(text) > 253 or not _HOST_RE.match(text):
            raise InfraSafetyError("address is not a valid hostname or IP address")
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            return text
        if is_forbidden_ip(ip):
            raise InfraSafetyError("address is a forbidden metadata IP")
        return text
    raise InfraSafetyError(f"unsupported target kind: {kind}")


def validate_port(kind: str, port: object) -> int | None:
    if kind != "tcp":
        if port not in (None, 0, ""):
            raise InfraSafetyError("port is only valid for tcp targets")
        return None
    if isinstance(port, bool) or port is None:
        raise InfraSafetyError("tcp targets require a port")
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise InfraSafetyError("invalid port") from exc
    if not 1 <= value <= 65535:
        raise InfraSafetyError("port must be between 1 and 65535")
    return value


Resolver = Callable[[str, int], list[str]]


def default_resolver(hostname: str, port: int = 0) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    results: list[str] = []
    seen: set[str] = set()
    for info in infos:
        ip = str(info[4][0])
        if ip not in seen:
            seen.add(ip)
            results.append(ip)
    return results


def resolve_allowed(hostname: str, *, resolver: Resolver = default_resolver) -> list[str]:
    """Resolve a hostname and drop forbidden metadata addresses.

    Raises ``InfraSafetyError`` when resolution yields no usable address.
    """
    try:
        resolved = resolver(hostname, 0)
    except Exception as exc:
        raise InfraSafetyError("DNS resolution failed") from exc
    allowed: list[str] = []
    for value in resolved:
        try:
            ip = ipaddress.ip_address(value)
        except ValueError as exc:
            raise InfraSafetyError("resolver returned an invalid address") from exc
        if not is_forbidden_ip(ip):
            allowed.append(str(ip))
    if not allowed:
        raise InfraSafetyError("target resolves only to forbidden addresses")
    return allowed


def safe_target_detail(value: object, limit: int = 200) -> str:
    text = redact_text(" ".join(str(value).split()))
    return text[:limit]
