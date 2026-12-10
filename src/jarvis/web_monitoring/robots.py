"""Robots.txt policy with conservative cache."""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.robotparser import RobotFileParser

from .fetcher import fetch_url
from .safety import WebSafetyError, normalize_url


@dataclass
class _CacheEntry:
    parser: RobotFileParser
    expires_at: float


class RobotsPolicy:
    def __init__(
        self, *, ttl_seconds: int = 3600, user_agent: str = "JarvisWebMonitor/1.0"
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be positive")
        self.ttl_seconds = ttl_seconds
        self.user_agent = user_agent
        self._cache: dict[str, _CacheEntry] = {}

    def _robots_url(self, url: str) -> str:
        n = normalize_url(url)
        path = "/robots.txt"
        default_port = 443 if n.scheme == "https" else 80
        suffix = "" if n.port == default_port else f":{n.port}"
        return f"{n.scheme}://{n.hostname}{suffix}{path}"

    def is_allowed(
        self,
        url: str,
        *,
        fetcher=fetch_url,
        resolver=None,
        timeout_seconds: float = 5.0,
        max_bytes: int = 65536,
    ) -> tuple[bool, str]:
        try:
            n = normalize_url(url)
        except WebSafetyError:
            return False, "robots_unsafe"
        key = n.origin
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached and cached.expires_at > now:
            allowed = cached.parser.can_fetch(self.user_agent, n.url)
            return allowed, "cache"
        try:
            robots_url = self._robots_url(n.url)
        except WebSafetyError:
            return False, "robots_unsafe"
        parser = RobotFileParser()
        parser.set_url(robots_url)
        try:
            kwargs = {
                "method": "GET",
                "timeout_seconds": timeout_seconds,
                "max_bytes": max_bytes,
                "max_redirects": 2,
                "allow_cross_host_redirects": False,
                "user_agent": self.user_agent,
            }
            if resolver is not None:
                kwargs["resolver"] = resolver
            result = fetcher(robots_url, **kwargs)
            if result.status_code == 200 and not result.truncated:
                text = result.body.decode("utf-8", errors="replace")
                parser.parse(text.splitlines())
                self._cache[key] = _CacheEntry(parser=parser, expires_at=now + self.ttl_seconds)
                return parser.can_fetch(self.user_agent, n.url), "fetched"
            if result.status_code in {401, 403}:
                # conservative
                parser.parse(["User-agent: *", "Disallow: /"])
                ttl = min(self.ttl_seconds, 300)
                self._cache[key] = _CacheEntry(parser=parser, expires_at=now + ttl)
                return False, f"status:{result.status_code}"
            if 400 <= result.status_code < 500:
                # missing robots => allow by convention, except auth/forbidden handled above
                parser.parse([])
                self._cache[key] = _CacheEntry(parser=parser, expires_at=now + self.ttl_seconds)
                return True, f"status:{result.status_code}"
            # 5xx or unusual -> conservative deny for short period
            parser.parse(["User-agent: *", "Disallow: /"])
            ttl = min(self.ttl_seconds, 300)
            self._cache[key] = _CacheEntry(parser=parser, expires_at=now + ttl)
            return False, f"status:{result.status_code}"
        except WebSafetyError:
            # robots endpoint unsafe => deny
            return False, "robots_unsafe"
        except Exception:
            # conservative on fetch/parse errors
            return False, "robots_error"
