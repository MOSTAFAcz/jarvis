"""Environment configuration for the standalone Discord text bot."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DISCORD_API_BASE_URL = "https://discord.com/api/v10"
TOKEN_ENV = "JARVIS_DISCORD_BOT_TOKEN"


def _coerce_positive_float(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite positive number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return result


def _coerce_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if result < 1:
        raise ValueError(f"{name} must be a positive integer")
    return result


def _parse_user_ids(value: object) -> frozenset[str]:
    if not isinstance(value, str):
        raise ValueError("JARVIS_DISCORD_ALLOWED_USER_IDS must be a comma-separated list")
    ids = frozenset(item.strip() for item in value.split(",") if item.strip())
    if not ids or any(not item.isdigit() for item in ids):
        raise ValueError("JARVIS_DISCORD_ALLOWED_USER_IDS must contain numeric user IDs")
    return ids


def validate_api_base_url(value: object) -> str:
    text = str(value).strip().rstrip("/")
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValueError("JARVIS_DISCORD_API_BASE_URL is invalid") from exc
    if (
        parts.scheme != "https"
        or parts.hostname != "discord.com"
        or parts.port is not None
        or parts.username is not None
        or parts.password is not None
        or parts.path != "/api/v10"
        or parts.query
        or parts.fragment
    ):
        raise ValueError("JARVIS_DISCORD_API_BASE_URL is not the trusted Discord API")
    return text


@dataclass(frozen=True)
class DiscordBotSettings:
    """Settings loaded only from Discord-specific environment variables."""

    token: str = field(default="", repr=False, compare=False)
    channel_id: str = ""
    allowed_user_ids: frozenset[str] = field(default_factory=frozenset)
    bot_user_id: str = ""
    db_path: Path = Path("data/jarvis.db")
    poll_seconds: float = 5.0
    command_poll_seconds: float = 10.0
    request_timeout_seconds: float = 10.0
    api_base_url: str = DISCORD_API_BASE_URL
    max_attempts: int = 3
    retry_base_seconds: float = 5.0
    retry_max_seconds: float = 300.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        channel = str(self.channel_id).strip()
        if not channel.isdigit():
            raise ValueError("channel_id must be a numeric Discord channel ID")
        object.__setattr__(self, "channel_id", channel)
        user_ids = frozenset(str(item).strip() for item in self.allowed_user_ids)
        if not user_ids or any(not item.isdigit() for item in user_ids):
            raise ValueError("allowed_user_ids must contain numeric Discord user IDs")
        object.__setattr__(self, "allowed_user_ids", user_ids)
        bot_user = str(self.bot_user_id).strip()
        if bot_user and not bot_user.isdigit():
            raise ValueError("bot_user_id must be a numeric Discord user ID")
        object.__setattr__(self, "bot_user_id", bot_user)
        object.__setattr__(self, "db_path", Path(self.db_path))
        object.__setattr__(self, "api_base_url", validate_api_base_url(self.api_base_url))
        object.__setattr__(
            self, "poll_seconds", _coerce_positive_float(self.poll_seconds, "poll_seconds")
        )
        object.__setattr__(
            self,
            "command_poll_seconds",
            _coerce_positive_float(self.command_poll_seconds, "command_poll_seconds"),
        )
        object.__setattr__(
            self,
            "request_timeout_seconds",
            _coerce_positive_float(self.request_timeout_seconds, "request_timeout_seconds"),
        )
        object.__setattr__(
            self, "max_attempts", _coerce_positive_int(self.max_attempts, "max_attempts")
        )
        object.__setattr__(
            self,
            "retry_base_seconds",
            _coerce_positive_float(self.retry_base_seconds, "retry_base_seconds"),
        )
        object.__setattr__(
            self,
            "retry_max_seconds",
            _coerce_positive_float(self.retry_max_seconds, "retry_max_seconds"),
        )
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry_max_seconds must be >= retry_base_seconds")
        level = str(self.log_level).strip().upper()
        if level not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}:
            raise ValueError("log_level is invalid")
        object.__setattr__(self, "log_level", level)

    def require_token(self) -> str:
        token = str(self.token).strip()
        if len(token) < 20 or any(character.isspace() for character in token):
            raise ValueError(f"{TOKEN_ENV} is invalid")
        return token


def load_discord_bot_settings(
    environ: Mapping[str, str] | None = None,
) -> DiscordBotSettings:
    env = os.environ if environ is None else environ
    settings = DiscordBotSettings(
        token=str(env.get(TOKEN_ENV, "")),
        channel_id=str(env.get("JARVIS_DISCORD_CHANNEL_ID", "")),
        allowed_user_ids=_parse_user_ids(env.get("JARVIS_DISCORD_ALLOWED_USER_IDS", "")),
        bot_user_id=str(env.get("JARVIS_DISCORD_BOT_USER_ID", "")),
        db_path=Path(env.get("JARVIS_DB_PATH", "data/jarvis.db")),
        poll_seconds=_coerce_positive_float(
            env.get("JARVIS_DISCORD_POLL_SECONDS", "5.0"), "JARVIS_DISCORD_POLL_SECONDS"
        ),
        command_poll_seconds=_coerce_positive_float(
            env.get("JARVIS_DISCORD_COMMAND_POLL_SECONDS", "10.0"),
            "JARVIS_DISCORD_COMMAND_POLL_SECONDS",
        ),
        request_timeout_seconds=_coerce_positive_float(
            env.get("JARVIS_DISCORD_REQUEST_TIMEOUT_SECONDS", "10.0"),
            "JARVIS_DISCORD_REQUEST_TIMEOUT_SECONDS",
        ),
        api_base_url=str(env.get("JARVIS_DISCORD_API_BASE_URL", DISCORD_API_BASE_URL)),
        max_attempts=_coerce_positive_int(
            env.get("JARVIS_DISCORD_MAX_ATTEMPTS", "3"), "JARVIS_DISCORD_MAX_ATTEMPTS"
        ),
        retry_base_seconds=_coerce_positive_float(
            env.get("JARVIS_DISCORD_RETRY_BASE_SECONDS", "5.0"),
            "JARVIS_DISCORD_RETRY_BASE_SECONDS",
        ),
        retry_max_seconds=_coerce_positive_float(
            env.get("JARVIS_DISCORD_RETRY_MAX_SECONDS", "300.0"),
            "JARVIS_DISCORD_RETRY_MAX_SECONDS",
        ),
        log_level=str(env.get("JARVIS_DISCORD_LOG_LEVEL", "INFO")),
    )
    settings.require_token()
    return settings


__all__ = [
    "DISCORD_API_BASE_URL",
    "TOKEN_ENV",
    "DiscordBotSettings",
    "load_discord_bot_settings",
    "validate_api_base_url",
]
