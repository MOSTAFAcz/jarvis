"""Tests for configuration loading and validation."""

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
        '[server]\nhost = "0.0.0.0"\nport = 9000\n'
        '[database]\npath = "custom.db"\n',
        encoding="utf-8",
    )
    settings = load_settings(config_path=path, environ={})
    assert settings.app_name == "toml-app"
    assert settings.log_level == "DEBUG"
    assert settings.host == "0.0.0.0"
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
    ],
)
def test_invalid_settings_rejected(environ: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_settings(environ=environ)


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
