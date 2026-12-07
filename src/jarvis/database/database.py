"""SQLite connection management and schema initialization."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .migrator import current_version, migrate

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

# Switching a brand-new database into WAL mode needs a brief exclusive lock that
# SQLite returns as ``database is locked`` without honouring ``busy_timeout``.
# Concurrent first-run initializers therefore retry the switch for a short window
# instead of failing to bring a service up.
_WAL_RETRY_SECONDS = 10.0
_WAL_RETRY_INTERVAL_SECONDS = 0.05


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _ensure_wal_mode(connection: sqlite3.Connection) -> None:
    """Put the database into WAL mode, tolerating transient locks on first run."""
    mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    if mode in {"wal", "memory"}:
        # ``memory`` (in-memory DB) cannot use WAL; keep previous behaviour.
        return
    deadline = time.monotonic() + _WAL_RETRY_SECONDS
    while True:
        try:
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.OperationalError as exc:
            if not _is_lock_error(exc) or time.monotonic() >= deadline:
                raise
        else:
            if str(mode).lower() == "wal":
                return
            if time.monotonic() >= deadline:
                raise sqlite3.OperationalError("could not enable WAL journal mode")
        time.sleep(_WAL_RETRY_INTERVAL_SECONDS)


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
                _ensure_wal_mode(connection)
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
