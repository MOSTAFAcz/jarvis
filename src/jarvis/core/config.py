"""Configuration loading from TOML files with environment variable overrides."""

from __future__ import annotations

import math
import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from jarvis.github.origins import (
    DEFAULT_GITHUB_API_ORIGINS,
    extract_origin,
    normalize_api_base_url,
    normalize_origin,
)

DEFAULT_CONFIG_PATH = Path("config/config.toml")

_VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"})


def normalize_ollama_base_url(value: object) -> str:
    """Normalize an Ollama endpoint and reject every non-loopback destination."""
    text = str(value).strip() if value is not None else ""
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError("ollama_base_url must be a valid loopback HTTP URL") from exc
    if (
        parts.scheme != "http"
        or not hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path.rstrip("/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("ollama_base_url must be a loopback HTTP URL without path or credentials")
    try:
        address = ip_address(hostname)
    except ValueError as exc:
        raise ValueError("ollama_base_url must use an IP loopback address") from exc
    mapped = getattr(address, "ipv4_mapped", None)
    if not address.is_loopback and not (mapped is not None and mapped.is_loopback):
        raise ValueError("ollama_base_url must use an IP loopback address")
    host = f"[{address}]" if ":" in str(address) else str(address)
    suffix = f":{port}" if port is not None else ""
    return f"http://{host}{suffix}"


_TOML_KEYS: dict[tuple[str, str], str] = {
    ("app", "name"): "app_name",
    ("app", "log_level"): "log_level",
    ("server", "host"): "host",
    ("server", "port"): "port",
    ("database", "path"): "db_path",
}

_ENV_KEYS: dict[str, str] = {
    name: f"JARVIS_{name.upper()}"
    for name in (
        "app_name",
        "host",
        "port",
        "log_level",
        "db_path",
        "github_enabled",
        "github_worker_enabled",
        "github_app_id",
        "github_installation_id",
        "github_private_key_path",
        "github_webhook_secret",
        "github_webhook_max_bytes",
        "github_api_base_url",
        "github_api_timeout_seconds",
        "github_allowed_api_origins",
        "github_queue_poll_seconds",
        "github_job_lease_seconds",
        "github_retry_base_seconds",
        "github_retry_max_seconds",
        "github_max_attempts",
        "ai_analysis_enabled",
        "ollama_base_url",
        "ollama_model",
        "ollama_timeout_seconds",
        "ollama_max_response_bytes",
        "web_monitoring_enabled",
        "web_monitoring_worker_enabled",
        "web_monitoring_default_timeout_seconds",
        "web_monitoring_max_bytes",
        "web_monitoring_max_redirects",
        "web_monitoring_min_interval_seconds",
        "web_monitoring_user_agent",
        "web_monitoring_poll_seconds",
        "web_monitoring_lease_seconds",
        "web_monitoring_max_concurrency",
        "web_monitoring_max_attempts",
        "discord_enabled",
        "discord_channel_id",
        "infra_monitoring_enabled",
        "infra_monitoring_worker_enabled",
        "infra_monitoring_interval_seconds",
        "infra_monitoring_timeout_seconds",
        "infra_monitoring_poll_seconds",
        "infra_monitoring_lease_seconds",
        "infra_monitoring_failure_threshold",
        "infra_monitoring_max_concurrency",
        "infra_monitoring_services",
        "infra_monitoring_network_targets",
    )
}


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings for JARVIS."""

    app_name: str = "jarvis"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    db_path: Path = Path("data/jarvis.db")
    github_enabled: bool = False
    github_worker_enabled: bool = False
    github_app_id: str | None = None
    github_installation_id: int | None = None
    github_private_key_path: Path | None = None
    github_webhook_secret: str | None = field(default=None, repr=False)
    github_webhook_max_bytes: int = 1048576
    github_api_base_url: str = "https://api.github.com"
    github_api_timeout_seconds: float = 10.0
    github_allowed_api_origins: tuple[str, ...] = DEFAULT_GITHUB_API_ORIGINS
    github_queue_poll_seconds: float = 5.0
    github_job_lease_seconds: int = 600
    github_retry_base_seconds: float = 5.0
    github_retry_max_seconds: float = 300.0
    github_max_attempts: int = 5
    ai_analysis_enabled: bool = False
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2:3b"
    ollama_timeout_seconds: float = 30.0
    ollama_max_response_bytes: int = 65536
    web_monitoring_enabled: bool = False
    web_monitoring_worker_enabled: bool = False
    web_monitoring_default_timeout_seconds: float = 10.0
    web_monitoring_max_bytes: int = 262144
    web_monitoring_max_redirects: int = 3
    web_monitoring_min_interval_seconds: int = 60
    web_monitoring_user_agent: str = "JarvisWebMonitor/1.0"
    web_monitoring_poll_seconds: float = 15.0
    web_monitoring_lease_seconds: int = 120
    web_monitoring_max_concurrency: int = 2
    web_monitoring_max_attempts: int = 3
    discord_enabled: bool = False
    discord_channel_id: str = ""
    infra_monitoring_enabled: bool = False
    infra_monitoring_worker_enabled: bool = False
    infra_monitoring_interval_seconds: int = 60
    infra_monitoring_timeout_seconds: float = 10.0
    infra_monitoring_poll_seconds: float = 15.0
    infra_monitoring_lease_seconds: int = 120
    infra_monitoring_failure_threshold: int = 2
    infra_monitoring_max_concurrency: int = 1
    infra_monitoring_services: str = ""
    infra_monitoring_network_targets: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "github_allowed_api_origins",
            tuple(normalize_origin(origin) for origin in self.github_allowed_api_origins),
        )
        object.__setattr__(self, "host", self.host.strip())
        object.__setattr__(self, "ollama_base_url", normalize_ollama_base_url(self.ollama_base_url))
        object.__setattr__(self, "ollama_model", self.ollama_model.strip())
        if self.github_app_id is not None:
            object.__setattr__(self, "github_app_id", self.github_app_id.strip())
        object.__setattr__(
            self, "web_monitoring_user_agent", self.web_monitoring_user_agent.strip()
        )
        _validate(self)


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


def _coerce_bool(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    raise ValueError(f"Invalid {name} value: {value!r}")


def _coerce_port(value: object) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"Invalid port value: {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid port value: {value!r}") from exc


def _coerce_optional_int(value: object, name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid {name} value: {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {name} value: {value!r}") from exc


def _coerce_required_int(value: object, name: str) -> int:
    result = _coerce_optional_int(value, name)
    if result is None:
        raise ValueError(f"Invalid {name} value: {value!r}")
    return result


def _coerce_float(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Invalid {name} value: {value!r}")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {name} value: {value!r}") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _coerce_optional_str(value: object, name: str) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _coerce_path(value: object, name: str = "database path") -> Path:
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        return Path(value)
    raise ValueError(f"Invalid {name}: {value!r}")


def _coerce_optional_path(value: object, name: str) -> Path | None:
    if value is None or value == "":
        return None
    return _coerce_path(value, name)


def _coerce_origins(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(f"Invalid github_allowed_api_origins value: {value!r}")
    origins = tuple(normalize_origin(str(item).strip()) for item in items if str(item).strip())
    if not origins:
        raise ValueError("github_allowed_api_origins must not be empty")
    return origins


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


def _require_finite_positive(value: float, name: str) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if value <= 0:
        raise ValueError(f"{name} must be positive")


def _validate_values(settings: Settings) -> None:
    if not settings.app_name.strip():
        raise ValueError("app_name must not be empty")
    host = settings.host.strip()
    if not host:
        raise ValueError("host must not be empty")
    try:
        bind_address = ip_address(host)
    except ValueError as exc:
        raise ValueError("host must be a loopback IP address") from exc
    mapped = getattr(bind_address, "ipv4_mapped", None)
    if not bind_address.is_loopback and not (mapped is not None and mapped.is_loopback):
        raise ValueError("host must be a loopback IP address")
    if not 1 <= settings.port <= 65535:
        raise ValueError(f"port must be between 1 and 65535, got {settings.port}")
    if settings.log_level not in _VALID_LOG_LEVELS:
        raise ValueError(f"invalid log level: {settings.log_level}")
    if settings.github_worker_enabled and not settings.github_enabled:
        raise ValueError("github_worker_enabled requires github_enabled=True")
    if settings.github_webhook_max_bytes < 1:
        raise ValueError("github_webhook_max_bytes must be positive")
    if settings.github_job_lease_seconds <= 0:
        raise ValueError("github_job_lease_seconds must be positive")
    if settings.github_enabled and settings.github_worker_enabled:
        minimum_lease = math.ceil(settings.github_api_timeout_seconds * 4 + 5)
        if settings.github_job_lease_seconds < minimum_lease:
            raise ValueError(
                "github_job_lease_seconds must be at least "
                f"{minimum_lease} for the configured API timeout"
            )
    if settings.github_max_attempts < 1:
        raise ValueError("github_max_attempts must be at least 1")
    _require_finite_positive(settings.github_queue_poll_seconds, "github_queue_poll_seconds")
    _require_finite_positive(settings.github_retry_base_seconds, "github_retry_base_seconds")
    _require_finite_positive(settings.github_retry_max_seconds, "github_retry_max_seconds")
    _require_finite_positive(settings.github_api_timeout_seconds, "github_api_timeout_seconds")
    if settings.github_retry_max_seconds < settings.github_retry_base_seconds:
        raise ValueError("github_retry_max_seconds must be >= github_retry_base_seconds")
    if settings.ai_analysis_enabled and not settings.ollama_model:
        raise ValueError("ollama_model is required when ai_analysis_enabled=True")
    _require_finite_positive(settings.ollama_timeout_seconds, "ollama_timeout_seconds")
    if settings.ollama_max_response_bytes < 1:
        raise ValueError("ollama_max_response_bytes must be positive")
    if settings.ai_analysis_enabled and settings.github_worker_enabled:
        minimum_lease = math.ceil(
            settings.github_api_timeout_seconds * 4 + settings.ollama_timeout_seconds * 4 + 5
        )
        if settings.github_job_lease_seconds < minimum_lease:
            raise ValueError(
                "github_job_lease_seconds must be at least "
                f"{minimum_lease} for the configured API and Ollama timeouts"
            )
    if settings.web_monitoring_worker_enabled and not settings.web_monitoring_enabled:
        raise ValueError("web_monitoring_worker_enabled requires web_monitoring_enabled=True")
    _require_finite_positive(
        settings.web_monitoring_default_timeout_seconds,
        "web_monitoring_default_timeout_seconds",
    )
    if settings.web_monitoring_max_bytes < 1:
        raise ValueError("web_monitoring_max_bytes must be positive")
    if not 0 <= settings.web_monitoring_max_redirects <= 10:
        raise ValueError("web_monitoring_max_redirects must be between 0 and 10")
    if settings.web_monitoring_min_interval_seconds < 60:
        raise ValueError("web_monitoring_min_interval_seconds must be at least 60")
    if not settings.web_monitoring_user_agent:
        raise ValueError("web_monitoring_user_agent must not be empty")
    if len(settings.web_monitoring_user_agent) > 200:
        raise ValueError("web_monitoring_user_agent must be at most 200 characters")
    _require_finite_positive(settings.web_monitoring_poll_seconds, "web_monitoring_poll_seconds")
    if settings.web_monitoring_lease_seconds < 30:
        raise ValueError("web_monitoring_lease_seconds must be at least 30")
    if not 1 <= settings.web_monitoring_max_concurrency <= 8:
        raise ValueError("web_monitoring_max_concurrency must be between 1 and 8")
    if not 1 <= settings.web_monitoring_max_attempts <= 10:
        raise ValueError("web_monitoring_max_attempts must be between 1 and 10")
    discord_channel = str(settings.discord_channel_id).strip()
    if discord_channel and not discord_channel.isdigit():
        raise ValueError("discord_channel_id must be a numeric Discord channel ID")
    if settings.discord_enabled and not discord_channel:
        raise ValueError("discord_channel_id is required when discord_enabled=True")
    if settings.infra_monitoring_worker_enabled and not settings.infra_monitoring_enabled:
        raise ValueError("infra_monitoring_worker_enabled requires infra_monitoring_enabled=True")
    if not 30 <= settings.infra_monitoring_interval_seconds <= 86400:
        raise ValueError("infra_monitoring_interval_seconds must be between 30 and 86400")
    if not 0 < settings.infra_monitoring_timeout_seconds <= 300:
        raise ValueError("infra_monitoring_timeout_seconds must be between 0 and 300")
    _require_finite_positive(
        settings.infra_monitoring_poll_seconds, "infra_monitoring_poll_seconds"
    )
    if settings.infra_monitoring_lease_seconds < 30:
        raise ValueError("infra_monitoring_lease_seconds must be at least 30")
    if not 1 <= settings.infra_monitoring_failure_threshold <= 10:
        raise ValueError("infra_monitoring_failure_threshold must be between 1 and 10")
    if not 1 <= settings.infra_monitoring_max_concurrency <= 4:
        raise ValueError("infra_monitoring_max_concurrency must be between 1 and 4")


def _validate(settings: Settings) -> None:
    _validate_values(settings)
    _validate_github(settings)


def _validate_github(settings: Settings) -> None:
    allowed = tuple(normalize_origin(origin) for origin in settings.github_allowed_api_origins)
    if not allowed:
        raise ValueError("github_allowed_api_origins must not be empty")
    base_url = normalize_api_base_url(settings.github_api_base_url)
    if extract_origin(base_url) not in allowed:
        raise ValueError("github_api_base_url origin is not explicitly trusted")

    if not settings.github_enabled:
        return
    app_id = str(settings.github_app_id or "").strip()
    if not app_id:
        raise ValueError("github_app_id is required when github_enabled=True")
    if not app_id.isascii() or not app_id.isdigit():
        raise ValueError("github_app_id must contain only digits")
    if settings.github_installation_id is None or settings.github_installation_id <= 0:
        raise ValueError("github_installation_id is required when github_enabled=True")
    if settings.github_private_key_path is None or not settings.github_private_key_path.is_file():
        raise ValueError("github_private_key_path must point to a readable private key file")
    try:
        mode = stat.S_IMODE(settings.github_private_key_path.stat().st_mode)
    except OSError as exc:
        raise ValueError(f"cannot stat github_private_key_path: {exc}") from exc
    if mode & 0o077:
        raise ValueError("github_private_key_path must not be group/world accessible")
    if not settings.github_webhook_secret:
        raise ValueError("github_webhook_secret is required when github_enabled=True")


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
        "github_enabled": False,
        "github_worker_enabled": False,
        "github_app_id": None,
        "github_installation_id": None,
        "github_private_key_path": None,
        "github_webhook_secret": None,
        "github_webhook_max_bytes": 1048576,
        "github_api_base_url": "https://api.github.com",
        "github_api_timeout_seconds": 10.0,
        "github_allowed_api_origins": DEFAULT_GITHUB_API_ORIGINS,
        "github_queue_poll_seconds": 5.0,
        "github_job_lease_seconds": 600,
        "github_retry_base_seconds": 5.0,
        "github_retry_max_seconds": 300.0,
        "github_max_attempts": 5,
        "ai_analysis_enabled": False,
        "ollama_base_url": "http://127.0.0.1:11434",
        "ollama_model": "llama3.2:3b",
        "ollama_timeout_seconds": 30.0,
        "ollama_max_response_bytes": 65536,
        "web_monitoring_enabled": False,
        "web_monitoring_worker_enabled": False,
        "web_monitoring_default_timeout_seconds": 10.0,
        "web_monitoring_max_bytes": 262144,
        "web_monitoring_max_redirects": 3,
        "web_monitoring_min_interval_seconds": 60,
        "web_monitoring_user_agent": "JarvisWebMonitor/1.0",
        "web_monitoring_poll_seconds": 15.0,
        "web_monitoring_lease_seconds": 120,
        "web_monitoring_max_concurrency": 2,
        "web_monitoring_max_attempts": 3,
        "discord_enabled": False,
        "discord_channel_id": "",
        "infra_monitoring_enabled": False,
        "infra_monitoring_worker_enabled": False,
        "infra_monitoring_interval_seconds": 60,
        "infra_monitoring_timeout_seconds": 10.0,
        "infra_monitoring_poll_seconds": 15.0,
        "infra_monitoring_lease_seconds": 120,
        "infra_monitoring_failure_threshold": 2,
        "infra_monitoring_max_concurrency": 1,
        "infra_monitoring_services": "",
        "infra_monitoring_network_targets": "",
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
        github_enabled=_coerce_bool(values["github_enabled"], "github_enabled"),
        github_worker_enabled=_coerce_bool(
            values["github_worker_enabled"], "github_worker_enabled"
        ),
        github_app_id=_coerce_optional_str(values["github_app_id"], "github_app_id"),
        github_installation_id=_coerce_optional_int(
            values["github_installation_id"], "github_installation_id"
        ),
        github_private_key_path=_coerce_optional_path(
            values["github_private_key_path"], "github_private_key_path"
        ),
        github_webhook_secret=_coerce_optional_str(
            values["github_webhook_secret"], "github_webhook_secret"
        ),
        github_webhook_max_bytes=_coerce_required_int(
            values["github_webhook_max_bytes"], "github_webhook_max_bytes"
        ),
        github_api_base_url=str(values["github_api_base_url"]),
        github_api_timeout_seconds=_coerce_float(
            values["github_api_timeout_seconds"], "github_api_timeout_seconds"
        ),
        github_allowed_api_origins=_coerce_origins(values["github_allowed_api_origins"]),
        github_queue_poll_seconds=_coerce_float(
            values["github_queue_poll_seconds"], "github_queue_poll_seconds"
        ),
        github_job_lease_seconds=_coerce_required_int(
            values["github_job_lease_seconds"], "github_job_lease_seconds"
        ),
        github_retry_base_seconds=_coerce_float(
            values["github_retry_base_seconds"], "github_retry_base_seconds"
        ),
        github_retry_max_seconds=_coerce_float(
            values["github_retry_max_seconds"], "github_retry_max_seconds"
        ),
        github_max_attempts=_coerce_required_int(
            values["github_max_attempts"], "github_max_attempts"
        ),
        ai_analysis_enabled=_coerce_bool(values["ai_analysis_enabled"], "ai_analysis_enabled"),
        ollama_base_url=str(values["ollama_base_url"]),
        ollama_model=str(values["ollama_model"]),
        ollama_timeout_seconds=_coerce_float(
            values["ollama_timeout_seconds"], "ollama_timeout_seconds"
        ),
        ollama_max_response_bytes=_coerce_required_int(
            values["ollama_max_response_bytes"], "ollama_max_response_bytes"
        ),
        web_monitoring_enabled=_coerce_bool(
            values["web_monitoring_enabled"], "web_monitoring_enabled"
        ),
        web_monitoring_worker_enabled=_coerce_bool(
            values["web_monitoring_worker_enabled"], "web_monitoring_worker_enabled"
        ),
        web_monitoring_default_timeout_seconds=_coerce_float(
            values["web_monitoring_default_timeout_seconds"],
            "web_monitoring_default_timeout_seconds",
        ),
        web_monitoring_max_bytes=_coerce_required_int(
            values["web_monitoring_max_bytes"], "web_monitoring_max_bytes"
        ),
        web_monitoring_max_redirects=_coerce_required_int(
            values["web_monitoring_max_redirects"], "web_monitoring_max_redirects"
        ),
        web_monitoring_min_interval_seconds=_coerce_required_int(
            values["web_monitoring_min_interval_seconds"],
            "web_monitoring_min_interval_seconds",
        ),
        web_monitoring_user_agent=str(values["web_monitoring_user_agent"]),
        web_monitoring_poll_seconds=_coerce_float(
            values["web_monitoring_poll_seconds"], "web_monitoring_poll_seconds"
        ),
        web_monitoring_lease_seconds=_coerce_required_int(
            values["web_monitoring_lease_seconds"], "web_monitoring_lease_seconds"
        ),
        web_monitoring_max_concurrency=_coerce_required_int(
            values["web_monitoring_max_concurrency"], "web_monitoring_max_concurrency"
        ),
        web_monitoring_max_attempts=_coerce_required_int(
            values["web_monitoring_max_attempts"], "web_monitoring_max_attempts"
        ),
        discord_enabled=_coerce_bool(values["discord_enabled"], "discord_enabled"),
        discord_channel_id=str(values["discord_channel_id"]).strip(),
        infra_monitoring_enabled=_coerce_bool(
            values["infra_monitoring_enabled"], "infra_monitoring_enabled"
        ),
        infra_monitoring_worker_enabled=_coerce_bool(
            values["infra_monitoring_worker_enabled"], "infra_monitoring_worker_enabled"
        ),
        infra_monitoring_interval_seconds=_coerce_required_int(
            values["infra_monitoring_interval_seconds"],
            "infra_monitoring_interval_seconds",
        ),
        infra_monitoring_timeout_seconds=_coerce_float(
            values["infra_monitoring_timeout_seconds"], "infra_monitoring_timeout_seconds"
        ),
        infra_monitoring_poll_seconds=_coerce_float(
            values["infra_monitoring_poll_seconds"], "infra_monitoring_poll_seconds"
        ),
        infra_monitoring_lease_seconds=_coerce_required_int(
            values["infra_monitoring_lease_seconds"],
            "infra_monitoring_lease_seconds",
        ),
        infra_monitoring_failure_threshold=_coerce_required_int(
            values["infra_monitoring_failure_threshold"],
            "infra_monitoring_failure_threshold",
        ),
        infra_monitoring_max_concurrency=_coerce_required_int(
            values["infra_monitoring_max_concurrency"],
            "infra_monitoring_max_concurrency",
        ),
        infra_monitoring_services=str(values["infra_monitoring_services"]),
        infra_monitoring_network_targets=str(values["infra_monitoring_network_targets"]),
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
