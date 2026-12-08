"""Mock-based tests for the standalone Discord text bot."""

from __future__ import annotations

import json
import logging

import pytest

from jarvis.communication.discord import (
    DiscordBotRunner,
    DiscordBotSettings,
    DiscordCommandPoller,
    DiscordMessage,
    DiscordNotificationAdapter,
    DiscordNotificationBot,
    HttpDiscordGateway,
    load_discord_bot_settings,
)
from jarvis.communication.discord.gateway import DiscordApiError
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.notifications import NotificationEngine, NotificationPolicy, repository

T0 = "2026-11-26T16:00:00.000+00:00"


class FakeGateway:
    def __init__(
        self,
        *,
        fail_times: int = 0,
        fail_always: bool = False,
        messages: list[DiscordMessage] | None = None,
        rate_limit_times: int = 0,
        history_errors: list[Exception] | None = None,
    ) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.messages = list(messages or [])
        self.calls = 0
        self.closed = False
        self.fail_times = fail_times
        self.fail_always = fail_always
        self.rate_limit_times = rate_limit_times
        self.history_errors = list(history_errors or [])

    def send_message(self, channel_id: str, content: str) -> str:
        self.calls += 1
        if self.fail_always or self.calls <= self.fail_times:
            raise DiscordApiError(
                "discord api http 503 unavailable",
                status_code=503,
                retry_after=0.01,
                retryable=True,
            )
        message_id = str(1000 + len(self.sent))
        self.sent.append((channel_id, content, message_id))
        return message_id

    def list_messages(
        self,
        channel_id: str,
        *,
        after: str | None = None,
        before: str | None = None,
        limit: int = 50,
    ) -> list[DiscordMessage]:
        if self.history_errors:
            raise self.history_errors.pop(0)
        if self.rate_limit_times > 0:
            self.rate_limit_times -= 1
            raise DiscordApiError(
                "discord api http 429 rate limited",
                status_code=429,
                retry_after=0.001,
                retryable=True,
            )
        items = list(self.messages)
        if after is not None:
            items = [item for item in items if int(item.id) > int(after)]
        if before is not None:
            items = [item for item in items if int(item.id) < int(before)]
        items.sort(key=lambda item: int(item.id), reverse=True)
        return items[: max(1, min(limit, 100))]

    def close(self) -> None:
        self.closed = True


class StoppingBot:
    def __init__(self) -> None:
        self.runner: DiscordBotRunner | None = None
        self.closed = False

    def process_notifications(self) -> int:
        if self.runner is not None:
            self.runner.request_stop()
        return 0

    def process_commands(self) -> int:
        return 0

    def close(self) -> None:
        self.closed = True


class _FakeResponse:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    def read(self, size: int | None = None) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> bool:
        return False


class _FakeOpener:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.requests: list[tuple[object, float | None]] = []

    def open(self, request: object, timeout: float | None = None) -> _FakeResponse:
        self.requests.append((request, timeout))
        return self.response


def _database(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.initialize()
    return database


def _bot(
    settings: Settings,
    gateway: FakeGateway,
    *,
    policy: NotificationPolicy | None = None,
    bot_user_id: str | None = "111",
) -> tuple[DiscordNotificationBot, NotificationEngine]:
    database = _database(settings)
    adapter = DiscordNotificationAdapter(
        gateway, "123456789", bot_user_id=bot_user_id
    )
    engine = NotificationEngine(database, adapters=[adapter], policy=policy)
    commands = DiscordCommandPoller(
        gateway, "123456789", {"111"}, database=database
    )
    return DiscordNotificationBot(engine, adapter, commands), engine


def _notify(engine: NotificationEngine, key: str, priority: str = "P2") -> None:
    engine.notify(
        source="test",
        priority=priority,
        title="Build failed",
        message="Pipeline 42 failed",
        dedupe_key=key,
        now=T0,
    )


def _expire_sent_delivery(engine: NotificationEngine, *, attempts: int = 1) -> None:
    with engine.database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET state = ?, attempts = ?, message_id = NULL, "
            "lease_until = ?, worker_id = ?, claim_token = ? WHERE id = 1",
            ("processing", attempts, "2026-11-26T15:59:00.000+00:00", "old", "old-token"),
        )
        connection.commit()


