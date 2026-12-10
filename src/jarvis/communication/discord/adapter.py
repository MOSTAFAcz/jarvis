"""Discord implementation of the Notification Core delivery adapter."""

from __future__ import annotations

import re

from jarvis.core.redaction import redact_text
from jarvis.notifications import (
    Delivery,
    Notification,
    NotificationDeliveryError,
    NotificationReconciliationError,
)

from .gateway import DiscordApiError, DiscordGateway

MESSAGE_LIMIT = 2000
RECONCILE_LIMIT = 100
_PRIORITY_LABELS = {"P1": "P1 CRITICAL", "P2": "P2 WARNING", "P3": "P3 INFO"}
_RECONCILE_FOOTER = re.compile(r"^`source=[^`]* delivery=(\d+)`$")


def format_message(notification: Notification, delivery: Delivery) -> str:
    priority = notification.priority.value
    label = _PRIORITY_LABELS.get(priority, priority)
    title = redact_text(notification.title)[:200]
    source = redact_text(notification.source)[:64]
    message = redact_text(notification.message)
    header = f"**[{label}]** {title}"
    footer = f"`source={source} delivery={delivery.id or 0}`"
    available = MESSAGE_LIMIT - len(header) - len(footer) - 2
    if available <= 0:
        return f"{header}\n{footer}"[:MESSAGE_LIMIT]
    return f"{header}\n{message[:available]}\n{footer}"


class DiscordNotificationAdapter:
    name = "discord"

    def __init__(
        self,
        gateway: DiscordGateway,
        channel_id: str,
        *,
        bot_user_id: str | None = None,
    ) -> None:
        self.gateway = gateway
        self.channel_id = channel_id
        normalized_bot_id = str(bot_user_id).strip() if bot_user_id is not None else ""
        self.bot_user_id = normalized_bot_id or None

    def send(self, notification: Notification, delivery: Delivery) -> str | None:
        content = format_message(notification, delivery)
        try:
            message_id = self.gateway.send_message(self.channel_id, content)
        except DiscordApiError as exc:
            raise NotificationDeliveryError(
                str(exc),
                retryable=exc.retryable,
                retry_after=exc.retry_after,
            ) from exc
        except Exception as exc:
            raise NotificationDeliveryError(
                f"unexpected {type(exc).__name__} in discord gateway",
                retryable=True,
            ) from exc
        return message_id

    def find_message_id(self, notification: Notification, delivery: Delivery) -> str | None:
        if delivery.id is None or self.bot_user_id is None:
            return None
        try:
            messages = self.gateway.list_messages(
                self.channel_id, after=None, limit=RECONCILE_LIMIT
            )
        except DiscordApiError as exc:
            raise NotificationReconciliationError(
                str(exc), retryable=exc.retryable, retry_after=exc.retry_after
            ) from exc
        except Exception as exc:
            raise NotificationReconciliationError(
                f"unexpected {type(exc).__name__} in discord history"
            ) from exc
        for message in messages:
            if message.author_id != self.bot_user_id:
                continue
            for line in message.content.splitlines():
                match = _RECONCILE_FOOTER.match(line.strip())
                if match is not None and match.group(1) == str(delivery.id):
                    return message.id
        return None

    def close(self) -> None:
        self.gateway.close()


__all__ = ["DiscordNotificationAdapter", "format_message"]
