"""Tests for configuration loading and validation."""

import math
from dataclasses import replace
from pathlib import Path

import pytest

from jarvis.core.config import Settings, clear_settings_cache, get_settings, load_settings


def test_defaults_when_no_config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert load_settings(environ={}) == Settings()


def test_toml_values_are_loaded(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[app]\nname = "toml-app"\nlog_level = "debug"\n'
        '[server]\nhost = "127.0.0.1"\nport = 9000\n'
        '[database]\npath = "custom.db"\n',
        encoding="utf-8",
    )
    settings = load_settings(config_path=path, environ={})
    assert settings.app_name == "toml-app"
    assert settings.log_level == "DEBUG"
    assert settings.host == "127.0.0.1"
    assert settings.port == 9000
    assert settings.db_path == Path("custom.db")


def test_environment_overrides_toml(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[app]\nname = "toml-app"\n[server]\nport = 9000\n', encoding="utf-8")
    settings = load_settings(
        config_path=path,
        environ={"JARVIS_APP_NAME": "env-app", "JARVIS_PORT": "9100"},
    )
    assert settings.app_name == "env-app"
    assert settings.port == 9100


def test_explicit_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Config file not found"):
        load_settings(config_path=tmp_path / "missing.toml", environ={})


def test_invalid_toml_raises(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("not = [valid", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid TOML"):
        load_settings(config_path=path, environ={})


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"JARVIS_PORT": "0"}, "port must be between"),
        ({"JARVIS_PORT": "abc"}, "Invalid port"),
        ({"JARVIS_LOG_LEVEL": "LOUD"}, "invalid log level"),
        ({"JARVIS_APP_NAME": "   "}, "app_name must not be empty"),
        ({"JARVIS_HOST": "0.0.0.0"}, "host must be a loopback IP address"),
        ({"JARVIS_HOST": "localhost"}, "host must be a loopback IP address"),
    ],
)
def test_invalid_settings_rejected(environ: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_settings(environ=environ)


def test_host_whitespace_is_normalized() -> None:
    settings = load_settings(environ={"JARVIS_HOST": " 127.0.0.1 "})
    assert settings.host == "127.0.0.1"


def test_boolean_port_rejected(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[server]\nport = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid port"):
        load_settings(config_path=path, environ={})


def test_get_settings_is_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JARVIS_PORT", "7000")
    first = get_settings()
    monkeypatch.setenv("JARVIS_PORT", "7001")
    assert get_settings() is first
    assert first.port == 7000

    clear_settings_cache()
    second = get_settings()
    assert second is not first
    assert second.port == 7001


def test_github_is_disabled_by_default() -> None:
    settings = load_settings(environ={})
    assert settings.github_enabled is False
    assert settings.github_worker_enabled is False
    assert settings.github_webhook_secret is None


def test_worker_requires_github_enabled() -> None:
    with pytest.raises(ValueError, match="github_worker_enabled requires github_enabled=True"):
        load_settings(environ={"JARVIS_GITHUB_WORKER_ENABLED": "true"})


def test_replace_cannot_bypass_worker_validation() -> None:
    settings = load_settings(environ={})
    with pytest.raises(ValueError, match="github_worker_enabled requires github_enabled=True"):
        replace(settings, github_worker_enabled=True)


def test_retry_max_cannot_be_less_than_retry_base() -> None:
    with pytest.raises(ValueError, match="github_retry_max_seconds must be >="):
        load_settings(
            environ={
                "JARVIS_GITHUB_RETRY_BASE_SECONDS": "10",
                "JARVIS_GITHUB_RETRY_MAX_SECONDS": "5",
            }
        )


def test_replace_cannot_bypass_retry_validation() -> None:
    settings = load_settings(environ={})
    with pytest.raises(ValueError, match="github_retry_base_seconds must be positive"):
        replace(settings, github_retry_base_seconds=0)


def test_worker_lease_must_cover_api_timeouts(worker_settings: Settings) -> None:
    with pytest.raises(ValueError, match="github_job_lease_seconds must be at least"):
        replace(worker_settings, github_job_lease_seconds=10)


def test_github_settings_are_loaded_from_environment(tmp_path: Path) -> None:
    key = tmp_path / "app.pem"
    key.write_text("private-key", encoding="utf-8")
    key.chmod(0o600)
    settings = load_settings(
        environ={
            "JARVIS_GITHUB_ENABLED": "true",
            "JARVIS_GITHUB_WORKER_ENABLED": "yes",
            "JARVIS_GITHUB_APP_ID": "12345",
            "JARVIS_GITHUB_INSTALLATION_ID": "67890",
            "JARVIS_GITHUB_PRIVATE_KEY_PATH": str(key),
            "JARVIS_GITHUB_WEBHOOK_SECRET": "webhook-secret",
            "JARVIS_GITHUB_WEBHOOK_MAX_BYTES": "2048",
            "JARVIS_GITHUB_API_BASE_URL": "https://ghe.example.com/",
            "JARVIS_GITHUB_API_TIMEOUT_SECONDS": "7.5",
            "JARVIS_GITHUB_ALLOWED_API_ORIGINS": "https://api.github.com, https://ghe.example.com/",
            "JARVIS_GITHUB_QUEUE_POLL_SECONDS": "2.5",
            "JARVIS_GITHUB_JOB_LEASE_SECONDS": "120",
            "JARVIS_GITHUB_RETRY_BASE_SECONDS": "2",
            "JARVIS_GITHUB_RETRY_MAX_SECONDS": "30",
            "JARVIS_GITHUB_MAX_ATTEMPTS": "3",
        }
    )
    assert settings.github_enabled is True
    assert settings.github_worker_enabled is True
    assert settings.github_app_id == "12345"
    assert settings.github_installation_id == 67890
    assert settings.github_private_key_path == key
    assert settings.github_webhook_secret == "webhook-secret"
    assert settings.github_webhook_max_bytes == 2048
    assert settings.github_api_base_url == "https://ghe.example.com/"
    assert settings.github_api_timeout_seconds == 7.5
    assert settings.github_allowed_api_origins == (
        "https://api.github.com",
        "https://ghe.example.com",
    )
    assert settings.github_queue_poll_seconds == 2.5
    assert settings.github_job_lease_seconds == 120
    assert settings.github_retry_base_seconds == 2
    assert settings.github_retry_max_seconds == 30
    assert settings.github_max_attempts == 3


def test_github_enabled_requires_private_key_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="github_private_key_path"):
        load_settings(
            environ={
                "JARVIS_GITHUB_ENABLED": "true",
                "JARVIS_GITHUB_APP_ID": "12345",
                "JARVIS_GITHUB_INSTALLATION_ID": "67890",
                "JARVIS_GITHUB_WEBHOOK_SECRET": "webhook-secret",
                "JARVIS_GITHUB_PRIVATE_KEY_PATH": str(tmp_path / "missing.pem"),
            }
        )


def test_github_private_key_must_not_be_world_readable(tmp_path: Path) -> None:
    key = tmp_path / "app.pem"
    key.write_text("private-key", encoding="utf-8")
    key.chmod(0o644)
    with pytest.raises(ValueError, match="group/world accessible"):
        load_settings(
            environ={
                "JARVIS_GITHUB_ENABLED": "true",
                "JARVIS_GITHUB_APP_ID": "12345",
                "JARVIS_GITHUB_INSTALLATION_ID": "67890",
                "JARVIS_GITHUB_WEBHOOK_SECRET": "webhook-secret",
                "JARVIS_GITHUB_PRIVATE_KEY_PATH": str(key),
            }
        )


def test_github_app_id_must_be_digits(tmp_path: Path) -> None:
    key = tmp_path / "app.pem"
    key.write_text("private-key", encoding="utf-8")
    key.chmod(0o600)
    with pytest.raises(ValueError, match="github_app_id must contain only digits"):
        load_settings(
            environ={
                "JARVIS_GITHUB_ENABLED": "true",
                "JARVIS_GITHUB_APP_ID": "not-a-number",
                "JARVIS_GITHUB_INSTALLATION_ID": "67890",
                "JARVIS_GITHUB_WEBHOOK_SECRET": "webhook-secret",
                "JARVIS_GITHUB_PRIVATE_KEY_PATH": str(key),
            }
        )


def test_github_api_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError, match="github_api_timeout_seconds must be positive"):
        load_settings(environ={"JARVIS_GITHUB_API_TIMEOUT_SECONDS": "0"})


