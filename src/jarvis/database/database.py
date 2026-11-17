"""SQLite connection management and schema initialization."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .migrator import current_version, migrate

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class Database:
    """Small wrapper around a single SQLite database file."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        """Open a connection with sensible pragmas for concurrent readers."""
        connection = sqlite3.connect(self.path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection that is always closed afterwards."""
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create the database directory and apply pending migrations."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(
                f"Cannot create database directory {self.path.parent}: {exc}"
            ) from exc
        try:
            with self.connection() as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                migrate(connection, MIGRATIONS_DIR)
        except (OSError, sqlite3.Error) as exc:
            raise RuntimeError(f"Database initialization failed at {self.path}: {exc}") from exc

    def check_health(self) -> bool:
        """Return True when the database exists and has an initialized schema."""
        if not self.path.is_file():
            return False
        try:
            with self.connection() as connection:
                return current_version(connection) >= 1
        except sqlite3.Error:
            return False
