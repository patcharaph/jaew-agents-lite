"""Background workers.

There are deliberately separate loops so a slow AI call never blocks chat replies:

- **chat loop**: claims intake events and runs the bot (fast, no model calls)
- **generation loop**: claims confirmed jobs and runs the AI pipeline (added in a later milestone)

Each loop uses its own SQLite connection. `*_step()` methods process at most one item
and are what the tests call directly.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable

from jaew_lite.bot import BotContext, handle_event
from jaew_lite.config import Settings
from jaew_lite.db import connect, tx
from jaew_lite.media import MediaStore
from jaew_lite.queue import claim_next_event, complete_event, fail_event

log = logging.getLogger("jaew_lite.worker")


class Workers:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.media = MediaStore(settings.media_dir)
        self.worker_id = f"w-{uuid.uuid4().hex[:8]}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ---- single steps (used by tests and by the loops) ----

    def chat_step(self, conn: sqlite3.Connection) -> bool:
        """Process one intake event. Returns False when the queue is empty."""
        event = claim_next_event(conn, self.worker_id, self.settings.lease_seconds)
        if event is None:
            return False
        ctx = BotContext(settings=self.settings, media=self.media)
        try:
            with tx(conn):
                handle_event(conn, event, ctx)
        except Exception as exc:  # keep the loop alive; the event is retried or failed
            log.exception("event %s failed", event.event_id)
            fail_event(conn, event, self.worker_id, f"{type(exc).__name__}: {exc}")
        else:
            complete_event(conn, event, self.worker_id)
        return True

    def drain_chat(self, conn: sqlite3.Connection, limit: int = 100) -> int:
        n = 0
        while n < limit and self.chat_step(conn):
            n += 1
        return n

    # ---- background threads ----

    def start(self) -> None:
        self._threads = [self._spawn("chat-loop", self.chat_step)]

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)

    def _spawn(self, name: str, step: Callable[[sqlite3.Connection], bool]) -> threading.Thread:
        def run() -> None:
            conn = connect(self.settings.database_path)
            try:
                while not self._stop.is_set():
                    try:
                        busy = step(conn)
                    except Exception:
                        log.exception("%s crashed a step", name)
                        busy = False
                    if not busy:
                        self._stop.wait(self.settings.worker_poll_seconds)
            finally:
                conn.close()

        t = threading.Thread(target=run, name=name, daemon=True)
        t.start()
        return t
