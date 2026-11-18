"""GitHub App JWT and installation token handling."""

from __future__ import annotations

import base64
import json
import re
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

if TYPE_CHECKING:
    from jarvis.core.config import Settings

MAX_PRIVATE_KEY_BYTES = 64 * 1024
MAX_TOKEN_BYTES = 4096
_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9._~+/-]+$")
JWT_IAT_SKEW_SECONDS = 60
JWT_TOTAL_LIFETIME_SECONDS = 600
TOKEN_REFRESH_SKEW_SECONDS = 60


class GitHubAuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class AppCredentials:
    app_id: str
    installation_id: int
    private_key_path: Path

    @classmethod
    def from_settings(cls, settings: Settings) -> AppCredentials:
        if not settings.github_enabled:
            raise GitHubAuthError("GitHub integration is disabled")
        app_id = str(settings.github_app_id or "").strip()
        if not app_id.isascii() or not app_id.isdigit():
            raise GitHubAuthError("invalid GitHub App ID")
        if settings.github_installation_id is None or settings.github_installation_id <= 0:
            raise GitHubAuthError("invalid GitHub installation ID")
        if settings.github_private_key_path is None:
            raise GitHubAuthError("missing GitHub private key path")
        return cls(
            app_id=app_id,
            installation_id=int(settings.github_installation_id),
            private_key_path=Path(settings.github_private_key_path),
        )


@dataclass(frozen=True)
class InstallationToken:
    value: str
    expires_at: datetime


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _validate_token_value(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > MAX_TOKEN_BYTES
        or not _TOKEN_PATTERN.fullmatch(value)
    ):
        raise GitHubAuthError("invalid installation token response")
    return value


def parse_expires_at(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise GitHubAuthError("invalid installation token expiry")
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise GitHubAuthError("invalid installation token expiry") from exc
    if moment.tzinfo is None:
        raise GitHubAuthError("installation token expiry must include a timezone")
    return _as_utc(moment)


class GitHubAppJWT:
    def __init__(
        self,
        credentials: AppCredentials,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.credentials = credentials
        self.clock = clock or (lambda: datetime.now(UTC))
        self._private_key = self._load_private_key(credentials.private_key_path)

    @staticmethod
    def _load_private_key(path: Path) -> rsa.RSAPrivateKey:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError as exc:
            raise GitHubAuthError("cannot access GitHub private key") from exc
        if mode & 0o077:
            raise GitHubAuthError("GitHub private key permissions are too open")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise GitHubAuthError("cannot read GitHub private key") from exc
        if not data or len(data) > MAX_PRIVATE_KEY_BYTES:
            raise GitHubAuthError("invalid GitHub private key size")
        try:
            key = serialization.load_pem_private_key(data, password=None)
        except (TypeError, ValueError, UnsupportedAlgorithm) as exc:
            raise GitHubAuthError("invalid GitHub private key") from exc
        if not isinstance(key, rsa.RSAPrivateKey):
            raise GitHubAuthError("GitHub private key must be RSA")
        return key

    def claims(self, now: datetime | None = None) -> dict[str, object]:
        moment = _as_utc(now if now is not None else self.clock())
        issued_at = int(moment.timestamp()) - JWT_IAT_SKEW_SECONDS
        return {
            "iat": issued_at,
            "exp": issued_at + JWT_TOTAL_LIFETIME_SECONDS,
            "iss": self.credentials.app_id,
        }

    def create(self, now: datetime | None = None) -> str:
        header = {"alg": "RS256", "typ": "JWT"}
        payload = self.claims(now)
        encoded_header = _b64encode(
            json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        encoded_payload = _b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
        signature = self._private_key.sign(
            signing_input,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return f"{encoded_header}.{encoded_payload}.{_b64encode(signature)}"


TokenRequester = Callable[[str], dict[str, Any]]


class InstallationTokenProvider:
    def __init__(
        self,
        signer: GitHubAppJWT,
        request_token: TokenRequester,
        *,
        clock: Callable[[], datetime] | None = None,
        refresh_skew_seconds: int = TOKEN_REFRESH_SKEW_SECONDS,
    ) -> None:
        if refresh_skew_seconds < 0:
            raise GitHubAuthError("refresh_skew_seconds must not be negative")
        self.signer = signer
        self.request_token = request_token
        self.clock = clock or (lambda: datetime.now(UTC))
        self.refresh_skew_seconds = refresh_skew_seconds
        self._cached: InstallationToken | None = None
        self._lock = threading.Lock()

    def get_token(self, *, force: bool = False) -> str:
        with self._lock:
            now = _as_utc(self.clock())
            cached = self._cached
            if (
                not force
                and cached is not None
                and cached.expires_at - timedelta(seconds=self.refresh_skew_seconds) > now
            ):
                return cached.value
            return self._refresh_locked(now)

    def refresh(self) -> str:
        with self._lock:
            return self._refresh_locked(_as_utc(self.clock()))

    def clear(self) -> None:
        with self._lock:
            self._cached = None

    def _refresh_locked(self, now: datetime) -> str:
        jwt = self.signer.create(now)
        response = self.request_token(jwt)
        if not isinstance(response, dict):
            raise GitHubAuthError("invalid installation token response")
        token = _validate_token_value(response.get("token"))
        expires_at = parse_expires_at(response.get("expires_at"))
        if expires_at <= now:
            raise GitHubAuthError("installation token already expired")
        self._cached = InstallationToken(value=token, expires_at=expires_at)
        return token