def test_discord_delivery_stores_message_id(settings: Settings) -> None:
    gateway = FakeGateway()
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:delivery")

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 1
    channel, content, message_id = gateway.sent[0]
    assert channel == "123456789"
    assert "[P2 WARNING]" in content
    assert "delivery=1" in content

    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert delivery.message_id == "1000"
    assert repository.audit_outcomes(engine.database) == ["created", "queued", "delivered"]


def test_discord_outage_retries_then_delivers(settings: Settings) -> None:
    gateway = FakeGateway(fail_times=1)
    policy = NotificationPolicy(max_attempts=3, retry_base_seconds=1, retry_max_seconds=1)
    bot, engine = _bot(settings, gateway, policy=policy)
    _notify(engine, "discord:outage", priority="P1")

    assert bot.process_notifications() == 1
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "queued"
    assert delivery.attempts == 1
    assert "NotificationDeliveryError" in str(delivery.last_error)
    assert "503" in str(delivery.last_error)

    assert bot.process_notifications() == 1
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert delivery.message_id == "1000"
    outcomes = repository.audit_outcomes(engine.database)
    assert "failed" in outcomes
    assert "retry_scheduled" in outcomes
    assert "delivered" in outcomes


def test_authorized_ack_updates_outbox(settings: Settings) -> None:
    message = DiscordMessage(id="10", author_id="111", content="!ack 1")
    gateway = FakeGateway(messages=[message])
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:ack")
    bot.process_notifications()

    assert bot.process_commands() == 1
    delivery = repository.load_delivery(engine.database, 1)
    notification = repository.load_notification(engine.database, 1)
    assert delivery is not None and delivery.state.value == "acknowledged"
    assert notification is not None and notification.state.value == "acknowledged"
    assert "acknowledged" in repository.audit_outcomes(engine.database)


