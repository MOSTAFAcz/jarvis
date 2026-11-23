"""Isolated full-pipeline GitHub integration test fixtures."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.error
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from jarvis.core import lifecycle
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.api import (
    GitHubAPIClient,
    GitHubTransport,
    InstallationTokenClient,
)
from jarvis.github.auth import AppCredentials, GitHubAppJWT, InstallationTokenProvider
from jarvis.main import create_app


class FakeResponse:
    def __init__(self, payload: dict[str, Any], *, headers: dict[str, str] | None = None) -> None:
        self.data = json.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    def read(self, amount: int = -1) -> bytes:
        return self.data if amount < 0 else self.data[:amount]

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class RoutedOpener:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._routes: dict[str, deque[Any]] = defaultdict(deque)
        self.requests: list[str] = []
        self.token_path = f"/app/installations/{settings.github_installation_id}/access_tokens"

    def enqueue(self, path: str, outcome: Any) -> None:
        with self._lock:
            self._routes[path].append(outcome)

    def respond(self, path: str, payload: dict[str, Any]) -> None:
        self.enqueue(path, FakeResponse(payload))

    def fail(self, path: str, status: int, headers: dict[str, str] | None = None) -> None:
        error = urllib.error.HTTPError(
            f"https://api.github.com{path}", status, "error", headers or {}, None
        )
        self.enqueue(path, error)

    def open(self, request: Any, timeout: float | None = None) -> FakeResponse:
        path = urlparse(request.full_url).path
        with self._lock:
            self.requests.append(path)
            if path == self.token_path:
                return FakeResponse(
                    {
                        "token": "ghs_integrationtoken123456",
                        "expires_at": "2099-01-01T00:00:00Z",
                    }
                )
            outcomes = self._routes[path]
            if not outcomes:
                return FakeResponse({"error": "not configured"})
            outcome = outcomes.popleft()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@dataclass
class IntegrationEnvironment:
    settings: Settings
    client: TestClient
    opener: RoutedOpener
    database: Database
    delivery_ids: list[str] = field(default_factory=list)

    def post_webhook(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        delivery_id: str | None = None,
        signature: str | None = None,
        event_header: str | None = None,
    ) -> Any:
        delivery_id = delivery_id or str(uuid.uuid4())
        self.delivery_ids.append(delivery_id)
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if signature is None:
            digest = hmac.new(
                str(self.settings.github_webhook_secret).encode("utf-8"),
                body,
                hashlib.sha256,
            ).hexdigest()
            signature = f"sha256={digest}"
        return self.client.post(
            "/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Delivery": delivery_id,
                "X-GitHub-Event": event_header or event,
                "X-Hub-Signature-256": signature,
                "Content-Type": "application/json",
            },
        )

    def job_status(self, delivery_id: str) -> str | None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT status FROM github_jobs WHERE delivery_id = ? ORDER BY id DESC LIMIT 1",
                (delivery_id,),
            ).fetchone()
        return None if row is None else str(row["status"])

    def wait_for_job(self, delivery_id: str, timeout: float = 5.0) -> str | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.job_status(delivery_id)
            if status in {"done", "dead"}:
                return status
            time.sleep(0.02)
        return self.job_status(delivery_id)

    def audit_outcomes(self, delivery_id: str) -> list[str]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT outcome FROM github_audit WHERE delivery_id = ? ORDER BY id",
                (delivery_id,),
            ).fetchall()
        return [str(row["outcome"]) for row in rows]


@pytest.fixture
def github_environment(worker_settings: Settings, monkeypatch: pytest.MonkeyPatch):
    settings = worker_settings
    opener = RoutedOpener(settings)

    def fake_components(settings_arg: Settings):
        assert settings_arg is settings
        credentials = AppCredentials.from_settings(settings)
        signer = GitHubAppJWT(credentials)
        transport = GitHubTransport(settings, opener=opener)
        token_client = InstallationTokenClient(transport, settings.github_installation_id)
        provider = InstallationTokenProvider(signer, token_client.create_token)
        api = GitHubAPIClient(transport, provider)
        return credentials, provider, api

    monkeypatch.setattr(lifecycle, "create_github_components", fake_components)
    with TestClient(create_app(settings)) as client:
        yield IntegrationEnvironment(
            settings=settings,
            client=client,
            opener=opener,
            database=client.app.state.database,
        )
