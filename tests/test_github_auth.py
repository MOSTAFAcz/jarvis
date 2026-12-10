"""Tests for GitHub App authentication."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding

from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.auth import (
    AppCredentials,
    GitHubAppJWT,
    GitHubAuthError,
    InstallationTokenProvider,
    parse_expires_at,
)


def decode_jwt(token: str, public_key) -> tuple[dict, dict]:
    encoded_header, encoded_payload, encoded_signature = token.split(".")
    signature = base64.urlsafe_b64decode(
        f"{encoded_signature}{'=' * (-len(encoded_signature) % 4)}"
    )
    public_key.verify(
        signature,
        f"{encoded_header}.{encoded_payload}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    def decode(segment: str) -> dict:
        padded = f"{segment}{'=' * (-len(segment) % 4)}"
        return json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))

    return decode(encoded_header), decode(encoded_payload)


def test_jwt_claims_and_signature(github_auth_settings: Settings, generated_rsa_key) -> None:
    key, _ = generated_rsa_key
    credentials = AppCredentials.from_settings(github_auth_settings)
    signer = GitHubAppJWT(credentials)
    moment = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)

    token = signer.create(moment)
    header, payload = decode_jwt(token, key.public_key())

    assert header == {"alg": "RS256", "typ": "JWT"}
    assert payload["iss"] == "12345"
    assert payload["iat"] == int(moment.timestamp()) - 60
    assert payload["exp"] == payload["iat"] + 600


def test_credentials_require_enabled_integration(settings: Settings) -> None:
    with pytest.raises(GitHubAuthError, match="disabled"):
        AppCredentials.from_settings(settings)


def test_credentials_reject_invalid_app_id(github_auth_settings: Settings) -> None:
    import dataclasses

    settings = dataclasses.replace(github_auth_settings, github_app_id="12345")
    object.__setattr__(settings, "github_app_id", "abc")
    with pytest.raises(GitHubAuthError, match="App ID"):
        AppCredentials.from_settings(settings)


def test_credentials_reject_non_ascii_app_id(github_auth_settings: Settings) -> None:
    import dataclasses

    settings = dataclasses.replace(github_auth_settings, github_app_id="12345")
    object.__setattr__(settings, "github_app_id", "١٢٣")
    with pytest.raises(GitHubAuthError, match="App ID"):
        AppCredentials.from_settings(settings)


def test_private_key_permissions_enforced(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    _, path = generated_rsa_key
    path.chmod(0o644)
    credentials = AppCredentials.from_settings(github_auth_settings)
    with pytest.raises(GitHubAuthError, match="permissions"):
        GitHubAppJWT(credentials)


def test_non_rsa_key_is_rejected(settings: Settings, tmp_path: Path) -> None:
    import dataclasses

    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "ec.pem"
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    auth_settings = dataclasses.replace(
        settings,
        github_enabled=True,
        github_app_id="12345",
        github_installation_id=1,
        github_webhook_secret="test-webhook-secret",
        github_private_key_path=path,
    )
    credentials = AppCredentials.from_settings(auth_settings)
    with pytest.raises(GitHubAuthError, match="must be RSA"):
        GitHubAppJWT(credentials)


def test_parse_expires_at_accepts_zulu() -> None:
    assert parse_expires_at("2026-11-18T12:00:00Z") == datetime(
        2026, 11, 18, 12, 0, tzinfo=UTC
    )


def test_parse_expires_at_rejects_naive() -> None:
    with pytest.raises(GitHubAuthError, match="timezone"):
        parse_expires_at("2026-11-18T12:00:00")


def test_token_provider_caches_and_refreshes_near_expiry(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    signer = GitHubAppJWT(AppCredentials.from_settings(github_auth_settings))
    now = [datetime(2026, 11, 18, 12, 0, tzinfo=UTC)]
    jwt_values: list[str] = []

    def request_token(jwt: str) -> dict:
        jwt_values.append(jwt)
        return {
            "token": f"ghs-test-token-{len(jwt_values)}",
            "expires_at": (now[0] + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        }

    provider = InstallationTokenProvider(signer, request_token, clock=lambda: now[0])

    assert provider.get_token() == "ghs-test-token-1"
    now[0] += timedelta(minutes=30)
    assert provider.get_token() == "ghs-test-token-1"
    now[0] += timedelta(minutes=29, seconds=5)
    assert provider.get_token() == "ghs-test-token-2"
    assert len(jwt_values) == 2


def test_token_provider_force_refresh(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    signer = GitHubAppJWT(AppCredentials.from_settings(github_auth_settings))
    calls = 0

    def request_token(jwt: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "token": f"ghs-token-{calls}",
            "expires_at": "2026-11-18T13:00:00Z",
        }

    provider = InstallationTokenProvider(
        signer,
        request_token,
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )

    assert provider.get_token() == "ghs-token-1"
    assert provider.get_token(force=True) == "ghs-token-2"
    assert calls == 2


def test_malformed_token_response_is_rejected(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    signer = GitHubAppJWT(AppCredentials.from_settings(github_auth_settings))
    provider = InstallationTokenProvider(
        signer,
        lambda jwt: {"token": "ghs-test"},
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )
    with pytest.raises(GitHubAuthError, match="invalid installation token response|expiry"):
        provider.get_token()


def test_expired_token_response_is_rejected(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    signer = GitHubAppJWT(AppCredentials.from_settings(github_auth_settings))
    provider = InstallationTokenProvider(
        signer,
        lambda jwt: {"token": "ghs-test", "expires_at": "2026-11-18T11:00:00Z"},
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )
    with pytest.raises(GitHubAuthError, match="already expired"):
        provider.get_token()


def test_access_tokens_are_not_persisted(
    github_auth_settings: Settings, generated_rsa_key
) -> None:
    database = Database(github_auth_settings.db_path)
    database.initialize()
    signer = GitHubAppJWT(AppCredentials.from_settings(github_auth_settings))
    provider = InstallationTokenProvider(
        signer,
        lambda jwt: {
            "token": "ghs-should-not-be-in-sqlite",
            "expires_at": "2026-11-18T13:00:00Z",
        },
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )

    assert provider.get_token() == "ghs-should-not-be-in-sqlite"
    assert b"ghs-should-not-be-in-sqlite" not in github_auth_settings.db_path.read_bytes()


def test_injected_signer_clock_returns_datetime(github_auth_settings: Settings) -> None:
    signer = GitHubAppJWT(
        AppCredentials.from_settings(github_auth_settings),
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )
    assert signer.claims()["iat"] == int(
        datetime(2026, 11, 18, 12, 0, tzinfo=UTC).timestamp()
    ) - 60


@pytest.mark.parametrize(
    "token",
    [
        "ghs-token\r\n X-Evil: 1",
        "ghs token",
        "ghs\ttoken",
    ],
)
def test_unsafe_token_values_are_rejected(
    github_auth_settings: Settings, token: str
) -> None:
    provider = InstallationTokenProvider(
        GitHubAppJWT(AppCredentials.from_settings(github_auth_settings)),
        lambda jwt: {"token": token, "expires_at": "2099-01-01T00:00:00Z"},
        clock=lambda: datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )
    with pytest.raises(GitHubAuthError, match="invalid installation token response"):
        provider.get_token()