def test_unauthorized_ack_is_ignored(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    message = DiscordMessage(id="10", author_id="999", content="!ack 1")
    gateway = FakeGateway(messages=[message])
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:denied")
    bot.process_notifications()

    with caplog.at_level(logging.WARNING):
        assert bot.process_commands() == 0
    assert "event=discord.command.denied" in caplog.text
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None and delivery.state.value == "sent"


def test_settings_and_gateway_repr_hide_token() -> None:
    token = "discord-test-token-abcdefghijk"
    settings = load_discord_bot_settings(
        {
            "JARVIS_DISCORD_BOT_TOKEN": token,
            "JARVIS_DISCORD_CHANNEL_ID": "123456789",
            "JARVIS_DISCORD_ALLOWED_USER_IDS": "111,222",
        }
    )
    gateway = HttpDiscordGateway(token, api_base_url=settings.api_base_url, timeout_seconds=1.0)

    assert token not in repr(settings)
    assert token not in repr(gateway)
    assert "token" not in repr(settings)
    assert DiscordBotSettings(token=token, channel_id="123", allowed_user_ids=frozenset({"111"}))


def test_existing_commands_are_not_replayed_after_startup() -> None:
    message = DiscordMessage(id="10", author_id="111", content="!ack 1")
    gateway = FakeGateway(messages=[message])
    poller = DiscordCommandPoller(gateway, "123456789", {"111"})

    poller.mark_seen()

    assert poller.cursor == "10"
    assert poller.poll() == []


def test_graceful_shutdown_closes_gateway() -> None:
    bot = StoppingBot()
    runner = DiscordBotRunner(
        bot, poll_seconds=0.01, command_poll_seconds=0.01
    )
    bot.runner = runner

    runner.run()

    assert runner.stop_event.is_set()
    assert bot.closed is True


def test_reconciliation_recovers_message_after_crash(settings: Settings) -> None:
    gateway = FakeGateway()
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:reconcile")
    assert bot.process_notifications() == 1
    content = gateway.sent[0][1]
    gateway.messages.append(
        DiscordMessage(id="1000", author_id="111", content=content)
    )
    with engine.database.connection() as connection:
        connection.execute(
            "UPDATE notification_deliveries SET state = ?, attempts = 1, message_id = NULL, "
            "lease_until = ?, worker_id = ?, claim_token = ? WHERE id = 1",
            ("processing", "2026-11-26T15:59:00.000+00:00", "old", "old-token"),
        )
        connection.commit()

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 1
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert delivery.message_id == "1000"
    outcomes = repository.audit_outcomes(engine.database)
    assert outcomes.count("delivered") == 1
    assert outcomes.count("recovered") == 1


def test_command_polling_reads_multiple_pages(settings: Settings) -> None:
    messages = [
        DiscordMessage(id=str(2000 + index), author_id="111", content="!ack 1")
        for index in range(1, 151)
    ]
    gateway = FakeGateway(messages=messages)
    poller = DiscordCommandPoller(
        gateway, "123456789", {"111"}, database=_database(settings)
    )

    commands = poller.poll()

    assert len(commands) == 150
    assert commands[0].message_id == "2001"
    assert commands[-1].message_id == "2150"
    assert poller.cursor == "2150"


def test_command_rate_limit_is_propagated(settings: Settings) -> None:
    gateway = FakeGateway(rate_limit_times=1)
    poller = DiscordCommandPoller(gateway, "123456789", {"111"})

    with pytest.raises(DiscordApiError) as exc_info:
        poller.poll()

    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 0.001


class RateLimitedBot:
    def __init__(self) -> None:
        self.runner: DiscordBotRunner | None = None
        self.calls = 0
        self.closed = False

    def process_notifications(self) -> int:
        return 0

    def process_commands(self) -> int:
        self.calls += 1
        if self.calls == 1:
            raise DiscordApiError(
                "discord api http 429 rate limited",
                status_code=429,
                retry_after=0.001,
                retryable=True,
            )
        if self.runner is not None:
            self.runner.request_stop()
        return 0

    def close(self) -> None:
        self.closed = True


def test_runner_respects_command_rate_limit_backoff() -> None:
    bot = RateLimitedBot()
    runner = DiscordBotRunner(
        bot, poll_seconds=0.001, command_poll_seconds=0.001
    )
    bot.runner = runner

    runner.run()

    assert bot.calls == 2
    assert bot.closed is True


def test_cursor_survives_poller_restart(settings: Settings) -> None:
    database = _database(settings)
    messages = [
        DiscordMessage(id="10", author_id="111", content="!ack 1"),
        DiscordMessage(id="11", author_id="999", content="ignore me"),
    ]
    gateway = FakeGateway(messages=messages)
    first = DiscordCommandPoller(gateway, "123456789", {"111"}, database=database)

    assert len(first.poll()) == 1
    assert first.cursor == "11"

    second = DiscordCommandPoller(gateway, "123456789", {"111"}, database=database)

    assert second.cursor == "11"
    assert second.poll() == []


def test_ack_audit_contains_discord_user_id(settings: Settings) -> None:
    message = DiscordMessage(id="10", author_id="111", content="!ack 1")
    gateway = FakeGateway(messages=[message])
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:audit-user")
    bot.process_notifications()
    assert bot.process_commands() == 1

    with engine.database.connection() as connection:
        detail = connection.execute(
            "SELECT detail FROM notification_audit WHERE outcome = 'acknowledged'"
        ).fetchone()[0]
    assert "actor=111" in detail


@pytest.mark.parametrize(
    "api_base_url",
    [
        "http://discord.com/api/v10",
        "https://discord.com.evil.test/api/v10",
        "https://evil.test/api/v10",
        "https://discord.com/api/v11",
        "https://discord.com/api/v10/extra",
        "https://user@discord.com/api/v10",
        "https://discord.com:443/api/v10",
        "not-a-url",
        "",
    ],
)
def test_http_gateway_rejects_untrusted_api_base_url(api_base_url: str) -> None:
    with pytest.raises(ValueError, match="trusted Discord API"):
        HttpDiscordGateway(
            "test-token-value", api_base_url=api_base_url, timeout_seconds=1.0
        )


def test_http_gateway_accepts_trusted_api_base_url() -> None:
    gateway = HttpDiscordGateway(
        "test-token-value",
        api_base_url="https://discord.com/api/v10/",
        timeout_seconds=1.0,
    )
    assert "discord.com" in repr(gateway)


def test_http_gateway_send_message_builds_expected_request() -> None:
    gateway = HttpDiscordGateway(
        "test-token-value",
        api_base_url="https://discord.com/api/v10",
        timeout_seconds=2.0,
    )
    gateway._opener = _FakeOpener(_FakeResponse({"id": 123}))
    assert gateway.send_message("123456789", "hello") == "123"

    request, timeout = gateway._opener.requests[0]
    assert request.full_url == "https://discord.com/api/v10/channels/123456789/messages"
    assert request.get_method() == "POST"
    assert request.headers["Authorization"] == "Bot test-token-value"
    assert json.loads(request.data) == {"content": "hello"}
    assert timeout == 2.0


def test_http_gateway_list_messages_builds_expected_query() -> None:
    gateway = HttpDiscordGateway(
        "test-token-value",
        api_base_url="https://discord.com/api/v10",
        timeout_seconds=2.0,
    )
    gateway._opener = _FakeOpener(_FakeResponse([]))
    assert gateway.list_messages("123456789", after="10", before="20", limit=25) == []

    request, _ = gateway._opener.requests[0]
    assert request.full_url == (
        "https://discord.com/api/v10/channels/123456789/messages?limit=25&after=10&before=20"
    )
    assert request.get_method() == "GET"


def test_reconciliation_fails_closed_without_bot_user_id(settings: Settings) -> None:
    gateway = FakeGateway()
    bot, engine = _bot(settings, gateway, bot_user_id=None)
    _notify(engine, "discord:no-bot-id", priority="P1")
    assert bot.process_notifications() == 1
    content = gateway.sent[0][1]
    gateway.messages.append(
        DiscordMessage(id="1000", author_id="999", content=content)
    )
    _expire_sent_delivery(engine)

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 2
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert delivery.message_id == "1001"
    outcomes = repository.audit_outcomes(engine.database)
    assert outcomes.count("delivered") == 2
    assert "recovered" not in outcomes


def test_reconciliation_ignores_foreign_author_with_bot_user_id(
    settings: Settings,
) -> None:
    gateway = FakeGateway()
    bot, engine = _bot(settings, gateway, bot_user_id="111")
    _notify(engine, "discord:foreign-author", priority="P1")
    assert bot.process_notifications() == 1
    content = gateway.sent[0][1]
    gateway.messages.append(
        DiscordMessage(id="1000", author_id="999", content=content)
    )
    _expire_sent_delivery(engine)

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 2
    assert repository.audit_outcomes(engine.database).count("recovered") == 0


def test_history_403_does_not_dead_letter_notification(settings: Settings) -> None:
    gateway = FakeGateway(
        history_errors=[
            DiscordApiError(
                "discord api http 403 missing access",
                status_code=403,
                retryable=False,
            )
        ]
    )
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:history-403", priority="P1")
    assert bot.process_notifications() == 1
    _expire_sent_delivery(engine)

    assert bot.process_notifications() == 1
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert len(gateway.sent) == 2
    assert "reconcile_unavailable" in repository.audit_outcomes(engine.database)
    with engine.database.connection() as connection:
        detail = connection.execute(
            "SELECT detail FROM notification_audit WHERE outcome = 'reconcile_unavailable'"
        ).fetchone()[0]
    assert "transient=false" in detail


@pytest.mark.parametrize(
    "error",
    [
        DiscordApiError("discord api unavailable", retryable=True),
        DiscordApiError(
            "discord api http 408 request timeout", status_code=408, retryable=True
        ),
        TimeoutError("history timed out"),
    ],
)
def test_transient_history_failure_preserves_notification(
    settings: Settings, error: Exception
) -> None:
    gateway = FakeGateway(history_errors=[error])
    bot, engine = _bot(settings, gateway)
    _notify(engine, f"discord:history-{type(error).__name__}", priority="P1")
    assert bot.process_notifications() == 1
    _expire_sent_delivery(engine)

    assert bot.process_notifications() == 1
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert len(gateway.sent) == 2
    assert "reconcile_unavailable" in repository.audit_outcomes(engine.database)
    with engine.database.connection() as connection:
        detail = connection.execute(
            "SELECT detail FROM notification_audit WHERE outcome = 'reconcile_unavailable'"
        ).fetchone()[0]
    assert "transient=true" in detail


def test_history_retry_recovers_after_transient_failure(settings: Settings) -> None:
    gateway = FakeGateway(
        history_errors=[DiscordApiError("discord api unavailable", retryable=True)]
    )
    bot, engine = _bot(settings, gateway)
    _notify(engine, "discord:history-retry", priority="P1")
    assert bot.process_notifications() == 1
    content = gateway.sent[0][1]
    gateway.messages.append(
        DiscordMessage(id="1000", author_id="111", content=content)
    )
    _expire_sent_delivery(engine)

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 2
    _expire_sent_delivery(engine, attempts=2)

    assert bot.process_notifications() == 1
    assert len(gateway.sent) == 2
    delivery = repository.load_delivery(engine.database, 1)
    assert delivery is not None
    assert delivery.state.value == "sent"
    assert delivery.message_id == "1000"
    assert repository.audit_outcomes(engine.database).count("recovered") == 1
