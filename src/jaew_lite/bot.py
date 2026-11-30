"""Chat bot: turns one claimed event into replies (and, later, job state changes).

Runs on the chat worker loop. It must stay fast: no model calls happen here.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from jaew_lite.config import Settings
from jaew_lite.media import MediaStore
from jaew_lite.messages import reply_text
from jaew_lite.queue import Event


@dataclass
class BotContext:
    settings: Settings
    media: MediaStore


def handle_event(conn: sqlite3.Connection, event: Event, ctx: BotContext) -> None:
    if event.kind == "image":
        reply_text(conn, event.shop_id, "Photo received. (Milestone 2: acknowledgement only.)")
    elif event.kind == "text":
        reply_text(conn, event.shop_id, f"Got your message: {event.payload.get('text', '')[:200]}")
    else:
        reply_text(conn, event.shop_id, "OK")
