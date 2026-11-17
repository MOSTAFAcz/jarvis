"""Configuration loading from TOML files with environment variable overrides."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config/config.toml")

_VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"})

_TOML_KEYS: dict[tuple[str, str], str] = {
    ("app", "name"): "app_name",
    ("app", "log_level"): "log_level",
    ("server", "host"): "host",
    ("server", "port"): "port",
    ("database", "path"): "db_path",
}

_ENV_KEYS: dict[str, str] = {
    name: f"JARVIS_{name.upper()}"
    for name in ("app_name", "host", "port", "log_level", "db_path")
}


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings for JARVIS."""

    app_name: str = "jarvis"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    db_path: Path = Path("data/jarvis.db")


def _read_toml(path: Path) -> dict[str, object]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Cannot read config file {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML in {path}: {exc}") from exc

    values: dict[str, object] = {}
    for (section, key), field_name in _TOML_KEYS.items():
        section_values = document.get(section)
        if isinstance(section_values, dict) and key in section_values:
            values[field_name] = section_values[key]
    return values


def _coerce_port(value: object) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"Invalid port value: {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid port value: {value!r}") from exc


def _coerce_path(value: object) -> Path:
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        return Path(value)
    raise ValueError(f"Invalid database path: {value!r}")


def _resolve_path(
    config_path: Path | str | None,
    environ: Mapping[str, str],
) -> Path | None:
    if config_path is not None:
        path = Path(config_path)
    elif environ.get("JARVIS_CONFIG"):
        path = Path(environ["JARVIS_CONFIG"])
    elif DEFAULT_CONFIG_PATH.is_file():
        path = DEFAULT_CONFIG_PATH
    else:
        return None

    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    return path


def _validate(settings: Settings) -> None:
    if not settings.app_name.strip():
        raise ValueError("app_name must not be empty")
    if not settings.host.strip():
        raise ValueError("host must not be empty")
    if not 1 <= settings.port <= 65535:
        raise ValueError(f"port must be between 1 and 65535, got {settings.port}")
    if settings.log_level not in _VALID_LOG_LEVELS:
        raise ValueError(f"invalid log level: {settings.log_level}")


def load_settings(
    config_path: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Load defaults, then TOML values, then environment overrides."""
    env = os.environ if environ is None else environ
    path = _resolve_path(config_path, env)

    values: dict[str, object] = {
        "app_name": "jarvis",
        "host": "127.0.0.1",
        "port": 8000,
        "log_level": "INFO",
        "db_path": Path("data/jarvis.db"),
    }
    if path is not None:
        values.update(_read_toml(path))
    for field_name, env_name in _ENV_KEYS.items():
        if env_name in env:
            values[field_name] = env[env_name]

    settings = Settings(
        app_name=str(values["app_name"]),
        host=str(values["host"]),
        port=_coerce_port(values["port"]),
        log_level=str(values["log_level"]).upper(),
        db_path=_coerce_path(values["db_path"]),
    )
    _validate(settings)
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide cached settings."""
    return load_settings()


def clear_settings_cache() -> None:
    """Discard cached settings so the next call reloads them."""
    get_settings.cache_clear()
