"""GitHub webhook ingestion endpoint."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from jarvis.core.logging import get_logger
from jarvis.github.repository import DeliveryRecord, record_delivery
from jarvis.github.signature import SignatureError, verify_signature
from jarvis.github.streaming import BodyLimitError, read_limited_body

logger = get_logger("jarvis.github.webhook")
router = APIRouter(tags=["github"])

_EVENT_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_LOG_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


class WebhookRequestError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_log_value(value: str | None) -> str:
    if not value:
        return "unknown"
    if not _SAFE_LOG_PATTERN.fullmatch(value):
        return "invalid"
    return value[:64]


def _client_host(request: Request) -> str:
    client = request.client
    return _safe_log_value(client.host if client is not None else None)


def _reject(
    reason: str,
    request: Request,
    delivery_id: str | None,
    event: str | None,
    status_code: int,
) -> JSONResponse:
    logger.warning(
        "event=github.webhook.rejected reason=%s client=%s delivery_id=%s event=%s",
        reason,
        _client_host(request),
        _safe_log_value(delivery_id),
        _safe_log_value(event),
    )
    return JSONResponse({"status": "rejected"}, status_code=status_code)


def _validate_delivery(value: str | None) -> str:
    if not value or len(value) > 128:
        raise WebhookRequestError("invalid_delivery_header")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise WebhookRequestError("invalid_delivery_header") from exc
    return str(parsed)


def _validate_event(value: str | None) -> str:
    if not value or not _EVENT_PATTERN.fullmatch(value):
        raise WebhookRequestError("invalid_event_header")
    return value


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant: {value}")


def _parse_payload(raw_body: bytes) -> tuple[str, dict[str, Any]]:
    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WebhookRequestError("invalid_encoding") from exc
    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:
        raise WebhookRequestError("invalid_json") from exc
    if not isinstance(payload, dict):
        raise WebhookRequestError("payload_not_object")
    return text, payload


def _optional_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or any(ord(char) < 32 for char in text):
        return None
    return text


def _build_record(
    delivery_id: str,
    event: str,
    payload: dict[str, Any],
    payload_text: str,
) -> DeliveryRecord:
    action = _optional_text(payload.get("action"), 64)
    repository = None
    repository_value = payload.get("repository")
    if isinstance(repository_value, dict):
        repository = _optional_text(repository_value.get("full_name"), 200)

    installation_id = None
    installation_value = payload.get("installation")
    if isinstance(installation_value, dict):
        value = installation_value.get("id")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            installation_id = str(value)
        elif isinstance(value, str) and value.isdigit() and len(value) <= 64:
            installation_id = value

    return DeliveryRecord(
        delivery_id=delivery_id,
        event=event,
        action=action,
        repository=repository,
        installation_id=installation_id,
        payload=payload_text,
    )


@router.post("/webhooks/github")
async def github_webhook(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    delivery_header = request.headers.get("x-github-delivery")
    event_header = request.headers.get("x-github-event")

    if not settings.github_enabled or not settings.github_webhook_secret:
        logger.info("event=github.webhook.disabled client=%s", _client_host(request))
        return JSONResponse({"status": "disabled"}, status_code=404)

    try:
        raw_body = await read_limited_body(request, settings.github_webhook_max_bytes)
    except BodyLimitError as exc:
        return _reject(exc.reason, request, delivery_header, event_header, exc.status_code)
    except Exception:
        return _reject(
            "stream_error", request, delivery_header, event_header, 400
        )

    try:
        verify_signature(
            raw_body,
            request.headers.get("x-hub-signature-256"),
            settings.github_webhook_secret,
        )
    except SignatureError as exc:
        return _reject(
            f"signature_{exc.reason}", request, delivery_header, event_header, 401
        )

    try:
        delivery_id = _validate_delivery(delivery_header)
        event = _validate_event(event_header)
        payload_text, payload = _parse_payload(raw_body)
        record = _build_record(delivery_id, event, payload, payload_text)
    except WebhookRequestError as exc:
        return _reject(exc.reason, request, delivery_header, event_header, 400)

    try:
        accepted = record_delivery(
            request.app.state.database,
            record,
            settings.github_max_attempts,
        )
    except Exception as exc:
        logger.error(
            "event=github.webhook.persistence_error delivery_id=%s type=%s",
            _safe_log_value(delivery_id),
            type(exc).__name__,
        )
        return JSONResponse({"status": "error"}, status_code=500)

    if not accepted:
        logger.info(
            "event=github.webhook.duplicate delivery_id=%s event=%s",
            _safe_log_value(delivery_id),
            _safe_log_value(event),
        )
        return JSONResponse({"status": "duplicate"}, status_code=202)

    logger.info(
        "event=github.webhook.accepted delivery_id=%s event=%s action=%s repository=%s",
        _safe_log_value(delivery_id),
        _safe_log_value(event),
        _safe_log_value(record.action),
        _safe_log_value(record.repository),
    )
    return JSONResponse({"status": "accepted"}, status_code=202)
