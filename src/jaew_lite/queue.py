"""Durable event queue on SQLite.

`enqueue_event` is idempotent on `event_id`. `claim_next_event` takes a time-limited
lease in a single UPDATE ... RETURNING statement, which is SQLite's equivalent of
`SELECT ... FOR UPDATE SKIP LOCKED`: SQLite has one writer at a time, so two workers
can never claim the same row, and an expired lease (crashed worker) is reclaimable.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any

from jaew_lite.db import now_iso, tx

MAX_EVENT_ATTEMPTS = 3


@dataclass(frozen=True)
class Event:
    id: int
    event_id: str
    shop_id: str
    kind: str
    payload: dict[str, Any]
    attempts: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Event:
        return cls(
            id=row["id"],
            event_id=row["event_id"],
            shop_id=row["shop_id"],
            kind=row["kind"],
            payload=json.loads(row["payload"]),
            attempts=row["attempts"],
        )


def new_event_id() -> str:
    return uuid.uuid4().hex


def enqueue_event(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    shop_id: str,
    kind: str,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Insert an event. Returns False if this event_id was already received (duplicate)."""
    with tx(conn):
        cur = conn.execute(
            """
            INSERT INTO events (event_id, shop_id, kind, payload)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (event_id) DO NOTHING
            """,
            (event_id, shop_id, kind, json.dumps(payload or {}, ensure_ascii=False)),
        )
        return cur.rowcount == 1


def claim_next_event(conn: sqlite3.Connection, worker_id: str, lease_seconds: float) -> Event | None:
    now = now_iso()
    with tx(conn):
        row = conn.execute(
            """
            UPDATE events
               SET status = 'PROCESSING', lease_owner = ?, lease_until = ?,
                   attempts = attempts + 1, updated_at = ?
             WHERE id = (
                   SELECT id FROM events
                    WHERE status = 'QUEUED'
                       OR (status = 'PROCESSING' AND lease_until < ?)
                    ORDER BY id
                    LIMIT 1)
            RETURNING *
            """,
            (worker_id, now_iso(lease_seconds), now, now),
        ).fetchone()
    return Event.from_row(row) if row else None


def complete_event(conn: sqlite3.Connection, event: Event, worker_id: str) -> None:
    with tx(conn):
        conn.execute(
            """
            UPDATE events SET status = 'DONE', lease_owner = NULL, lease_until = NULL, updated_at = ?
             WHERE id = ? AND lease_owner = ?
            """,
            (now_iso(), event.id, worker_id),
        )


def fail_event(conn: sqlite3.Connection, event: Event, worker_id: str, error: str) -> None:
    """Return the event to the queue, or mark it FAILED after MAX_EVENT_ATTEMPTS."""
    status = "FAILED" if event.attempts >= MAX_EVENT_ATTEMPTS else "QUEUED"
    with tx(conn):
        conn.execute(
            """
            UPDATE events SET status = ?, lease_owner = NULL, lease_until = NULL,
                              error = ?, updated_at = ?
             WHERE id = ? AND lease_owner = ?
            """,
            (status, error[:500], now_iso(), event.id, worker_id),
        )
