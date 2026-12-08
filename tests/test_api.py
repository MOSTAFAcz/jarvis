"""Tests for the system API endpoints."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis import __version__
from jarvis.core.config import Settings
from jarvis.core.lifecycle import GitHubWorker
from jarvis.database.database import Database
from jarvis.main import create_app


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_status(client: TestClient) -> None:
    response = client.get("/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app_name"] == "jarvis-test"
    assert body["database"] == "ok"
    assert body["version"] == __version__
    assert body["uptime_seconds"] >= 0
    assert "cpu_percent" in body["resources"]


def test_lifespan_initializes_state(client: TestClient, settings: Settings, tmp_path: Path) -> None:
    assert client.app.state.settings.app_name == "jarvis-test"
    assert client.app.state.database.path == settings.db_path
    assert (tmp_path / "jarvis.db").is_file()


def test_lifespan_cleans_up_worker_when_start_fails(
    worker_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis.core.lifecycle import lifespan

    async def failing_start(self: GitHubWorker) -> GitHubWorker:
        raise RuntimeError("worker start failed")

    monkeypatch.setattr(GitHubWorker, "start", failing_start)
    app = create_app(worker_settings)

    async def run_lifespan() -> None:
        async with lifespan(app, worker_settings):
            pass

    with pytest.raises(RuntimeError, match="worker start failed"):
        asyncio.run(run_lifespan())

    assert app.state.worker is None
    assert app.state.github_api is None
    assert app.state.incident_analyzer is None
    assert app.state.notification_engine is None


def test_status_returns_503_when_database_unavailable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Database, "check_health", lambda self: False)
    response = client.get("/status")
    assert response.status_code == 503
    body = response.json()["detail"]
    assert body["status"] == "degraded"
    assert body["database"] == "error"
