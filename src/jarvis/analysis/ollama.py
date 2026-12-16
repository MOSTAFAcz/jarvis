"""Minimal local-only Ollama HTTP client using the standard library."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    build_opener,
)

from jarvis.core.config import normalize_ollama_base_url


class OllamaError(RuntimeError):
    retryable = False


class OllamaUnavailableError(OllamaError):
    retryable = True


class OllamaTimeoutError(OllamaError):
    retryable = True


class OllamaHTTPError(OllamaError):
    def __init__(self, status: int) -> None:
        super().__init__(f"ollama returned HTTP {status}")
        self.retryable = status == 429 or status >= 500


class OllamaResponseError(OllamaError):
    retryable = False


class OllamaMaxRetriesError(OllamaError):
    """Raised when all retry attempts have been exhausted."""

    def __init__(self, attempts: int, last_error: OllamaError) -> None:
        super().__init__(f"ollama request failed after {attempts} attempts: {last_error}")
        self.attempts = attempts
        self.last_error = last_error
        self.retryable = last_error.retryable


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise OllamaUnavailableError("ollama redirects are not allowed")


def _reject_constant(value: str) -> Any:
    raise ValueError(value)


@dataclass(frozen=True)
class OllamaClient:
    base_url: str
    model: str
    timeout_seconds: float = 30.0
    max_response_bytes: int = 65536
    max_retries: int = 3
    base_retry_delay_seconds: float = 1.0
    max_retry_delay_seconds: float = 30.0
    opener: OpenerDirector | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalize_ollama_base_url(self.base_url))
        object.__setattr__(self, "model", str(self.model).strip())
        if not self.model:
            raise ValueError("ollama_model must not be empty")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("ollama_timeout_seconds must be finite and positive")
        if self.max_response_bytes < 1:
            raise ValueError("ollama_max_response_bytes must be positive")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if not math.isfinite(self.base_retry_delay_seconds) or self.base_retry_delay_seconds < 0:
            raise ValueError("base_retry_delay_seconds must be finite and non-negative")
        if not math.isfinite(self.max_retry_delay_seconds) or self.max_retry_delay_seconds < 0:
            raise ValueError("max_retry_delay_seconds must be finite and non-negative")
        if self.max_retry_delay_seconds < self.base_retry_delay_seconds:
            raise ValueError("max_retry_delay_seconds must be >= base_retry_delay_seconds")
        if self.opener is None:
            object.__setattr__(self, "opener", build_opener(ProxyHandler({}), _NoRedirect()))

    def generate(self, *, system: str, prompt: str) -> object:
        last_error: OllamaError | None = None
        total_attempts = self.max_retries + 1
        for attempt in range(total_attempts):
            try:
                return self._generate_once(system=system, prompt=prompt)
            except OllamaError as exc:
                last_error = exc
                if not exc.retryable or attempt >= self.max_retries:
                    break
                delay = min(
                    self.base_retry_delay_seconds * (2**attempt),
                    self.max_retry_delay_seconds,
                )
                if delay > 0:
                    time.sleep(delay)
        if total_attempts <= 1 or last_error is None:
            assert last_error is not None
            raise last_error
        raise OllamaMaxRetriesError(total_attempts, last_error) from last_error

    def _generate_once(self, *, system: str, prompt: str) -> object:
        body = json.dumps(
            {
                "model": self.model,
                "system": system,
                "prompt": prompt,
                "stream": False,
                "format": "json",
            }
        ).encode("utf-8")
        request = Request(
            f"{self.base_url}/api/generate",
            data=body,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            assert self.opener is not None
            with self.opener.open(request, timeout=self.timeout_seconds) as response:
                raw = response.read(self.max_response_bytes + 1)
        except HTTPError as exc:
            exc.close()
            raise OllamaHTTPError(int(exc.code)) from None
        except TimeoutError as exc:
            raise OllamaTimeoutError("ollama request timed out") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise OllamaTimeoutError("ollama request timed out") from exc
            raise OllamaUnavailableError("ollama is unavailable") from exc
        except OSError as exc:
            raise OllamaUnavailableError("ollama is unavailable") from exc
        if len(raw) > self.max_response_bytes:
            raise OllamaResponseError("ollama response exceeded the configured size limit")
        try:
            envelope = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise OllamaResponseError("ollama returned invalid JSON") from None
        if not isinstance(envelope, dict):
            raise OllamaResponseError("ollama returned an invalid response")
        if envelope.get("error"):
            raise OllamaResponseError("ollama returned an error")
        content = envelope.get("response")
        if isinstance(content, str):
            try:
                return json.loads(content, parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                raise OllamaResponseError("ollama returned invalid analysis JSON") from None
        if isinstance(content, dict):
            return content
        raise OllamaResponseError("ollama returned no analysis payload")
