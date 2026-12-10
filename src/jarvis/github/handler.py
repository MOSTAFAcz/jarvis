"""Read-only context processing for accepted GitHub webhook jobs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from typing import Any

from jarvis.analysis.service import IncidentAnalyzer
from jarvis.core.logging import get_logger
from jarvis.database.database import Database
from jarvis.notifications.models import Priority
from jarvis.notifications.service import NotificationEngine

from .api import GitHubAPIClient, GitHubAPIError
from .notifications import (
    api_failure_dedupe_key,
    api_failure_notification_text,
    dedupe_key,
    fallback_priority,
    incident_priority,
    is_higher,
    notification_text,
)
from .queue import ClaimedJob
from .repository import DeliveryRecord, load_delivery, utc_now

SUPPORTED_EVENTS = frozenset(
    {
        "issues",
        "pull_request",
        "issue_comment",
        "workflow_run",
        "push",
    }
)

_SAFE_AUDIT = re.compile(r"^[A-Za-z0-9_.:/@=-]+$")
_SAFE_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
_ASCII_DIGITS = re.compile(r"^[0-9]+$")

logger = get_logger("jarvis.github.handler")


class ContextError(RuntimeError):
    retryable = False


class InstallationMismatchError(ContextError):
    def __init__(self) -> None:
        super().__init__("webhook installation mismatch")


@dataclass(frozen=True)
class EventContext:
    delivery_id: str
    event: str
    action: str | None
    repository: str | None
    context: dict[str, Any]


def _safe_audit_value(value: str | None) -> str:
    if not value or not _SAFE_AUDIT.fullmatch(value):
        return "unknown"
    return value[:120]


def _parse_payload(text: str) -> dict[str, Any]:
    def reject_constant(value: str) -> Any:
        raise ValueError(value)

    try:
        payload = json.loads(text, parse_constant=reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ContextError("invalid webhook payload") from None
    if not isinstance(payload, dict):
        raise ContextError("invalid webhook payload")
    return payload


def _positive_id(value: object) -> int | str:
    if isinstance(value, bool):
        raise ContextError("missing event identifier")
    if isinstance(value, int) and value > 0:
        return value
    if (
        isinstance(value, str)
        and len(value) <= 32
        and _ASCII_DIGITS.fullmatch(value)
        and int(value) > 0
    ):
        return value
    raise ContextError("missing event identifier")


def _object_value(payload: dict[str, Any], *path: str) -> object:
    current: object = payload
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _repository_name(record: DeliveryRecord, payload: dict[str, Any]) -> str:
    candidate = record.repository or _object_value(payload, "repository", "full_name")
    if not isinstance(candidate, str) or not _SAFE_REPOSITORY.fullmatch(candidate):
        raise ContextError("missing repository context")
    return candidate


def _select(data: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: data[key] for key in keys if key in data}


class GitHubJobHandler:
    def __init__(
        self,
        database: Database,
        installation_id: int,
        api: GitHubAPIClient,
        analyzer: IncidentAnalyzer | None = None,
        *,
        notifier: NotificationEngine | None = None,
    ) -> None:
        self.database = database
        self.installation_id = installation_id
        self.api = api
        self.analyzer = analyzer
        self.notifier = notifier
        self.last_context: EventContext | None = None

    async def __call__(self, job: ClaimedJob) -> None:
        await self.handle(job)

    async def handle(self, job: ClaimedJob) -> None:
        self.last_context = None
        record = load_delivery(self.database, job.delivery_id)
        if record is None:
            raise ContextError("webhook event not found")
        if record.event not in SUPPORTED_EVENTS:
            self._audit(record, "context_ignored", f"event={record.event}")
            logger.info(
                "event=github.context.ignored delivery_id=%s event=%s",
                _safe_audit_value(record.delivery_id),
                _safe_audit_value(record.event),
            )
            return

        payload = _parse_payload(record.payload)
        self._validate_installation(payload, record.installation_id)
        repository = _repository_name(record, payload)
        owner, name = repository.split("/", 1)
        try:
            context = await self._dispatch(record.event, owner, name, payload)
        except GitHubAPIError:
            self._audit(record, "context_api_failed", "error=github_api")
            with contextlib.suppress(Exception):
                await self._enqueue_api_failure_notification(record, repository)
            raise
        self.last_context = EventContext(
            delivery_id=record.delivery_id,
            event=record.event,
            action=record.action,
            repository=repository,
            context=context,
        )
        self._audit(record, "context_fetched", f"event={record.event} repository={repository}")
        logger.info(
            "event=github.context.fetched delivery_id=%s event=%s repository=%s",
            _safe_audit_value(record.delivery_id),
            _safe_audit_value(record.event),
            _safe_audit_value(repository),
        )
        analysis: object | None = None
        baseline = fallback_priority(
            event=record.event, action=record.action, context=context
        )
        await self._enqueue_notification(record, repository, baseline, None)
        if self.analyzer is not None:
            try:
                analysis = await asyncio.to_thread(
                    self.analyzer.analyze,
                    delivery_id=record.delivery_id,
                    event=record.event,
                    action=record.action,
                    repository=repository,
                    context=context,
                    payload=payload,
                )
            except Exception:
                with contextlib.suppress(Exception):
                    self._audit(record, "analysis_failed", "error=incident_analysis")
                raise
        if analysis is not None and self.notifier is not None:
            final = incident_priority(
                event=record.event,
                action=record.action,
                context=context,
                analysis=analysis,
            )
            key = dedupe_key(record.delivery_id)
            current = await asyncio.to_thread(
                self.notifier.current_priority, source_key=key
            )
            if is_higher(final, current):
                await self._enqueue_notification(record, repository, final, analysis)

    async def _enqueue_notification(
        self,
        record: DeliveryRecord,
        repository: str,
        priority: Priority,
        analysis: object | None,
    ) -> None:
        if self.notifier is None:
            return
        title, message = notification_text(
            delivery_id=record.delivery_id,
            event=record.event,
            action=record.action,
            repository=repository,
            analysis=analysis,
        )
        await asyncio.to_thread(
            self.notifier.notify,
            source="github",
            priority=priority,
            title=title,
            message=message,
            dedupe_key=dedupe_key(record.delivery_id),
            adapters=["discord"],
        )

    async def _enqueue_api_failure_notification(
        self, record: DeliveryRecord, repository: str
    ) -> None:
        if self.notifier is None:
            return
        title, message = api_failure_notification_text(
            delivery_id=record.delivery_id,
            event=record.event,
            action=record.action,
            repository=repository,
        )
        await asyncio.to_thread(
            self.notifier.notify,
            source="github-system",
            priority=Priority.P2,
            title=title,
            message=message,
            dedupe_key=api_failure_dedupe_key(
                event=record.event, repository=repository
            ),
            adapters=["discord"],
        )

    def _validate_installation(self, payload: dict[str, Any], recorded: str | None) -> None:
        value = _object_value(payload, "installation", "id")
        expected = str(self.installation_id)
        if (
            value is None
            or recorded is None
            or isinstance(value, bool)
            or str(value) != expected
            or recorded != expected
        ):
            raise InstallationMismatchError()

    async def _dispatch(
        self,
        event: str,
        owner: str,
        repo: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if event == "issues":
            number = _positive_id(_object_value(payload, "issue", "number"))
            data = await asyncio.to_thread(self.api.get_issue, owner, repo, number)
            return {"issue": _select(data, ("number", "state", "comments", "updated_at"))}
        if event == "pull_request":
            number = _positive_id(
                _object_value(payload, "number") or _object_value(payload, "pull_request", "number")
            )
            data = await asyncio.to_thread(self.api.get_pull_request, owner, repo, number)
            result = _select(data, ("number", "state", "draft", "merged", "updated_at"))
            head = data.get("head")
            base = data.get("base")
            if isinstance(head, dict) and isinstance(head.get("sha"), str):
                result["head_sha"] = head["sha"]
            if isinstance(base, dict) and isinstance(base.get("ref"), str):
                result["base_ref"] = base["ref"]
            return {"pull_request": result}
        if event == "issue_comment":
            comment_id = _positive_id(_object_value(payload, "comment", "id"))
            data = await asyncio.to_thread(self.api.get_issue_comment, owner, repo, comment_id)
            return {"comment": _select(data, ("id", "created_at", "updated_at"))}
        if event == "workflow_run":
            run_id = _positive_id(_object_value(payload, "workflow_run", "id"))
            data = await asyncio.to_thread(self.api.get_workflow_run, owner, repo, run_id)
            return {
                "workflow_run": _select(
                    data,
                    ("id", "status", "conclusion", "event", "head_sha", "run_started_at"),
                )
            }
        after = _object_value(payload, "after")
        if not isinstance(after, str) or not _SHA.fullmatch(after):
            after = _object_value(payload, "head_commit", "id")
        if not isinstance(after, str) or not _SHA.fullmatch(after):
            raise ContextError("missing commit identifier")
        if payload.get("deleted") is True or set(after) == {"0"}:
            return {"commit": {"id": after, "deleted": True}}
        data = await asyncio.to_thread(self.api.get_commit, owner, repo, after)
        result = {"id": data.get("id") if isinstance(data.get("id"), str) else after}
        if isinstance(data.get("stats"), dict):
            total = data["stats"].get("total")
            if isinstance(total, int):
                result["changes"] = total
        return {"commit": result}

    def _audit(self, record: DeliveryRecord, outcome: str, detail: str) -> None:
        with self.database.connection() as connection:
            connection.execute(
                "INSERT INTO github_audit "
                "(delivery_id, event, action, outcome, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _safe_audit_value(record.delivery_id),
                    _safe_audit_value(record.event),
                    (
                        _safe_audit_value(record.action)
                        if record.action is not None
                        else None
                    ),
                    outcome,
                    _safe_audit_value(detail),
                    utc_now(),
                ),
            )
            connection.commit()
