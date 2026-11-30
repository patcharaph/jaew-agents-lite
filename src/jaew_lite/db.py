"""SQLite setup and a minimal forward-only migration runner.

Each migration is (version, sql). Versions are applied in order and recorded in
`schema_migrations`, so running `migrate` twice is safe. Later milestones append
to MIGRATIONS (events, jobs, credit ledger, approval queue, activity log).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path

Migration = tuple[int, str]

MIGRATIONS: list[Migration] = [
    (
        1,
        """
        CREATE TABLE app_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        INSERT INTO app_meta (key, value) VALUES ('created_by', 'jaew-agents-lite');
        """,
    ),
]


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a connection with settings suitable for an API + worker sharing one file."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS) -> int:
    """Apply pending migrations. Returns the resulting schema version."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )
    conn.commit()
    current = schema_version(conn)
    for version, sql in sorted(migrations, key=lambda m: m[0]):
        if version <= current:
            continue
        # executescript commits implicitly; wrap so a failed migration leaves no partial state.
        conn.executescript(
            f"BEGIN;\n{sql}\nINSERT INTO schema_migrations (version) VALUES ({int(version)});\nCOMMIT;"
        )
        current = version
    return current


def init_db(path: Path | str) -> int:
    """Create the database file if needed and bring it to the latest schema."""
    conn = connect(path)
    try:
        return migrate(conn)
    finally:
        conn.close()
