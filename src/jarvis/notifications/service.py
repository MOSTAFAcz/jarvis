"""Durable notification engine with priority, cooldown, retry, and ack support."""

from __future__ import annotations

import contextlib
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Protocol, runtime_checkable
from uuid import uuid4

from jarvis.core.redaction import redact_text
from jarvis.database.database import Database

from . import repository
from .models import Delivery, Notification, NotificationState, Priority

MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60
DEFAULT_COOLDOWNS = {Priority.P1: 0.0, Priority.P2: 300.0, Priority.P3: 1800.0}
_PRIORITY_RANK = {Priority.P3: 1, Priority.P2: 2, Priority.P1: 3}


class NotificationDeliveryError(RuntimeError):
    def __init__(
        self,
        message: str = "notification delivery failed",
        *,
        retryable: bool = True,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class NotificationReconciliationError(RuntimeError):
    def __init__(
        self,
        message: str = "notification reconciliation unavailable",
        *,
        retryable: bool = True,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class NotificationPolicy:
    max_attempts: int = 3
    retry_base_seconds: float = 5.0
    retry_max_seconds: float = 300.0
    adapter_cooldowns: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.retry_base_seconds <= 0:
            raise ValueError("retry_base_seconds must be positive")
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry_max_seconds must be >= retry_base_seconds")
        for adapter, seconds in self.adapter_cooldowns.items():
            if not adapter.strip():
                raise ValueError("adapter names must not be empty")
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError("cooldown seconds must be finite and non-negative")

    def cooldown_seconds(self, priority: Priority, adapter: str) -> float:
        if priority is Priority.P1:
            return 0.0
        return self.adapter_cooldowns.get(adapter, DEFAULT_COOLDOWNS[priority])

    def retry_after(self, attempt: int) -> float:
        if attempt < 1:
            raise ValueError("attempt must be at least 1")
        return min(self.retry_max_seconds, self.retry_base_seconds * (2 ** (attempt - 1)))


@runtime_checkable
class NotificationAdapter(Protocol):
    name: str

    def send(self, notification: Notification, delivery: Delivery) -> str | None: ...


class NullAdapter:
    name = "null"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[int] = []

    def send(self, notification: Notification, delivery: Delivery) -> str | None:
        if self.fail:
            raise NotificationDeliveryError("synthetic delivery failure")
        message_id = f"null-{delivery.id}"
        self.sent.append(int(delivery.id or 0))
        return message_id


class OutboxOnlyAdapter:
    def __init__(self, name: str = "discord") -> None:
        self.name = _required_text(name, "name", 64)

    def send(self, notification: Notification, delivery: Delivery) -> str | None:
        raise NotificationDeliveryError(
            "outbox-only adapter cannot send", retryable=False
        )


def _required_text(value: object, name: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    text = " ".join(value.split())
    if not text or len(text) > limit:
        raise ValueError(f"{name} must be between 1 and {limit} characters")
    return text


def _safe_text(value: object, limit: int = 128) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return redact_text(text)[:limit] or None


def _error_detail(error: BaseException) -> str:
    detail = " ".join(str(error).split())
    name = type(error).__name__
    return redact_text(f"{name}: {detail}" if detail else name)[:500]


def _bounded_retry_after(value: object) -> float | None:
    try:
        delay = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(delay) or delay <= 0:
        return None
    return min(delay, MAX_RETRY_AFTER_SECONDS)


class NotificationEngine:
    def __init__(
        self,
        database: Database,
        *,
        adapters: Sequence[NotificationAdapter] | None = None,
        policy: NotificationPolicy | None = None,
        worker_id: str | None = None,
        lease_seconds: float = 30.0,
    ) -> None:
        selected = tuple(adapters if adapters is not None else (NullAdapter(),))
        names = [adapter.name for adapter in selected]
        if not names or len(names) != len(set(names)):
            raise ValueError("adapter names must be unique and non-empty")
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be a finite positive number")
        self.database = database
        self.adapters = {adapter.name: adapter for adapter in selected}
        self.default_adapters = tuple(names)
        self.policy = policy or NotificationPolicy()
        self.worker_id = _required_text(
            worker_id or f"worker-{uuid4().hex[:12]}", "worker_id", 128
        )
        self.lease_seconds = lease_seconds

    def notify(
        self,
        *,
        source: str,
        priority: str | Priority,
        title: str,
        message: str,
        dedupe_key: str,
        adapters: Sequence[str] | None = None,
        recipient: str = "default",
        now: datetime | str | None = None,
    ) -> Notification | None:
        level = Priority.parse(priority)
        source_name = _required_text(source, "source", 64)
        safe_title = _required_text(title, "title", 200)
        safe_message = _required_text(message, "message", 2000)
        source_key = _required_text(dedupe_key, "dedupe_key", 200)
        safe_recipient = _required_text(recipient, "recipient", 128)
        stamp = repository.timestamp(now)

        requested = tuple(adapters if adapters is not None else self.default_adapters)
        if not requested:
            raise ValueError("at least one adapter is required")
        existing = repository.load_notification_by_source_key(self.database, source_key)
        escalating = (
            existing is not None
            and _PRIORITY_RANK[level] > _PRIORITY_RANK[existing.priority]
        )
        allowed: list[str] = []
        seen: set[str] = set()
        for adapter_name in requested:
            if adapter_name not in self.adapters:
                raise ValueError(f"unknown adapter: {adapter_name}")
            if adapter_name in seen:
                continue
            seen.add(adapter_name)
            cooldown = self.policy.cooldown_seconds(level, adapter_name)
            if (
                not escalating
                and cooldown > 0
                and repository.has_recent_delivery(
                    self.database,
                    source_key=source_key,
                    adapter=adapter_name,
                    recipient=safe_recipient,
                    since=repository.shift(stamp, -cooldown),
                )
            ):
                repository.insert_audit(
                    self.database,
                    notification_id=None,
                    delivery_id=None,
                    outcome="cooldown_skipped",
                    detail=f"adapter={adapter_name} seconds={int(cooldown)}",
                    now=stamp,
                )
                continue
            allowed.append(adapter_name)
        if not allowed:
            return None

        dedupe_value = source_key if existing is None else existing.dedupe_key
        candidate = Notification(
            id=None,
            source=source_name,
            priority=level,
            title=safe_title,
            message=safe_message,
            source_key=source_key,
            dedupe_key=dedupe_value,
            state=NotificationState.QUEUED,
            created_at=stamp,
            updated_at=stamp,
        )
        notification, inserted = repository.create_notification(self.database, candidate)
        repairing = False
        if inserted:
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=None,
                outcome="created",
                detail=f"priority={level.value} source={source_name}",
                now=stamp,
            )
        elif _PRIORITY_RANK[level] > _PRIORITY_RANK[notification.priority]:
            refreshed = repository.refresh_notification(
                self.database,
                int(notification.id),
                priority=level,
                title=safe_title,
                message=safe_message,
                now=stamp,
            )
            if refreshed is not None:
                notification = refreshed
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=None,
                outcome="escalated",
                detail=f"priority={level.value} source={source_name}",
                now=stamp,
            )
        elif level is notification.priority:
            # Same priority seen again (for example a retry after a crash
            # between the notification write and the delivery insert). Do not
            # re-notify at a lower priority, but still attempt to (re)queue the
            # delivery so an interrupted write can complete. The unique
            # (notification_id, adapter, priority) index keeps this idempotent.
            repairing = True
        else:
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=None,
                outcome="duplicate",
                detail=f"priority={level.value} source={source_name}",
                now=stamp,
            )
            return notification

        queued = 0
        for adapter_name in allowed:
            delivery_id = repository.create_delivery(
                self.database,
                notification_id=int(notification.id),
                adapter=adapter_name,
                recipient=safe_recipient,
                max_attempts=self.policy.max_attempts,
                now=stamp,
                priority=level,
            )
            if delivery_id is None:
                repository.insert_audit(
                    self.database,
                    notification_id=notification.id,
                    delivery_id=None,
                    outcome="escalation_delivery_duplicate",
                    detail=f"adapter={adapter_name} priority={level.value}",
                    now=stamp,
                )
                continue
            queued += 1
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=delivery_id,
                outcome="queued",
                detail=f"adapter={adapter_name}",
                now=stamp,
            )
        if repairing:
            if queued:
                repository.insert_audit(
                    self.database,
                    notification_id=notification.id,
                    delivery_id=None,
                    outcome="delivery_repaired",
                    detail=f"priority={level.value} source={source_name}",
                    now=stamp,
                )
            else:
                repository.insert_audit(
                    self.database,
                    notification_id=notification.id,
                    delivery_id=None,
                    outcome="duplicate",
                    detail=f"priority={level.value} source={source_name}",
                    now=stamp,
                )
                return notification
        return notification

    def current_priority(self, *, source_key: str) -> Priority | None:
        key = _required_text(source_key, "source_key", 200)
        notification = repository.load_notification_by_source_key(self.database, key)
        return notification.priority if notification is not None else None

    def process_due(
        self, *, now: datetime | str | None = None, limit: int = 100
    ) -> list[int]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        stamp = repository.timestamp(now)
        processed: list[int] = []
        claimed = repository.claim_due_deliveries(
            self.database,
            now=stamp,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            limit=limit,
        )
        for delivery in claimed:
            notification = repository.load_notification(self.database, delivery.notification_id)
            if notification is None:
                self._abandon(delivery, stamp)
                processed.append(int(delivery.id))
                continue
            adapter = self.adapters.get(delivery.adapter)
            if adapter is None:
                self._safe_finish(
                    partial(
                        self._fail,
                        delivery,
                        notification,
                        NotificationDeliveryError("adapter not registered", retryable=False),
                        stamp,
                    )
                )
                processed.append(int(delivery.id))
                continue
            try:
                existing_id = None
                if delivery.attempts > 1 and delivery.message_id is None:
                    try:
                        existing_id = self._find_existing_message_id(
                            adapter, notification, delivery
                        )
                    except NotificationReconciliationError as error:
                        with contextlib.suppress(Exception):
                            repository.insert_audit(
                                self.database,
                                notification_id=notification.id,
                                delivery_id=delivery.id,
                                outcome="reconcile_unavailable",
                                detail=(
                                    f"adapter={delivery.adapter} "
                                    f"transient={'true' if error.retryable else 'false'} "
                                    f"{_error_detail(error)}"
                                ),
                                now=stamp,
                            )
                        existing_id = None
                message_id = (
                    existing_id
                    if existing_id is not None
                    else adapter.send(notification, delivery)
                )
            except Exception as error:
                self._safe_finish(
                    partial(self._fail, delivery, notification, error, stamp)
                )
            else:
                outcome = "recovered" if existing_id is not None else "delivered"
                self._safe_finish(
                    partial(
                        self._succeed,
                        delivery,
                        notification,
                        message_id,
                        stamp,
                        outcome=outcome,
                    )
                )
            processed.append(int(delivery.id))
        return processed

    def acknowledge(
        self,
        delivery_id: int,
        *,
        now: datetime | str | None = None,
        actor: str | None = None,
    ) -> bool:
        stamp = repository.timestamp(now)
        result = repository.acknowledge_delivery(self.database, delivery_id, now=stamp)
        if result is None:
            return False
        delivery, notification, changed = result
        if changed:
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=delivery.id,
                outcome="acknowledged",
                detail=f"adapter={delivery.adapter} actor={_safe_text(actor, 64) or 'unknown'}",
                now=stamp,
            )
        return True

    def _safe_finish(self, action) -> None:
        try:
            action()
        except repository.ClaimLostError:
            return

    def _find_existing_message_id(
        self,
        adapter: NotificationAdapter,
        notification: Notification,
        delivery: Delivery,
    ) -> str | None:
        finder = getattr(adapter, "find_message_id", None)
        if not callable(finder):
            return None
        return finder(notification, delivery)

    def _abandon(self, delivery: Delivery, stamp: str) -> None:
        self._safe_finish(
            lambda: repository.finish_delivery(
                self.database,
                delivery,
                state=NotificationState.QUEUED,
                now=stamp,
                last_error="notification missing",
            )
        )

    def _succeed(
        self,
        delivery: Delivery,
        notification: Notification,
        message_id: object,
        stamp: str,
        *,
        outcome: str = "delivered",
    ) -> None:
        finished = repository.finish_delivery(
            self.database,
            delivery,
            state=NotificationState.SENT,
            now=stamp,
            last_error=None,
            message_id=_safe_text(message_id),
        )
        repository.set_notification_state_from_deliveries(
            self.database, delivery.notification_id, now=stamp
        )
        repository.insert_audit(
            self.database,
            notification_id=notification.id,
            delivery_id=finished.id,
            outcome=outcome,
            detail=f"adapter={delivery.adapter} attempts={delivery.attempts}",
            now=stamp,
        )

    def _fail(
        self,
        delivery: Delivery,
        notification: Notification,
        error: BaseException,
        stamp: str,
    ) -> None:
        attempts = delivery.attempts
        detail = _error_detail(error)
        retryable = bool(getattr(error, "retryable", True))
        if retryable and attempts < delivery.max_attempts:
            explicit = _bounded_retry_after(getattr(error, "retry_after", None))
            delay = explicit if explicit is not None else self.policy.retry_after(attempts)
            run_after = repository.shift(stamp, delay)
            finished = repository.finish_delivery(
                self.database,
                delivery,
                state=NotificationState.QUEUED,
                now=stamp,
                run_after=run_after,
                last_error=detail,
                message_id=delivery.message_id,
            )
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=finished.id,
                outcome="failed",
                detail=f"adapter={delivery.adapter} attempts={attempts} {detail}",
                now=stamp,
            )
            repository.insert_audit(
                self.database,
                notification_id=notification.id,
                delivery_id=finished.id,
                outcome="retry_scheduled",
                detail=f"adapter={delivery.adapter} attempts={attempts}",
                now=stamp,
            )
            return
        finished = repository.finish_delivery(
            self.database,
            delivery,
            state=NotificationState.DEAD,
            now=stamp,
            last_error=detail,
            message_id=delivery.message_id,
        )
        repository.set_notification_state_from_deliveries(
            self.database, delivery.notification_id, now=stamp
        )
        repository.insert_audit(
            self.database,
            notification_id=notification.id,
            delivery_id=finished.id,
            outcome="failed",
            detail=f"adapter={delivery.adapter} attempts={attempts} {detail}",
            now=stamp,
        )


__all__ = [
    "DEFAULT_COOLDOWNS",
    "MAX_RETRY_AFTER_SECONDS",
    "NotificationAdapter",
    "NotificationDeliveryError",
    "NotificationEngine",
    "NotificationReconciliationError",
    "NotificationPolicy",
    "NullAdapter",
    "OutboxOnlyAdapter",
]
