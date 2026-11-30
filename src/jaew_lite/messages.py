"""Chat messages shown in the mock chat (stand-in for LINE push/reply)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from jaew_lite.db import tx


@dataclass(frozen=True)
class Button:
    label: str
    action: str
    job_id: int | None = None
    value: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "action": self.action, "job_id": self.job_id, "value": self.value}


def record_inbound(
    conn: sqlite3.Connection, shop_id: str, kind: str, body: dict[str, Any], event_id: str
) -> None:
    _insert(conn, shop_id, "in", kind, body, event_id)


def reply_text(conn: sqlite3.Connection, shop_id: str, text: str) -> None:
    _insert(conn, shop_id, "out", "text", {"text": text})


def reply_buttons(conn: sqlite3.Connection, shop_id: str, text: str, buttons: list[Button]) -> None:
    _insert(conn, shop_id, "out", "buttons", {"text": text, "buttons": [b.to_dict() for b in buttons]})


def reply_image(conn: sqlite3.Connection, shop_id: str, media: str, caption: str | None) -> None:
    _insert(conn, shop_id, "out", "image", {"media": media, "text": caption})


def list_messages(conn: sqlite3.Connection, shop_id: str, after_id: int = 0) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, direction, kind, body, created_at FROM messages WHERE shop_id = ? AND id > ? ORDER BY id",
        (shop_id, after_id),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "direction": r["direction"],
            "kind": r["kind"],
            "created_at": r["created_at"],
            **json.loads(r["body"]),
        }
        for r in rows
    ]


def _insert(
    conn: sqlite3.Connection,
    shop_id: str,
    direction: str,
    kind: str,
    body: dict[str, Any],
    event_id: str | None = None,
) -> None:
    with tx(conn):
        conn.execute(
            "INSERT INTO messages (shop_id, direction, kind, body, event_id) VALUES (?, ?, ?, ?, ?)",
            (shop_id, direction, kind, json.dumps(body, ensure_ascii=False), event_id),
        )
