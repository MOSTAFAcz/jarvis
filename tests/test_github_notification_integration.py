"""Integration tests for GitHub incident notifications and Discord outbox delivery."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from typing import Any

import pytest

from jarvis.communication.discord import (
    DiscordCommandPoller,
    DiscordMessage,
    DiscordNotificationAdapter,
    DiscordNotificationBot,
)
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.api import GitHubAPIError
from jarvis.github.handler import GitHubJobHandler
from jarvis.github.notifications import (
    analysis_priority,
    fallback_priority,
    incident_priority,
    notification_text,
)
from jarvis.github.queue import ClaimedJob
from jarvis.github.repository import DeliveryRecord, record_delivery
from jarvis.notifications import NotificationEngine, OutboxOnlyAdapter, Priority

DELIVERY_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


class FakeAPI:
    def get_issue(self, *args: object) -> dict[str, Any]:
        return {"number": 7, "state": "open", "comments": 2}

    def get_issue_comment(self, *args: object) -> dict[str, Any]:
        return {"id": 99, "body": "needs attention"}

    def get_pull_request(self, *args: object) -> dict[str, Any]:
        return {"number": 7, "draft": False}

    def get_workflow_run(self, *args: object) -> dict[str, Any]:
        return {"status": "completed", "conclusion": "success"}

    def get_commit(self, *args: object) -> dict[str, Any]:
        return {"sha": "abcdef1234567890"}

    def get_statuses(self, *args: object) -> list[dict[str, Any]]:
        return [{"state": "success", "context": "ci/test"}]


class FailingAPI(FakeAPI):
    def get_issue(self, *args: object) -> dict[str, Any]:
        raise GitHubAPIError("GitHub API returned HTTP 503")


@dataclass
class FakeAnalysis:
    severity: str
    summary: str = "Suspected dependency regression"
    confidence: float = 0.8
    requires_human_attention: bool = False
    recommended_steps: tuple[str, ...] = ("Inspect recent changes",)


class ExplodingAnalyzer:
    def analyze(self, **kwargs: Any) -> FakeAnalysis:
        raise RuntimeError("AI provider unavailable")


class StubAnalyzer:
    def __init__(self, analysis: FakeAnalysis) -> None:
        self.analysis = analysis
        self.calls = 0

    def analyze(self, **kwargs: Any) -> FakeAnalysis:
        self.calls += 1
        return self.analysis


class FakeGateway:
    def __init__(self, messages: list[DiscordMessage] | None = None) -> None:
        self.messages = list(messages or [])
        self.sent: list[tuple[str, str]] = []

    def send_message(self, channel_id: str, content: str) -> str:
        message_id = str(100 + len(self.sent))
        self.sent.append((channel_id, content))
        return message_id

    def list_messages(
        self, channel_id: str, *, after: str | None, limit: int
    ) -> list[DiscordMessage]:
        return list(self.messages)

    def close(self) -> None:
        return None


def _database(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.initialize()
    return database


def _engine(database: Database) -> NotificationEngine:
    return NotificationEngine(database, adapters=[OutboxOnlyAdapter("discord")])


def _handler(
    settings: Settings,
    database: Database,
    notifier: NotificationEngine,
    analyzer: object | None = None,
    *,
    api: object | None = None,
) -> tuple[GitHubJobHandler, ClaimedJob]:
    payload = {
        "action": "opened",
        "installation": {"id": 67890},
        "repository": {"full_name": "owner/repo"},
        "issue": {"number": 7},
    }
    record = DeliveryRecord(
        delivery_id=DELIVERY_ID,
        event="issues",
        action="opened",
        repository="owner/repo",
        installation_id="67890",
        payload=json.dumps(payload),
    )
    record_delivery(database, record, 3)
    job = ClaimedJob(
        id=1,
        delivery_id=DELIVERY_ID,
        kind="github.event",
        attempts=1,
        max_attempts=3,
        worker_id="worker-test",
        locked_at="2026-11-18T00:00:00.000+00:00",
        lease_expires_at="2026-11-18T00:10:00.000+00:00",
    )
    handler = GitHubJobHandler(
        database,
        "67890",
        api or FakeAPI(),
        analyzer,
        notifier=notifier,
    )
    return handler, job


def _rows(database: Database, sql: str) -> list[tuple[Any, ...]]:
    with database.connection() as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def test_fallback_priority_and_analysis_escalation() -> None:
    assert fallback_priority(event="push", action=None, context={}) is Priority.P3
    assert (
        fallback_priority(event="issues", action="opened", context={}) is Priority.P2
    )
    assert (
        fallback_priority(
            event="workflow_run",
            action=None,
            context={"workflow_run": {"conclusion": "failure"}},
        )
        is Priority.P1
    )
    assert analysis_priority(FakeAnalysis("critical")) is Priority.P1
    assert analysis_priority(FakeAnalysis("high")) is Priority.P2
    assert analysis_priority(None) is None
    assert (
        incident_priority(
            event="issues",
            action="opened",
            context={},
            analysis=FakeAnalysis("low"),
        )
        is Priority.P2
    )
    assert (
        incident_priority(
            event="issues",
            action="opened",
            context={},
            analysis=FakeAnalysis("critical"),
        )
        is Priority.P1
    )


def test_notification_text_is_redacted_and_requests_human_review() -> None:
    _, message = notification_text(
        delivery_id=DELIVERY_ID,
        event="issues",
        action="opened",
        repository="owner/repo",
        analysis=FakeAnalysis(
            severity="critical",
            summary="Token=abcdefghijklmnopqrstuvwxyz leaked",
            requires_human_attention=True,
        ),
    )
    assert "Human review required; no automatic action was taken." in message
    assert "abcdefghijklmnopqrstuvwxyz" not in message


def test_handler_enqueues_notification_and_dedupes_repeated_delivery(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)
    handler, job = _handler(settings, database, engine)
    asyncio.run(handler.handle(job))
    asyncio.run(handler.handle(job))

    rows = _rows(
        database,
        "SELECT source_key, dedupe_key, priority FROM notification_events",
    )
    deliveries = _rows(database, "SELECT adapter FROM notification_deliveries")
    assert rows == [(f"github:{DELIVERY_ID}", f"github:{DELIVERY_ID}", "P2")]
    assert deliveries == [("discord",)]


def test_notification_is_enqueued_before_ai_failure(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    handler, job = _handler(settings, database, engine, ExplodingAnalyzer())

    with pytest.raises(RuntimeError, match="AI provider unavailable"):
        asyncio.run(handler.handle(job))

    rows = _rows(database, "SELECT priority FROM notification_events")
    assert rows == [("P2",)]


def test_critical_analysis_escalates_once_and_retries_do_not_duplicate(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)
    analyzer = StubAnalyzer(FakeAnalysis("critical", requires_human_attention=True))
    handler, job = _handler(settings, database, engine, analyzer)

    asyncio.run(handler.handle(job))
    asyncio.run(handler.handle(job))

    rows = _rows(
        database,
        "SELECT priority, state FROM notification_events",
    )
    deliveries = _rows(database, "SELECT adapter FROM notification_deliveries")
    assert rows == [("P1", "queued")]
    assert len(deliveries) == 2
    assert all(row == ("discord",) for row in deliveries)
    assert analyzer.calls == 2


def test_github_outbox_is_delivered_and_acknowledged_by_discord_bot(
    settings: Settings,
) -> None:
    database = _database(settings)
    outbox = _engine(database)
    handler, job = _handler(settings, database, outbox)
    asyncio.run(handler.handle(job))

    gateway = FakeGateway()
    adapter = DiscordNotificationAdapter(gateway, "123456789", bot_user_id="111")
    engine = NotificationEngine(database, adapters=[adapter])
    commands = DiscordCommandPoller(
        gateway, "123456789", {"111"}, database=database
    )
    bot = DiscordNotificationBot(engine, adapter, commands)

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 1
    assert "P2 WARNING" in gateway.sent[0][1]
    assert "github" in gateway.sent[0][1]

    gateway.messages.append(
        DiscordMessage(id="10", author_id="111", content="!ack 1")
    )
    assert bot.process_commands() == 1
    state = _rows(database, "SELECT state FROM notification_events")[0][0]
    assert state == "acknowledged"


def test_api_failure_creates_system_notification_without_incident_claim(
    settings: Settings,
) -> None:
    database = _database(settings)
    engine = _engine(database)
    handler, job = _handler(settings, database, engine, api=FailingAPI())

    with pytest.raises(GitHubAPIError):
        asyncio.run(handler.handle(job))

    rows = _rows(
        database,
        "SELECT source, source_key, priority, message FROM notification_events",
    )
    assert len(rows) == 1
    source, source_key, priority, message = rows[0]
    assert source == "github-system"
    assert source_key.startswith("github-api:")
    assert source_key != f"github:{DELIVERY_ID}"
    assert priority == "P2"
    assert "incident status is unknown" in message
    assert "no automatic incident conclusion was made" in message
    assert "context_api_failed" in {
        str(row[0]) for row in _rows(database, "SELECT outcome FROM github_audit")
    }

    with pytest.raises(GitHubAPIError):
        asyncio.run(handler.handle(job))

    assert len(_rows(database, "SELECT id FROM notification_events")) == 1
    assert len(_rows(database, "SELECT id FROM notification_deliveries")) == 1


def test_api_failure_stays_retryable(settings: Settings) -> None:
    database = _database(settings)
    engine = _engine(database)
    handler, job = _handler(settings, database, engine, api=FailingAPI())

    with pytest.raises(GitHubAPIError) as exc_info:
        asyncio.run(handler.handle(job))

    assert getattr(exc_info.value, "retryable", True) is True


def test_concurrent_handlers_escalate_once(settings: Settings) -> None:
    # Two workers process the same delivery after a lease-expiry race; the
    # outbox must still contain exactly one baseline and one escalation delivery.
    database = _database(settings)
    engine = _engine(database)
    analyzer = StubAnalyzer(FakeAnalysis("critical", requires_human_attention=True))
    handler, job = _handler(settings, database, engine, analyzer)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def process() -> None:
        barrier.wait()
        try:
            asyncio.run(handler.handle(job))
        except BaseException as exc:  # noqa: BLE001 - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=process) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    notifications = _rows(database, "SELECT priority FROM notification_events")
    assert notifications == [("P1",)]
    priorities = sorted(
        str(row[0])
        for row in _rows(database, "SELECT priority FROM notification_deliveries")
    )
    assert priorities == ["P1", "P2"]
