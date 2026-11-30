"""Layer 1 generation pipeline: one confirmed job, one edited photo.

    claim QUEUED job (lease) -> GENERATING
      -> AI edit (one retry on a *known* failure; an *uncertain* outcome is never retried)
      -> post-process to 4:5 + optional text band from confirmed fields -> auto-check
      -> caption (best effort, confirmed fields only)
      -> review-before-send ? QC_PENDING : deliver (SENDING -> DELIVERED + CONSUME credits)
    any failure -> FAILED, RELEASE credits, tell the shop, write a flag

No database transaction is held open while a model call runs.
"""

from __future__ import annotations

import logging
import sqlite3

from jaew_lite import credits
from jaew_lite.config import Settings
from jaew_lite.db import now_iso, tx
from jaew_lite.images import OutputCheckError, auto_check, postprocess
from jaew_lite.jobs import Job, add_flag, get_job, transition
from jaew_lite.media import MediaStore
from jaew_lite.messages import reply_image, reply_text
from jaew_lite.pricing import STYLES
from jaew_lite.providers import ProviderError, Providers, UncertainOutcome, caption_is_grounded
from jaew_lite.runtime import review_before_send

log = logging.getLogger("jaew_lite.pipeline")

MAX_EDIT_ATTEMPTS = 2  # first try + at most one retry on a known, retryable failure


def claim_next_job(conn: sqlite3.Connection, worker_id: str, lease_seconds: float) -> Job | None:
    with tx(conn):
        row = conn.execute(
            """
            UPDATE jobs SET state = 'GENERATING', lease_owner = ?, lease_until = ?, updated_at = ?
             WHERE id = (SELECT id FROM jobs WHERE state = 'QUEUED' ORDER BY id LIMIT 1)
            RETURNING *
            """,
            (worker_id, now_iso(lease_seconds), now_iso()),
        ).fetchone()
    return Job.from_row(row) if row else None


def reap_stale_jobs(conn: sqlite3.Connection) -> int:
    """A GENERATING job whose lease expired means a worker died mid-call.

    We can't know whether the model call completed, so this is an uncertain outcome:
    fail it for a human instead of re-running it.
    """
    rows = conn.execute(
        "SELECT * FROM jobs WHERE state = 'GENERATING' AND lease_until < ?", (now_iso(),)
    ).fetchall()
    for row in rows:
        fail_job(
            conn,
            Job.from_row(row),
            "worker lease expired during generation (outcome unknown)",
            needs_human=True,
            flag_kind="stale_lease",
        )
    return len(rows)


def run_job(conn: sqlite3.Connection, job: Job, providers: Providers, media: MediaStore, settings: Settings) -> None:
    style = STYLES[job.style or ""]
    source = media.read(job.input_media)

    # 1. AI edit through the provider interface.
    edited: bytes | None = None
    for attempt in range(1, MAX_EDIT_ATTEMPTS + 1):
        _bump_attempts(conn, job.id)
        try:
            edited = providers.image.edit(source, style)
            break
        except UncertainOutcome as exc:
            fail_job(conn, job, f"uncertain AI outcome, not retried: {exc}", needs_human=True, flag_kind="uncertain_outcome")
            return
        except ProviderError as exc:
            if exc.retryable and attempt < MAX_EDIT_ATTEMPTS:
                log.info("job %s: known provider failure, retrying once: %s", job.id, exc)
                continue
            fail_job(conn, job, f"AI edit failed after {attempt} attempt(s): {exc}", flag_kind="provider_error")
            return
    assert edited is not None

    # 2. Post-process + auto-check (confirmed fields only for the text band).
    fields = job.confirmed_fields() if job.mode == "add_text" else {}
    try:
        output = postprocess(edited, fields or None, settings.font_path)
        auto_check(output)
    except (OutputCheckError, OSError, ValueError) as exc:
        fail_job(conn, job, f"output auto-check failed: {exc}", flag_kind="qc_failed")
        return

    # 3. Caption: best effort, confirmed fields only. Never blocks delivery.
    caption = _caption(providers, job, style)

    out_key = media.save("outputs", output, "jpg")
    if review_before_send(conn, settings):
        with tx(conn):
            if transition(conn, job.id, ["GENERATING"], "QC_PENDING", output_media=out_key, caption=caption,
                          lease_owner=None, lease_until=None):
                reply_text(conn, job.shop_id, "Your photo is ready and is getting a quick check before we send it.")
        return
    with tx(conn):
        transition(conn, job.id, ["GENERATING"], "GENERATING", output_media=out_key, caption=caption)
        deliver(conn, job.id)


def deliver(conn: sqlite3.Connection, job_id: int) -> bool:
    """Send the result to the shop and capture credits, atomically."""
    with tx(conn):
        job = get_job(conn, job_id)
        if job is None or not job.output_media:
            return False
        if not transition(conn, job.id, ["GENERATING", "QC_PENDING"], "SENDING"):
            return False
        reply_image(conn, job.shop_id, job.output_media, job.caption or None)
        credits.consume(conn, job.shop_id, job.id)
        transition(conn, job.id, ["SENDING"], "DELIVERED", delivered_at=now_iso(), lease_owner=None, lease_until=None)
    return True


def fail_job(
    conn: sqlite3.Connection,
    job: Job,
    reason: str,
    *,
    needs_human: bool = False,
    flag_kind: str = "job_failed",
) -> bool:
    """FAILED + release reserved credits + tell the shop + flag for the monitor. Atomic."""
    with tx(conn):
        moved = transition(
            conn,
            job.id,
            ["QUEUED", "GENERATING", "SENDING", "QC_PENDING"],
            "FAILED",
            error=reason[:500],
            needs_human=1 if needs_human else 0,
            lease_owner=None,
            lease_until=None,
        )
        if not moved:
            return False
        credits.release(conn, job.shop_id, job.id, reason[:200])
        reply_text(
            conn,
            job.shop_id,
            "Sorry, we couldn't finish this photo. Your credits have been returned. "
            "Please try again in a moment.",
        )
        add_flag(
            conn,
            flag_kind,
            reason,
            job_id=job.id,
            shop_id=job.shop_id,
            severity="error" if needs_human else "warn",
        )
    log.warning("job %s failed: %s", job.id, reason)
    return True


def _caption(providers: Providers, job: Job, style) -> str | None:
    fields = job.confirmed_fields()
    if not fields:
        return None
    try:
        text = providers.text.caption(fields, style).strip()
    except Exception as exc:  # best effort: the image still goes out
        log.info("job %s: caption skipped: %s", job.id, exc)
        return None
    if not text or len(text) > 300 or not caption_is_grounded(text, fields):
        log.info("job %s: caption rejected (empty, too long, or not grounded in confirmed fields)", job.id)
        return None
    return text


def _bump_attempts(conn: sqlite3.Connection, job_id: int) -> None:
    with tx(conn):
        conn.execute("UPDATE jobs SET attempts = attempts + 1, updated_at = ? WHERE id = ?", (now_iso(), job_id))
