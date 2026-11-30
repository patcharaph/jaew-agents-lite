"""Runtime switches an admin can flip without a restart (stored in `app_meta`).

The env setting is the default; a value saved from the admin page overrides it.
"""

from __future__ import annotations

import sqlite3

from jaew_lite.config import Settings
from jaew_lite.db import tx

REVIEW_BEFORE_SEND = "review_before_send"


def review_before_send(conn: sqlite3.Connection, settings: Settings) -> bool:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (REVIEW_BEFORE_SEND,)).fetchone()
    if row is None:
        return settings.review_before_send
    return row["value"] == "1"


def set_review_before_send(conn: sqlite3.Connection, on: bool) -> None:
    with tx(conn):
        conn.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (REVIEW_BEFORE_SEND, "1" if on else "0"),
        )
