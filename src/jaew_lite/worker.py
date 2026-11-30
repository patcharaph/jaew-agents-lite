"""Background workers.

There are deliberately separate loops so a slow AI call never blocks chat replies:

- **chat loop**: claims intake events and runs the bot (fast, no model calls)
- **generation loop**: claims confirmed (QUEUED) jobs and runs the AI pipeline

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
from jaew_lite.pipeline import MAX_EDIT_ATTEMPTS, claim_next_job, fail_job, reap_stale_jobs, run_job
from jaew_lite.providers import Providers, build_providers
from jaew_lite.queue import claim_next_event, complete_event, fail_event

log = logging.getLogger("jaew_lite.worker")


class Workers:
    def __init__(self, settings: Settings, providers: Providers | None = None) -> None:
        self.settings = settings
        self.media = MediaStore(settings.media_dir)
        self.providers = providers or build_providers(settings)
        # A job lease must outlive the slowest allowed model call (plus the one retry).
        self.job_lease_seconds = max(
            settings.lease_seconds, settings.openrouter_timeout_seconds * MAX_EDIT_ATTEMPTS + 60
        )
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

    def generation_step(self, conn: sqlite3.Connection) -> bool:
        """Run one confirmed job through the pipeline. Returns False when nothing is queued."""
        reap_stale_jobs(conn)
        job = claim_next_job(conn, self.worker_id, self.job_lease_seconds)
        if job is None:
            return False
        try:
            run_job(conn, job, self.providers, self.media, self.settings)
        except Exception as exc:  # unexpected bug: never leave credits held
            log.exception("job %s crashed", job.id)
            fail_job(conn, job, f"internal error: {type(exc).__name__}", needs_human=True, flag_kind="internal_error")
        return True

    def drain_generation(self, conn: sqlite3.Connection, limit: int = 100) -> int:
        n = 0
        while n < limit and self.generation_step(conn):
            n += 1
        return n

    # ---- background threads ----

    def start(self) -> None:
        self._threads = [
            self._spawn("chat-loop", self.chat_step),
            self._spawn("generation-loop", self.generation_step),
        ]
        if self.settings.agents_interval_seconds > 0:
            self._threads.append(threading.Thread(target=self._agents_loop, name="agents-loop", daemon=True))
            self._threads[-1].start()

    def _agents_loop(self) -> None:
        from jaew_lite.agents import run_agents  # agents only draft; nothing is sent from here

        while not self._stop.wait(self.settings.agents_interval_seconds):
            try:
                run_agents(self.settings)
            except Exception:
                log.exception("agents run failed")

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
