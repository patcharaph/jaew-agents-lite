"""SQLite setup, transactions, and a minimal forward-only migration runner.

Each migration is (version, sql). Versions are applied in order and recorded in
`schema_migrations`, so running `migrate` twice is safe. Later milestones append
to MIGRATIONS.

Connections run in autocommit mode (`isolation_level=None`); writes that must be
atomic go through `tx()`, which uses `BEGIN IMMEDIATE` so concurrent writers
(API thread, chat worker, generation worker) serialize instead of deadlocking.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

Migration = tuple[int, str]

# One timestamp format everywhere (matches the SQL default below) so string comparison
# of timestamps is chronological.
TS_SQL_DEFAULT = "(strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now_iso(offset_seconds: float = 0) -> str:
    return iso(utcnow() + timedelta(seconds=offset_seconds))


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
    (
        2,
        f"""
        -- Durable intake queue. One row per inbound event (webhook or mock chat).
        -- event_id is the idempotency key: re-sending the same event is a no-op.
        CREATE TABLE events (
            id          INTEGER PRIMARY KEY,
            event_id    TEXT NOT NULL UNIQUE,
            shop_id     TEXT NOT NULL,
            kind        TEXT NOT NULL CHECK (kind IN ('text', 'image', 'postback')),
            payload     TEXT NOT NULL DEFAULT '{{}}',
            status      TEXT NOT NULL DEFAULT 'QUEUED'
                        CHECK (status IN ('QUEUED', 'PROCESSING', 'DONE', 'FAILED')),
            attempts    INTEGER NOT NULL DEFAULT 0,
            lease_owner TEXT,
            lease_until TEXT,
            error       TEXT,
            created_at  TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT},
            updated_at  TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );
        CREATE INDEX events_status_idx ON events (status, id);

        -- Conversation as the shop sees it in the mock chat.
        CREATE TABLE messages (
            id         INTEGER PRIMARY KEY,
            shop_id    TEXT NOT NULL,
            direction  TEXT NOT NULL CHECK (direction IN ('in', 'out')),
            kind       TEXT NOT NULL CHECK (kind IN ('text', 'image', 'buttons')),
            body       TEXT NOT NULL,
            event_id   TEXT,
            created_at TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );
        CREATE INDEX messages_shop_idx ON messages (shop_id, id);
        """,
    ),
]


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a connection with settings suitable for an API + workers sharing one file."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def connect_readonly(path: Path | str) -> sqlite3.Connection:
    """Read-only connection: any INSERT/UPDATE/DELETE raises sqlite3.OperationalError."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA query_only = ON")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Write transaction. Re-entrant: if a transaction is already open, join it."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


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
        f"""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        )
        """
    )
    current = schema_version(conn)
    for version, sql in sorted(migrations, key=lambda m: m[0]):
        if version <= current:
            continue
        try:
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{sql}\n"
                f"INSERT INTO schema_migrations (version) VALUES ({int(version)});\nCOMMIT;"
            )
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = version
    return current


def init_db(path: Path | str) -> int:
    """Create the database file if needed and bring it to the latest schema."""
    conn = connect(path)
    try:
        return migrate(conn)
    finally:
        conn.close()
