"""Shared pytest fixtures."""

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings, clear_settings_cache
from jarvis.main import create_app


@pytest.fixture(autouse=True)
def clean_jarvis_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("JARVIS_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def reset_settings_cache() -> Iterator[None]:
    clear_settings_cache()
    yield
    clear_settings_cache()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app_name="jarvis-test",
        host="127.0.0.1",
        port=8000,
        log_level="WARNING",
        db_path=tmp_path / "jarvis.db",
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def github_settings(settings: Settings) -> Settings:
    return replace(
        settings,
        github_enabled=True,
        github_webhook_secret="test-webhook-secret",
        github_webhook_max_bytes=1024,
    )


@pytest.fixture
def github_client(github_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(github_settings)) as test_client:
        yield test_client
