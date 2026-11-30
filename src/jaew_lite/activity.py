"""Activity log: timestamp, agent, action, inputs summary, result. No secrets."""

from __future__ import annotations

import sqlite3

from jaew_lite.db import tx
from jaew_lite.redact import redact

RESULTS = ("drafted", "approved", "rejected", "error", "skipped")


def log_activity(
    conn: sqlite3.Connection,
    agent: str,
    action: str,
    result: str,
    *,
    inputs: str = "",
    detail: str = "",
    approval_id: int | None = None,
) -> None:
    if result not in RESULTS:
        raise ValueError(f"unknown result {result!r}")
    with tx(conn):
        conn.execute(
            "INSERT INTO activity_log (agent, action, inputs_summary, result, detail, approval_id) VALUES (?, ?, ?, ?, ?, ?)",
            (agent, action, redact(inputs, 500), result, redact(detail, 1000), approval_id),
        )


def recent_activity(conn: sqlite3.Connection, limit: int = 200, agent: str | None = None) -> list[sqlite3.Row]:
    if agent:
        return conn.execute(
            "SELECT * FROM activity_log WHERE agent = ? ORDER BY id DESC LIMIT ?", (agent, limit)
        ).fetchall()
    return conn.execute("SELECT * FROM activity_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
