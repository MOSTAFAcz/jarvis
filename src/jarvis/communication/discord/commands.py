"""Authorized acknowledgment commands read from the configured Discord channel."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from logging import getLogger

from jarvis.database.database import Database

from .gateway import DiscordGateway, DiscordMessage

logger = getLogger("jarvis.communication.discord.commands")
ACK_PATTERN = re.compile(r"^\s*(?:!ack|/ack)\s+(\d{1,18})\s*$", re.IGNORECASE)
COMMAND_LIMIT = 100
MAX_POLL_PAGES = 20


@dataclass(frozen=True)
class AckCommand:
    message_id: str
    delivery_id: int
    requester_id: str


class DiscordCommandPoller:
    def __init__(
        self,
        gateway: DiscordGateway,
        channel_id: str,
        allowed_user_ids: Iterable[str],
        *,
        cursor: str | None = None,
        database: Database | None = None,
    ) -> None:
        self.gateway = gateway
        self.channel_id = channel_id
        self.allowed_user_ids = frozenset(str(item) for item in allowed_user_ids)
        self.database = database
        self._cursor = cursor if cursor is not None else self._load_cursor()

    @property
    def cursor(self) -> str | None:
        return self._cursor

    def is_authorized(self, user_id: object) -> bool:
        return str(user_id) in self.allowed_user_ids

    def mark_seen(self) -> None:
        messages = self._collect_messages()
        self._advance(messages)

    def poll(self) -> list[AckCommand]:
        messages = self._collect_messages()
        commands: list[AckCommand] = []
        for message in messages:
            if not self.is_authorized(message.author_id):
                logger.warning(
                    "event=discord.command.denied user_id=%s", message.author_id
                )
                continue
            match = ACK_PATTERN.match(message.content)
            if match is None:
                continue
            commands.append(
                AckCommand(
                    message_id=message.id,
                    delivery_id=int(match.group(1)),
                    requester_id=message.author_id,
                )
            )
        self._advance(messages)
        return commands

    def _load_cursor(self) -> str | None:
        if self.database is None:
            return None
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT cursor FROM discord_command_state WHERE channel_id = ?",
                (self.channel_id,),
            ).fetchone()
        return None if row is None else str(row[0])

    def _save_cursor(self, cursor: str) -> None:
        if self.database is None:
            return
        now = datetime.now(UTC).isoformat(timespec="milliseconds")
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO discord_command_state (channel_id, cursor, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(channel_id) DO UPDATE SET "
                "cursor = excluded.cursor, updated_at = excluded.updated_at "
                "WHERE CAST(excluded.cursor AS INTEGER) > "
                "CAST(discord_command_state.cursor AS INTEGER)",
                (self.channel_id, cursor, now),
            )
            connection.commit()

    def _collect_messages(self) -> list[DiscordMessage]:
        cursor = self._cursor
        seen: set[str] = set()
        collected: list[DiscordMessage] = []
        page = self.gateway.list_messages(
            self.channel_id, after=cursor, limit=COMMAND_LIMIT
        )
        page = [item for item in page if cursor is None or int(item.id) > int(cursor)]
        collected.extend(page)
        seen.update(item.id for item in page)
        if len(page) >= COMMAND_LIMIT:
            oldest = min(int(item.id) for item in page)
            for _ in range(1, MAX_POLL_PAGES):
                page = self.gateway.list_messages(
                    self.channel_id, before=str(oldest), limit=COMMAND_LIMIT
                )
                page = [
                    item
                    for item in page
                    if (cursor is None or int(item.id) > int(cursor))
                    and item.id not in seen
                ]
                if not page:
                    break
                collected.extend(page)
                seen.update(item.id for item in page)
                oldest = min(oldest, min(int(item.id) for item in page))
                if len(page) < COMMAND_LIMIT:
                    break
        return sorted(collected, key=lambda item: int(item.id))

    def _advance(self, messages: list[DiscordMessage]) -> None:
        if not messages:
            return
        newest = max(messages, key=lambda item: int(item.id))
        if self._cursor is None or int(newest.id) > int(self._cursor):
            self._cursor = newest.id
            self._save_cursor(newest.id)


__all__ = ["AckCommand", "DiscordCommandPoller"]
