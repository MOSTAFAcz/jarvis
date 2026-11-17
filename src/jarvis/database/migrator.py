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
    """Apply pending migration files and return the resulting version."""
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
        connection.execute("BEGIN")
        try:
            for statement in statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {target}")
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        version = target
    return version
