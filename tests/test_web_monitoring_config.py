from dataclasses import replace

import pytest

from jarvis.core.config import Settings, load_settings


def test_web_monitoring_disabled_by_default() -> None:
    settings = load_settings(environ={})
    assert settings.web_monitoring_enabled is False
    assert settings.web_monitoring_worker_enabled is False
    assert settings.web_monitoring_default_timeout_seconds == 10.0
    assert settings.web_monitoring_max_bytes == 262144
    assert settings.web_monitoring_max_redirects == 3
    assert settings.web_monitoring_min_interval_seconds == 60
    assert settings.web_monitoring_user_agent == "JarvisWebMonitor/1.0"


def test_web_monitoring_worker_requires_enabled() -> None:
    with pytest.raises(
        ValueError, match="web_monitoring_worker_enabled requires web_monitoring_enabled=True"
    ):
        load_settings(environ={"JARVIS_WEB_MONITORING_WORKER_ENABLED": "true"})


def test_web_monitoring_settings_loaded_from_env() -> None:
    settings = load_settings(
        environ={
            "JARVIS_WEB_MONITORING_ENABLED": "true",
            "JARVIS_WEB_MONITORING_WORKER_ENABLED": "yes",
            "JARVIS_WEB_MONITORING_DEFAULT_TIMEOUT_SECONDS": "7.5",
            "JARVIS_WEB_MONITORING_MAX_BYTES": "1024",
            "JARVIS_WEB_MONITORING_MAX_REDIRECTS": "0",
            "JARVIS_WEB_MONITORING_MIN_INTERVAL_SECONDS": "120",
            "JARVIS_WEB_MONITORING_USER_AGENT": "JarvisWebMonitor/test",
        }
    )
    assert settings.web_monitoring_enabled is True
    assert settings.web_monitoring_worker_enabled is True
    assert settings.web_monitoring_default_timeout_seconds == 7.5
    assert settings.web_monitoring_max_bytes == 1024
    assert settings.web_monitoring_max_redirects == 0
    assert settings.web_monitoring_min_interval_seconds == 120
    assert settings.web_monitoring_user_agent == "JarvisWebMonitor/test"


def test_web_monitoring_validation_rejects_unsafe_values() -> None:
    with pytest.raises(ValueError, match="web_monitoring_min_interval_seconds"):
        load_settings(environ={"JARVIS_WEB_MONITORING_MIN_INTERVAL_SECONDS": "30"})
    with pytest.raises(ValueError, match="web_monitoring_max_redirects"):
        load_settings(environ={"JARVIS_WEB_MONITORING_MAX_REDIRECTS": "11"})
    with pytest.raises(ValueError, match="web_monitoring_default_timeout_seconds must be positive"):
        load_settings(environ={"JARVIS_WEB_MONITORING_DEFAULT_TIMEOUT_SECONDS": "0"})


def test_replace_cannot_bypass_web_monitoring_validation() -> None:
    settings = Settings()
    with pytest.raises(
        ValueError, match="web_monitoring_worker_enabled requires web_monitoring_enabled=True"
    ):
        replace(settings, web_monitoring_worker_enabled=True)
