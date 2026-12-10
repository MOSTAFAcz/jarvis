"""Versioned SQL migrations for the SQLite database."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_MIGRATION_NAME = re.compile(r"^(\d+)_.*\.sql$")


def current_version(connection: sqlite3.Connection) -> int:
    """Return the schema version stored in the database header."""
    row = connection.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def _statements(sql: str) -> list[str]:
    statements: list[str] = []
    pending = ""
    for line in sql.splitlines(keepends=True):
        stripped = line.lstrip()
        if not pending and (not stripped or stripped.startswith("--")):
            continue
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ""
    if pending.strip():
        statements.append(pending.strip())
    return statements


def migrate(connection: sqlite3.Connection, migrations_dir: Path) -> int:
    """Apply pending migration files and return the resulting version.

    Each pending migration runs in its own transaction, but the write lock is
    taken with ``BEGIN IMMEDIATE`` *before* the version is re-read. That makes
    concurrent initializers (e.g. the API and Discord services starting at once)
    serialize on SQLite's own lock: the winner applies a migration exactly once,
    and every waiter observes the updated ``PRAGMA user_version`` and skips it.
    ``busy_timeout`` governs how long a waiter blocks. A failed migration rolls
    back its own transaction while previously committed migrations stay applied.
    """
    migrations: list[tuple[int, Path]] = []
    for file in migrations_dir.glob("*.sql"):
        match = _MIGRATION_NAME.match(file.name)
        if match:
            migrations.append((int(match.group(1)), file))

    version = current_version(connection)
    for target, path in sorted(migrations):
        if target <= version:
            continue
        statements = _statements(path.read_text(encoding="utf-8"))
        connection.execute("BEGIN IMMEDIATE")
        try:
            # Re-read under the exclusive write lock: another process may have
            # advanced the schema while we were waiting to acquire it.
            version = current_version(connection)
            if target <= version:
                connection.commit()
                continue
            for statement in statements:
                try:
                    connection.execute(statement)
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    upper = statement.lstrip().upper()
                    if "duplicate column name" in msg and upper.startswith("ALTER TABLE"):
                        # idempotent retry safety for additive column migrations
                        pass
                    else:
                        raise
            connection.execute(f"PRAGMA user_version = {target}")
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        version = target
    return version
