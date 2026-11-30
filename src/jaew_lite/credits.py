"""Append-only credit ledger: GRANT, RESERVE, CONSUME, RELEASE.

Nothing here ever updates a balance in place, and the database enforces that with
triggers. Balances are derived from the rows:

    available = GRANT - RESERVE + RELEASE
    held      = RESERVE - CONSUME - RELEASE

A job's credits move as RESERVE (on confirm), then CONSUME (on delivery) *or* RELEASE
(on failure or cancel), never both. Each entry has an idempotency key, so a retried
or double-tapped request cannot write the same entry twice. Every check-then-write
runs inside one `BEGIN IMMEDIATE` transaction, so two concurrent confirms cannot
both pass the balance check.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from jaew_lite.db import tx
from jaew_lite.pricing import DEMO_TRIAL_GRANT


class InsufficientCredits(Exception):
    def __init__(self, available: int, needed: int) -> None:
        super().__init__(f"available {available}, needed {needed}")
        self.available = available
        self.needed = needed


@dataclass(frozen=True)
class Balance:
    available: int
    held: int


def balance(conn: sqlite3.Connection, shop_id: str) -> Balance:
    row = conn.execute(
        """
        SELECT
          COALESCE(SUM(CASE entry_type WHEN 'GRANT' THEN amount WHEN 'RESERVE' THEN -amount
                                       WHEN 'RELEASE' THEN amount ELSE 0 END), 0) AS available,
          COALESCE(SUM(CASE entry_type WHEN 'RESERVE' THEN amount WHEN 'CONSUME' THEN -amount
                                       WHEN 'RELEASE' THEN -amount ELSE 0 END), 0) AS held
        FROM credit_ledger WHERE shop_id = ?
        """,
        (shop_id,),
    ).fetchone()
    return Balance(available=row["available"], held=row["held"])


def held_for_job(conn: sqlite3.Connection, job_id: int) -> int:
    return conn.execute(
        """
        SELECT COALESCE(SUM(CASE entry_type WHEN 'RESERVE' THEN amount
                                            WHEN 'CONSUME' THEN -amount
                                            WHEN 'RELEASE' THEN -amount ELSE 0 END), 0)
        FROM credit_ledger WHERE job_id = ?
        """,
        (job_id,),
    ).fetchone()[0]


def _append(
    conn: sqlite3.Connection,
    *,
    shop_id: str,
    entry_type: str,
    amount: int,
    key: str,
    actor: str,
    job_id: int | None = None,
    reason: str | None = None,
) -> bool:
    cur = conn.execute(
        """
        INSERT INTO credit_ledger (shop_id, entry_type, amount, job_id, idempotency_key, reason, actor)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (idempotency_key) DO NOTHING
        """,
        (shop_id, entry_type, amount, job_id, key, reason, actor),
    )
    return cur.rowcount == 1


def grant(
    conn: sqlite3.Connection, shop_id: str, amount: int, *, key: str, reason: str, actor: str
) -> bool:
    """Add credits. A non-empty reason is required. Returns False if the key was already used."""
    if amount <= 0:
        raise ValueError("grant amount must be positive")
    if not reason or not reason.strip():
        raise ValueError("a grant needs a reason")
    with tx(conn):
        return _append(conn, shop_id=shop_id, entry_type="GRANT", amount=amount, key=key, reason=reason.strip(), actor=actor)


def ensure_trial(conn: sqlite3.Connection, shop_id: str) -> bool:
    """Grant the demo trial once per shop. Returns True if it was granted now."""
    return grant(
        conn, shop_id, DEMO_TRIAL_GRANT, key=f"trial:{shop_id}", reason="demo trial grant on first use", actor="system"
    )


def reserve(conn: sqlite3.Connection, shop_id: str, job_id: int, amount: int) -> bool:
    """Hold credits for a job. Returns False if this job already has a reservation.

    Raises InsufficientCredits if the shop can't cover it.
    """
    key = f"job:{job_id}:reserve"
    with tx(conn):
        if conn.execute("SELECT 1 FROM credit_ledger WHERE idempotency_key = ?", (key,)).fetchone():
            return False
        bal = balance(conn, shop_id)
        if bal.available < amount:
            raise InsufficientCredits(bal.available, amount)
        return _append(conn, shop_id=shop_id, entry_type="RESERVE", amount=amount, key=key, job_id=job_id, actor="system")


def consume(conn: sqlite3.Connection, shop_id: str, job_id: int) -> bool:
    """Capture a job's held credits after successful delivery. Idempotent."""
    return _settle(conn, shop_id, job_id, "CONSUME", "delivered")


def release(conn: sqlite3.Connection, shop_id: str, job_id: int, reason: str) -> bool:
    """Return a job's held credits to the shop (failure / cancel). Idempotent."""
    return _settle(conn, shop_id, job_id, "RELEASE", reason)


def _settle(conn: sqlite3.Connection, shop_id: str, job_id: int, entry_type: str, reason: str) -> bool:
    with tx(conn):
        held = held_for_job(conn, job_id)
        if held <= 0:
            return False  # nothing held: never reserved, or already consumed/released
        return _append(
            conn,
            shop_id=shop_id,
            entry_type=entry_type,
            amount=held,
            key=f"job:{job_id}:{entry_type.lower()}",
            job_id=job_id,
            reason=reason,
            actor="system",
        )


def ledger_for(conn: sqlite3.Connection, *, shop_id: str | None = None, job_id: int | None = None) -> list[sqlite3.Row]:
    if job_id is not None:
        return conn.execute("SELECT * FROM credit_ledger WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
    return conn.execute("SELECT * FROM credit_ledger WHERE shop_id = ? ORDER BY id", (shop_id,)).fetchall()
