"""Shared pytest fixtures."""

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from jarvis.core.config import Settings, clear_settings_cache
from jarvis.github.queue import QueueConfig
from jarvis.github.worker import queue_config_from_settings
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
def github_settings(settings: Settings, generated_rsa_key) -> Settings:
    _, key_path = generated_rsa_key
    return replace(
        settings,
        github_enabled=True,
        github_app_id="12345",
        github_installation_id=67890,
        github_private_key_path=key_path,
        github_webhook_secret="test-webhook-secret",
        github_webhook_max_bytes=1024,
    )


@pytest.fixture
def github_client(github_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(github_settings)) as test_client:
        yield test_client


@pytest.fixture
def worker_settings(settings: Settings, generated_rsa_key) -> Settings:
    _, key_path = generated_rsa_key
    return replace(
        settings,
        github_enabled=True,
        github_worker_enabled=True,
        github_app_id="12345",
        github_installation_id=67890,
        github_private_key_path=key_path,
        github_webhook_secret="test-webhook-secret",
        github_queue_poll_seconds=0.01,
        github_job_lease_seconds=60,
        github_retry_base_seconds=0.01,
        github_retry_max_seconds=0.05,
        github_max_attempts=3,
    )


@pytest.fixture
def analysis_settings(worker_settings: Settings) -> Settings:
    return replace(
        worker_settings,
        ai_analysis_enabled=True,
        github_job_lease_seconds=240,
    )


@pytest.fixture
def queue_config(worker_settings: Settings) -> QueueConfig:
    return queue_config_from_settings(worker_settings)


@pytest.fixture
def generated_rsa_key(tmp_path: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "app.pem"
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    return key, path


@pytest.fixture
def github_auth_settings(settings: Settings, generated_rsa_key) -> Settings:
    _, key_path = generated_rsa_key
    return replace(
        settings,
        github_enabled=True,
        github_app_id="12345",
        github_installation_id=67890,
        github_private_key_path=key_path,
        github_webhook_secret="test-webhook-secret",
        github_api_timeout_seconds=2.0,
    )


@pytest.fixture
def github_worker_auth_settings(github_auth_settings: Settings) -> Settings:
    return replace(
        github_auth_settings,
        github_worker_enabled=True,
        github_queue_poll_seconds=0.01,
        github_job_lease_seconds=60,
        github_retry_base_seconds=0.01,
        github_retry_max_seconds=0.05,
        github_max_attempts=3,
    )
