"""Job rows and guarded state transitions.

Every transition names the states it may come from, so a late or duplicate event
can never move a job backwards (for example, a second "confirm" on a job that is
already generating).

    DRAFT -> AWAITING_CONFIRM -> QUEUED -> GENERATING -> SENDING -> DELIVERED
                                                      \\-> QC_PENDING (review-before-send) -> SENDING
    DRAFT / AWAITING_CONFIRM -> CANCELLED
    QUEUED / GENERATING / SENDING / QC_PENDING -> FAILED
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, fields
from typing import Any

from jaew_lite.db import now_iso, tx

OPEN_DRAFT_STATES = ("DRAFT", "AWAITING_CONFIRM")
TERMINAL_STATES = ("DELIVERED", "FAILED", "CANCELLED")


@dataclass(frozen=True)
class Job:
    id: int
    shop_id: str
    state: str
    input_media: str
    style: str | None
    mode: str | None
    shop_name: str | None
    menu_name: str | None
    price_text: str | None
    cost: int | None
    output_media: str | None
    caption: str | None
    attempts: int
    error: str | None
    needs_human: int
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Job:
        return cls(**{f.name: row[f.name] for f in fields(cls)})

    @property
    def has_text_fields(self) -> bool:
        return bool(self.shop_name or self.menu_name or self.price_text)

    def confirmed_fields(self) -> dict[str, str]:
        """Only what the shop typed and confirmed. Never anything else."""
        out = {"shop_name": self.shop_name, "menu_name": self.menu_name, "price_text": self.price_text}
        return {k: v for k, v in out.items() if v}


def get_job(conn: sqlite3.Connection, job_id: int) -> Job | None:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return Job.from_row(row) if row else None


def create_draft(conn: sqlite3.Connection, shop_id: str, input_media: str) -> Job:
    with tx(conn):
        row = conn.execute(
            "INSERT INTO jobs (shop_id, state, input_media) VALUES (?, 'DRAFT', ?) RETURNING *",
            (shop_id, input_media),
        ).fetchone()
    return Job.from_row(row)


def open_draft_for_shop(conn: sqlite3.Connection, shop_id: str) -> Job | None:
    row = conn.execute(
        f"SELECT * FROM jobs WHERE shop_id = ? AND state IN {OPEN_DRAFT_STATES} ORDER BY id DESC LIMIT 1",
        (shop_id,),
    ).fetchone()
    return Job.from_row(row) if row else None


def transition(
    conn: sqlite3.Connection,
    job_id: int,
    from_states: Iterable[str],
    to_state: str,
    **updates: Any,
) -> bool:
    """Move a job to `to_state` only if it is currently in one of `from_states`."""
    from_states = tuple(from_states)
    allowed = set(fields_names()) - {"id", "shop_id", "state", "created_at"}
    bad = set(updates) - allowed - {"lease_owner", "lease_until", "confirmed_at", "delivered_at"}
    if bad:
        raise ValueError(f"unknown job fields: {bad}")
    sets = ["state = ?", "updated_at = ?"] + [f"{k} = ?" for k in updates]
    params: list[Any] = [to_state, now_iso(), *updates.values(), job_id, *from_states]
    placeholders = ",".join("?" * len(from_states))
    with tx(conn):
        cur = conn.execute(
            f"UPDATE jobs SET {', '.join(sets)} WHERE id = ? AND state IN ({placeholders})", params
        )
    return cur.rowcount == 1


def update_fields(conn: sqlite3.Connection, job_id: int, in_states: Iterable[str], **updates: Any) -> bool:
    job = get_job(conn, job_id)
    if job is None:
        return False
    return transition(conn, job_id, in_states, job.state, **updates)


def fields_names() -> list[str]:
    return [f.name for f in fields(Job)]


def add_flag(
    conn: sqlite3.Connection,
    kind: str,
    detail: str,
    *,
    job_id: int | None = None,
    shop_id: str | None = None,
    severity: str = "warn",
) -> None:
    with tx(conn):
        conn.execute(
            "INSERT INTO flags (kind, severity, job_id, shop_id, detail) VALUES (?, ?, ?, ?, ?)",
            (kind, severity, job_id, shop_id, detail[:1000]),
        )