def test_github_api_base_origin_must_be_explicitly_trusted() -> None:
    with pytest.raises(ValueError, match="not explicitly trusted"):
        load_settings(
            environ={
                "JARVIS_GITHUB_API_BASE_URL": "https://evil.example",
                "JARVIS_GITHUB_ALLOWED_API_ORIGINS": "https://api.github.com",
            }
        )


def test_github_origin_must_use_https() -> None:
    with pytest.raises(ValueError, match="Invalid GitHub API origin"):
        load_settings(
            environ={"JARVIS_GITHUB_ALLOWED_API_ORIGINS": "http://api.github.com"}
        )


def test_webhook_secret_is_redacted_from_repr() -> None:
    settings = Settings(github_webhook_secret="super-secret")
    assert "super-secret" not in repr(settings)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_float_settings_must_be_finite(value: str) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        load_settings(environ={"JARVIS_GITHUB_API_TIMEOUT_SECONDS": value})


def test_replace_rejects_non_finite_float() -> None:
    with pytest.raises(ValueError, match="must be finite"):
        replace(Settings(), github_retry_base_seconds=float("nan"))


@pytest.mark.parametrize("suffix", ["?x=1", "#fragment"])
def test_github_api_base_url_rejects_query_and_fragment(suffix: str) -> None:
    with pytest.raises(ValueError, match="Invalid GitHub API base URL"):
        load_settings(environ={"JARVIS_GITHUB_API_BASE_URL": f"https://api.github.com{suffix}"})


