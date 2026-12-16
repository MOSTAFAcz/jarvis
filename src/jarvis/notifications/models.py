"""Data models for durable notifications."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Priority(StrEnum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"

    @classmethod
    def parse(cls, value: str | Priority) -> Priority:
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().upper())
        except ValueError as exc:
            raise ValueError("priority must be P1, P2, or P3") from exc


class NotificationState(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SENT = "sent"
    ACKNOWLEDGED = "acknowledged"
    DEAD = "dead"


@dataclass(frozen=True)
class Notification:
    id: int | None
    source: str
    priority: Priority
    title: str
    message: str
    source_key: str
    dedupe_key: str
    state: NotificationState
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Delivery:
    id: int | None
    notification_id: int
    adapter: str
    recipient: str
    state: NotificationState
    attempts: int
    max_attempts: int
    run_after: str
    lease_until: str | None
    worker_id: str | None
    claim_token: str | None
    last_error: str | None
    message_id: str | None
    created_at: str
    updated_at: str
    priority: Priority = Priority.P3
