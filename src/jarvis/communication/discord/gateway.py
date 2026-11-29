"""Outbound-only Discord HTTP gateway."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from jarvis.core.redaction import redact_text

from .config import validate_api_base_url

MAX_RESPONSE_BYTES = 65536
MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class DiscordMessage:
    id: str
    author_id: str
    content: str


class DiscordApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(redact_text(message)[:300])
        self.status_code = status_code
        self.retry_after = retry_after
        self.retryable = retryable


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        request: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise DiscordApiError("discord api redirect rejected", retryable=False)


def _safe_retry_after(value: object) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


def _response_retry_after(headers: Mapping[str, str], raw: bytes) -> float | None:
    direct = _safe_retry_after(headers.get("Retry-After"))
    if direct is not None:
        return direct
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return _safe_retry_after(payload.get("retry_after"))


def _response_detail(raw: bytes) -> str:
    if not raw:
        return ""
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return "invalid response body"
    if isinstance(payload, dict):
        message = payload.get("message")
        if message is not None:
            return redact_text(str(message))[:200]
    return "error response"


@runtime_checkable
class DiscordGateway(Protocol):
    def send_message(self, channel_id: str, content: str) -> str: ...

    def list_messages(
        self,
        channel_id: str,
        *,
        after: str | None = None,
        before: str | None = None,
        limit: int = 50,
    ) -> list[DiscordMessage]: ...

    def close(self) -> None: ...


class HttpDiscordGateway:
    def __init__(self, token: str, *, api_base_url: str, timeout_seconds: float) -> None:
        validated_url = validate_api_base_url(api_base_url)
        self._token = token
        self._api_base_url = validated_url
        self._timeout = timeout_seconds
        self._opener = build_opener(_NoRedirect())

    def __repr__(self) -> str:
        return (
            f"HttpDiscordGateway(api_base_url={self._api_base_url!r}, "
            f"timeout={self._timeout!r})"
        )

    def send_message(self, channel_id: str, content: str) -> str:
        payload = {"content": content[:2000]}
        response = self._request(
            "POST", f"/channels/{channel_id}/messages", payload=payload
        )
        message_id = response.get("id") if isinstance(response, dict) else None
        if message_id is None or not str(message_id).isdigit():
            raise DiscordApiError("discord api response missing message id", retryable=False)
        return str(message_id)

    def list_messages(
        self,
        channel_id: str,
        *,
        after: str | None = None,
        before: str | None = None,
        limit: int = 50,
    ) -> list[DiscordMessage]:
        params: dict[str, str | int] = {"limit": max(1, min(limit, 100))}
        if after is not None:
            params["after"] = after
        if before is not None:
            params["before"] = before
        response = self._request(
            "GET", f"/channels/{channel_id}/messages", query=params
        )
        if not isinstance(response, list):
            raise DiscordApiError("discord api response is not a message list", retryable=False)
        messages: list[DiscordMessage] = []
        for item in response:
            if not isinstance(item, dict):
                continue
            message_id = str(item.get("id", ""))
            author = item.get("author")
            author_id = str(author.get("id", "")) if isinstance(author, dict) else ""
            if not message_id.isdigit() or not author_id.isdigit():
                continue
            messages.append(
                DiscordMessage(
                    id=message_id,
                    author_id=author_id,
                    content=str(item.get("content", ""))[:2000],
                )
            )
        return messages

    def close(self) -> None:
        return None

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, object] | None = None,
        query: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any] | list[Any]:
        url = f"{self._api_base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        headers = {
            "Authorization": f"Bot {self._token}",
            "Accept": "application/json",
            "User-Agent": "jarvis-discord/0.2.0",
        }
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            error_body = self._read_error(exc)
            status = int(exc.code)
            raise DiscordApiError(
                f"discord api http {status} {_response_detail(error_body)}",
                status_code=status,
                retry_after=_response_retry_after(exc.headers, error_body),
                retryable=status == 429 or status == 408 or status >= 500,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise DiscordApiError("discord api unavailable", retryable=True) from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise DiscordApiError("discord api response too large", retryable=False)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except (UnicodeDecodeError, ValueError) as exc:
            raise DiscordApiError("discord api returned invalid json", retryable=False) from exc
        if not isinstance(parsed, (dict, list)):
            raise DiscordApiError("discord api returned unexpected json", retryable=False)
        return parsed

    @staticmethod
    def _read_error(error: HTTPError) -> bytes:
        try:
            return error.read(4096)
        except (OSError, ValueError):
            return b""


__all__ = [
    "DiscordApiError",
    "DiscordGateway",
    "DiscordMessage",
    "HttpDiscordGateway",
]
