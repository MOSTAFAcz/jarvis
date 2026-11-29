"""Discord bot orchestration using the Notification Core outbox."""

from __future__ import annotations

from logging import getLogger

from jarvis.notifications import NotificationEngine, NotificationState, repository

from .adapter import DiscordNotificationAdapter
from .commands import DiscordCommandPoller

logger = getLogger("jarvis.communication.discord.bot")


class DiscordNotificationBot:
    def __init__(
        self,
        engine: NotificationEngine,
        adapter: DiscordNotificationAdapter,
        commands: DiscordCommandPoller,
        *,
        delivery_limit: int = 50,
    ) -> None:
        self.engine = engine
        self.adapter = adapter
        self.commands = commands
        self.delivery_limit = delivery_limit

    def process_notifications(self) -> int:
        processed = self.engine.process_due(limit=self.delivery_limit)
        for delivery_id in processed:
            delivery = repository.load_delivery(self.engine.database, delivery_id)
            if delivery is None:
                continue
            if delivery.state is NotificationState.SENT:
                logger.info(
                    "event=discord.delivery.sent delivery_id=%d message_id=%s attempts=%d",
                    delivery_id,
                    delivery.message_id,
                    delivery.attempts,
                )
            else:
                logger.warning(
                    "event=discord.delivery.state delivery_id=%d state=%s attempts=%d",
                    delivery_id,
                    delivery.state.value,
                    delivery.attempts,
                )
        return len(processed)

    def process_commands(self) -> int:
        acknowledged = 0
        for command in self.commands.poll():
            if self.engine.acknowledge(
                command.delivery_id, actor=command.requester_id
            ):
                logger.info(
                    "event=discord.command.ack delivery_id=%d user_id=%s",
                    command.delivery_id,
                    command.requester_id,
                )
                acknowledged += 1
            else:
                logger.warning(
                    "event=discord.command.unknown delivery_id=%d", command.delivery_id
                )
        return acknowledged

    def close(self) -> None:
        self.adapter.close()


__all__ = ["DiscordNotificationBot"]
