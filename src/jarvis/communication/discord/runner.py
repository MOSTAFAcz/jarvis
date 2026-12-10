"""Standalone process entry point for the Discord text bot."""

from __future__ import annotations

import math
import signal
import threading
import time
from logging import getLogger

from jarvis.core.config import Settings
from jarvis.core.logging import configure_logging
from jarvis.database.database import Database
from jarvis.notifications import NotificationEngine, NotificationPolicy

from .adapter import DiscordNotificationAdapter
from .bot import DiscordNotificationBot
from .commands import DiscordCommandPoller
from .config import load_discord_bot_settings
from .gateway import DiscordApiError, HttpDiscordGateway

logger = getLogger("jarvis.communication.discord.runner")
MAX_COMMAND_BACKOFF_SECONDS = 24 * 60 * 60


class DiscordBotRunner:
    def __init__(
        self,
        bot: DiscordNotificationBot,
        *,
        poll_seconds: float,
        command_poll_seconds: float,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.bot = bot
        self.poll_seconds = poll_seconds
        self.command_poll_seconds = command_poll_seconds
        self.stop_event = stop_event or threading.Event()

    def request_stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        logger.info("event=discord.bot.started")
        next_command_poll = time.monotonic()
        try:
            while not self.stop_event.is_set():
                try:
                    self.bot.process_notifications()
                except Exception:
                    logger.exception("event=discord.bot.delivery_error")
                if time.monotonic() >= next_command_poll:
                    try:
                        self.bot.process_commands()
                    except DiscordApiError as exc:
                        delay = exc.retry_after
                        if delay is None or not math.isfinite(delay) or delay <= 0:
                            delay = self.command_poll_seconds
                        delay = min(delay, MAX_COMMAND_BACKOFF_SECONDS)
                        next_command_poll = time.monotonic() + max(
                            self.command_poll_seconds, delay
                        )
                        logger.warning(
                            "event=discord.bot.command_rate_limited retry_after=%s",
                            delay,
                        )
                    except Exception:
                        logger.exception("event=discord.bot.command_error")
                        next_command_poll = (
                            time.monotonic() + self.command_poll_seconds
                        )
                    else:
                        next_command_poll = (
                            time.monotonic() + self.command_poll_seconds
                        )
                self.stop_event.wait(self.poll_seconds)
        finally:
            self.bot.close()
            logger.info("event=discord.bot.stopped")


def main() -> None:
    settings = load_discord_bot_settings()
    configure_logging(Settings(log_level=settings.log_level))
    try:
        database = Database(settings.db_path)
        database.initialize()
        gateway = HttpDiscordGateway(
            settings.require_token(),
            api_base_url=settings.api_base_url,
            timeout_seconds=settings.request_timeout_seconds,
        )
        adapter = DiscordNotificationAdapter(
            gateway,
            settings.channel_id,
            bot_user_id=settings.bot_user_id or None,
        )
        engine = NotificationEngine(
            database,
            adapters=[adapter],
            policy=NotificationPolicy(
                max_attempts=settings.max_attempts,
                retry_base_seconds=settings.retry_base_seconds,
                retry_max_seconds=settings.retry_max_seconds,
            ),
        )
        commands = DiscordCommandPoller(
            gateway,
            settings.channel_id,
            settings.allowed_user_ids,
            database=database,
        )
        try:
            commands.mark_seen()
        except Exception as exc:
            logger.warning(
                "event=discord.bot.cursor_init_error error=%s", type(exc).__name__
            )
        bot = DiscordNotificationBot(engine, adapter, commands)
        runner = DiscordBotRunner(
            bot,
            poll_seconds=settings.poll_seconds,
            command_poll_seconds=settings.command_poll_seconds,
        )
    except Exception as exc:
        logger.error("event=discord.bot.fatal error=%s", type(exc).__name__)
        raise SystemExit(1) from None

    def handle_signal(signum: int, frame: object) -> None:
        runner.request_stop()

    for target in (signal.SIGTERM, signal.SIGINT):
        signal.signal(target, handle_signal)
    runner.run()


if __name__ == "__main__":
    main()


__all__ = ["DiscordBotRunner", "main"]
