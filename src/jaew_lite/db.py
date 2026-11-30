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
    (
        3,
        f"""
        -- One job = one photo. Confirmed text fields are stored exactly as the shop typed them.
        CREATE TABLE jobs (
            id            INTEGER PRIMARY KEY,
            shop_id       TEXT NOT NULL,
            state         TEXT NOT NULL CHECK (state IN (
                              'DRAFT', 'AWAITING_CONFIRM', 'QUEUED', 'GENERATING', 'SENDING',
                              'QC_PENDING', 'DELIVERED', 'FAILED', 'CANCELLED')),
            input_media   TEXT NOT NULL,
            style         TEXT,
            mode          TEXT CHECK (mode IN ('image_only', 'add_text')),
            shop_name     TEXT,
            menu_name     TEXT,
            price_text    TEXT,
            cost          INTEGER,
            output_media  TEXT,
            caption       TEXT,
            attempts      INTEGER NOT NULL DEFAULT 0,
            lease_owner   TEXT,
            lease_until   TEXT,
            error         TEXT,
            needs_human   INTEGER NOT NULL DEFAULT 0,
            confirmed_at  TEXT,
            delivered_at  TEXT,
            created_at    TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT},
            updated_at    TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );
        CREATE INDEX jobs_state_idx ON jobs (state, id);
        CREATE INDEX jobs_shop_idx ON jobs (shop_id, id);

        -- Append-only credit ledger. Balances are always derived, never stored.
        CREATE TABLE credit_ledger (
            id              INTEGER PRIMARY KEY,
            shop_id         TEXT NOT NULL,
            entry_type      TEXT NOT NULL CHECK (entry_type IN ('GRANT', 'RESERVE', 'CONSUME', 'RELEASE')),
            amount          INTEGER NOT NULL CHECK (amount > 0),
            job_id          INTEGER REFERENCES jobs (id),
            idempotency_key TEXT NOT NULL UNIQUE,
            reason          TEXT,
            actor           TEXT NOT NULL,
            created_at      TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );
        CREATE INDEX credit_ledger_shop_idx ON credit_ledger (shop_id);
        CREATE INDEX credit_ledger_job_idx ON credit_ledger (job_id);
        CREATE TRIGGER credit_ledger_no_update BEFORE UPDATE ON credit_ledger
        BEGIN SELECT RAISE(ABORT, 'credit_ledger is append-only'); END;
        CREATE TRIGGER credit_ledger_no_delete BEFORE DELETE ON credit_ledger
        BEGIN SELECT RAISE(ABORT, 'credit_ledger is append-only'); END;

        -- Things a human (and the Monitor / Ops agents) should look at.
        CREATE TABLE flags (
            id          INTEGER PRIMARY KEY,
            kind        TEXT NOT NULL,
            severity    TEXT NOT NULL DEFAULT 'warn' CHECK (severity IN ('info', 'warn', 'error')),
            job_id      INTEGER REFERENCES jobs (id),
            shop_id     TEXT,
            detail      TEXT NOT NULL,
            created_at  TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT},
            resolved_at TEXT
        );
        """,
    ),
    (
        4,
        f"""
        -- Layer 2 approval gate. Every outbound action an agent wants is a row here first.
        CREATE TABLE approvals (
            id              INTEGER PRIMARY KEY,
            kind            TEXT NOT NULL CHECK (kind IN ('status_report', 'social_post', 'github_issue')),
            agent           TEXT NOT NULL,
            title           TEXT NOT NULL,
            body            TEXT NOT NULL,
            payload         TEXT NOT NULL DEFAULT '{{}}',
            dedupe_key      TEXT UNIQUE,
            status          TEXT NOT NULL DEFAULT 'PENDING'
                            CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'SENT', 'SEND_FAILED')),
            decided_by      TEXT,
            decision_reason TEXT,
            decided_at      TEXT,
            sent_at         TEXT,
            send_result     TEXT,
            created_at      TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT},
            updated_at      TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );
        CREATE INDEX approvals_status_idx ON approvals (status, id);

        -- What actually left the system (mock channels in this demo). One row per approval, at most.
        CREATE TABLE outbox (
            id          INTEGER PRIMARY KEY,
            approval_id INTEGER NOT NULL UNIQUE REFERENCES approvals (id),
            channel     TEXT NOT NULL,
            title       TEXT NOT NULL,
            body        TEXT NOT NULL,
            created_at  TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT}
        );

        -- Who did what. Never contains secrets (values pass through redact()).
        CREATE TABLE activity_log (
            id             INTEGER PRIMARY KEY,
            ts             TEXT NOT NULL DEFAULT {TS_SQL_DEFAULT},
            agent          TEXT NOT NULL,
            action         TEXT NOT NULL,
            inputs_summary TEXT NOT NULL DEFAULT '',
            result         TEXT NOT NULL CHECK (result IN ('drafted', 'approved', 'rejected', 'error', 'skipped')),
            detail         TEXT NOT NULL DEFAULT '',
            approval_id    INTEGER REFERENCES approvals (id)
        );
        CREATE INDEX activity_log_ts_idx ON activity_log (id DESC);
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
