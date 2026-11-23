"""Tests for safe GitHub webhook ingestion."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sqlite3
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app

SECRET = "test-webhook-secret"
TABLES = ("github_events", "github_jobs", "github_audit")


def sign(body: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def make_body() -> bytes:
    return json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": "owner/repo"},
            "installation": {"id": 99},
            "note": "sensitive-marker",
        },
        separators=(",", ":"),
    ).encode()


def headers(
    body: bytes,
    delivery: str,
    event: str = "push",
    signature: str | None = None,
) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-github-delivery": delivery,
        "x-github-event": event,
        "x-hub-signature-256": signature if signature is not None else sign(body),
    }


def count_table(path: Path, table: str) -> int:
    connection = sqlite3.connect(path)
    try:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        connection.close()


def counts(path: Path) -> tuple[int, int, int]:
    return tuple(count_table(path, table) for table in TABLES)


def test_accepted_delivery_persists_event_job_and_audit_atomically(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    body = make_body()
    delivery = str(uuid4())
    response = github_client.post(
        "/webhooks/github",
        content=body,
        headers=headers(body, delivery),
    )
    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}
    assert counts(github_settings.db_path) == (1, 1, 1)

    connection = sqlite3.connect(github_settings.db_path)
    try:
        row = connection.execute(
            "SELECT delivery_id, event, action, repository, installation_id, payload "
            "FROM github_events"
        ).fetchone()
    finally:
        connection.close()
    assert row == (delivery, "push", "opened", "owner/repo", "99", body.decode())


def test_duplicate_delivery_does_not_create_duplicate_records(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    body = make_body()
    delivery = str(uuid4())
    request_headers = headers(body, delivery)

    first = github_client.post("/webhooks/github", content=body, headers=request_headers)
    second = github_client.post("/webhooks/github", content=body, headers=request_headers)

    assert first.status_code == 202
    assert first.json() == {"status": "accepted"}
    assert second.status_code == 202
    assert second.json() == {"status": "duplicate"}
    assert counts(github_settings.db_path) == (1, 1, 2)

    connection = sqlite3.connect(github_settings.db_path)
    try:
        outcomes = [
            row[0]
            for row in connection.execute(
                "SELECT outcome FROM github_audit ORDER BY id"
            ).fetchall()
        ]
    finally:
        connection.close()
    assert outcomes == ["accepted", "duplicate_delivery"]


def test_repeated_replays_create_only_one_duplicate_audit_row(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    body = make_body()
    request_headers = headers(body, str(uuid4()))

    for _ in range(3):
        response = github_client.post("/webhooks/github", content=body, headers=request_headers)
        assert response.status_code == 202

    assert counts(github_settings.db_path) == (1, 1, 2)


def test_deeply_nested_signed_payload_is_rejected(github_settings: Settings) -> None:
    body = b'{"note":' + b"[" * 10000 + b"]" * 10000 + b"}"
    settings = replace(github_settings, github_webhook_max_bytes=100000)

    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/webhooks/github",
            content=body,
            headers=headers(body, str(uuid4())),
        )

    assert response.status_code == 400
    assert response.json() == {"status": "rejected"}
    assert counts(settings.db_path) == (0, 0, 0)


def test_duplicate_delivery_is_case_normalized(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    body = make_body()
    delivery = str(uuid4())

    first = github_client.post(
        "/webhooks/github",
        content=body,
        headers=headers(body, delivery.upper()),
    )
    second = github_client.post(
        "/webhooks/github",
        content=body,
        headers=headers(body, delivery),
    )

    assert first.json() == {"status": "accepted"}
    assert second.json() == {"status": "duplicate"}
    assert counts(github_settings.db_path) == (1, 1, 2)


@pytest.mark.parametrize(
    ("body", "signature", "event", "delivery", "status_code"),
    [
        (make_body(), "sha256=" + "0" * 64, "push", None, 401),
        (make_body(), None, "push", None, 401),
        (make_body(), sign(make_body()), "Push", None, 400),
        (b'{"broken"', sign(b'{"broken"'), "push", None, 400),
        (make_body(), sign(make_body()), "push", "not-a-uuid", 400),
    ],
)
def test_rejected_requests_create_no_database_records(
    github_client: TestClient,
    github_settings: Settings,
    body: bytes,
    signature: str | None,
    event: str,
    delivery: str | None,
    status_code: int,
) -> None:
    request_headers = headers(body, delivery or str(uuid4()), event)
    if signature is None:
        request_headers.pop("x-hub-signature-256")
    else:
        request_headers["x-hub-signature-256"] = signature

    response = github_client.post("/webhooks/github", content=body, headers=request_headers)

    assert response.status_code == status_code
    assert counts(github_settings.db_path) == (0, 0, 0)


def test_oversized_chunked_request_creates_no_database_records(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    chunks = [b"a" * 700, b"b" * 700]
    response = github_client.post(
        "/webhooks/github",
        content=iter(chunks),
        headers=headers(b"".join(chunks), str(uuid4())),
    )
    assert response.status_code == 413
    assert counts(github_settings.db_path) == (0, 0, 0)


def test_transaction_rolls_back_all_writes_on_failure(
    github_client: TestClient,
    github_settings: Settings,
) -> None:
    connection = sqlite3.connect(github_settings.db_path)
    try:
        connection.execute("DROP TABLE github_audit")
        connection.commit()
    finally:
        connection.close()

    body = make_body()
    response = github_client.post(
        "/webhooks/github",
        content=body,
        headers=headers(body, str(uuid4())),
    )
    assert response.status_code == 500
    assert count_table(github_settings.db_path, "github_events") == 0
    assert count_table(github_settings.db_path, "github_jobs") == 0


def test_disabled_webhook_creates_no_database_records(
    client: TestClient,
    settings: Settings,
) -> None:
    body = make_body()
    response = client.post("/webhooks/github", content=body, headers=headers(body, str(uuid4())))
    assert response.status_code == 404
    assert counts(settings.db_path) == (0, 0, 0)


def test_logs_never_include_secret_signature_or_payload(
    github_client: TestClient,
    github_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("jarvis.github.webhook")
    monkeypatch.setattr(logger, "propagate", True)
    body = make_body()
    signature = sign(body)

    with caplog.at_level(logging.INFO, logger="jarvis.github.webhook"):
        response = github_client.post(
            "/webhooks/github",
            content=body,
            headers=headers(body, str(uuid4()), signature=signature),
        )

    assert response.status_code == 202
    assert SECRET not in caplog.text
    assert signature not in caplog.text
    assert "sensitive-marker" not in caplog.text
    assert github_settings.github_webhook_secret == SECRET