def test_github_app_id_is_normalized(tmp_path: Path) -> None:
    key = tmp_path / "app.pem"
    key.write_bytes(b"not-used-by-config-validation")
    key.chmod(0o600)
    settings = load_settings(
        environ={
            "JARVIS_GITHUB_ENABLED": "true",
            "JARVIS_GITHUB_APP_ID": " 12345 ",
            "JARVIS_GITHUB_INSTALLATION_ID": "67890",
            "JARVIS_GITHUB_WEBHOOK_SECRET": "webhook-secret",
            "JARVIS_GITHUB_PRIVATE_KEY_PATH": str(key),
        }
    )
    assert settings.github_app_id == "12345"


def test_ai_analysis_is_disabled_by_default() -> None:
    settings = load_settings(environ={})
    assert settings.ai_analysis_enabled is False
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.ollama_model == "llama3.2:3b"
    assert settings.ollama_timeout_seconds == 30.0
    assert settings.ollama_max_response_bytes == 65536


def test_ollama_settings_are_loaded_from_environment() -> None:
    settings = load_settings(
        environ={
            "JARVIS_AI_ANALYSIS_ENABLED": "true",
            "JARVIS_OLLAMA_BASE_URL": " http://127.0.0.1:11434/ ",
            "JARVIS_OLLAMA_MODEL": " local-model ",
            "JARVIS_OLLAMA_TIMEOUT_SECONDS": "12.5",
            "JARVIS_OLLAMA_MAX_RESPONSE_BYTES": "4096",
        }
    )
    assert settings.ai_analysis_enabled is True
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.ollama_model == "local-model"
    assert settings.ollama_timeout_seconds == 12.5
    assert settings.ollama_max_response_bytes == 4096


@pytest.mark.parametrize(
    "value",
    [
        "https://127.0.0.1:11434",
        "http://localhost:11434",
        "http://192.168.1.10:11434",
        "http://user@127.0.0.1:11434",
        "http://127.0.0.1:11434/api",
        "http://127.0.0.1:11434?x=1",
        "http://127.0.0.1:11434#frag",
    ],
)
def test_ollama_base_url_must_be_local_http_endpoint(value: str) -> None:
    with pytest.raises(ValueError, match="ollama_base_url"):
        load_settings(environ={"JARVIS_OLLAMA_BASE_URL": value})


def test_ai_analysis_requires_model() -> None:
    with pytest.raises(ValueError, match="ollama_model is required"):
        load_settings(
            environ={"JARVIS_AI_ANALYSIS_ENABLED": "true", "JARVIS_OLLAMA_MODEL": " "}
        )


def test_ollama_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError, match="ollama_timeout_seconds must be positive"):
        load_settings(environ={"JARVIS_OLLAMA_TIMEOUT_SECONDS": "0"})


def test_ollama_max_response_bytes_must_be_positive() -> None:
    with pytest.raises(ValueError, match="ollama_max_response_bytes must be positive"):
        load_settings(environ={"JARVIS_OLLAMA_MAX_RESPONSE_BYTES": "0"})


def test_worker_lease_must_cover_ollama_timeout(analysis_settings: Settings) -> None:
    with pytest.raises(ValueError, match="github_job_lease_seconds must be at least"):
        replace(analysis_settings, github_job_lease_seconds=60)


def test_worker_lease_covers_analysis_budget(analysis_settings: Settings) -> None:
    minimum = math.ceil(
        analysis_settings.github_api_timeout_seconds * 4
        + analysis_settings.ollama_timeout_seconds * 4
        + 5
    )
    assert analysis_settings.github_job_lease_seconds >= minimum
