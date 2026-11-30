"""Event intake: the single entry point for the webhook and the mock chat.

An inbound event is enqueued and echoed into the conversation in one transaction, so
a duplicate delivery (same `event_id`) creates neither a second queue row nor a second
chat bubble.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from jaew_lite.db import tx
from jaew_lite.messages import record_inbound
from jaew_lite.queue import enqueue_event


def receive_event(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    shop_id: str,
    kind: str,
    payload: dict[str, Any],
) -> bool:
    """Returns True if accepted, False if it was a duplicate."""
    with tx(conn):
        accepted = enqueue_event(conn, event_id=event_id, shop_id=shop_id, kind=kind, payload=payload)
        if accepted:
            if kind == "text":
                record_inbound(conn, shop_id, "text", {"text": payload.get("text", "")}, event_id)
            elif kind == "image":
                record_inbound(conn, shop_id, "image", {"media": payload["media"]}, event_id)
            elif kind == "postback":
                record_inbound(conn, shop_id, "text", {"text": payload.get("label") or payload.get("action", "")}, event_id)
    return accepted
