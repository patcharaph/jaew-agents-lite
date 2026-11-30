"""Chat bot: turns one claimed event into replies and job state changes.

Runs on the chat worker loop and must stay fast: **no model calls happen here**.
The only place a model is called is the generation loop, and only for jobs that
reached QUEUED, which requires the shop to confirm the cost (SPEC.md §3).

Conversation:
    photo -> image check -> (trial grant) -> style buttons -> image-only / add-text
          -> [add-text: "Shop | Menu | Price"] -> confirm screen (cost + balance)
          -> Confirm: RESERVE credits, job QUEUED   |   Cancel: job CANCELLED
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from jaew_lite import credits
from jaew_lite.config import Settings
from jaew_lite.db import now_iso
from jaew_lite.images import check_input
from jaew_lite.jobs import (
    OPEN_DRAFT_STATES,
    Job,
    create_draft,
    get_job,
    open_draft_for_shop,
    transition,
    update_fields,
)
from jaew_lite.media import MediaStore
from jaew_lite.messages import Button, reply_buttons, reply_text
from jaew_lite.pricing import DEMO_TRIAL_GRANT, STYLES
from jaew_lite.queue import Event

MAX_FIELD_LEN = 40
CREDIT_WORDS = {"credits", "credit", "balance", "เครดิต"}


@dataclass
class BotContext:
    settings: Settings
    media: MediaStore


def handle_event(conn: sqlite3.Connection, event: Event, ctx: BotContext) -> None:
    if event.kind == "image":
        _on_photo(conn, event, ctx)
    elif event.kind == "postback":
        _on_postback(conn, event)
    else:
        _on_text(conn, event)


# ---- photo ---------------------------------------------------------------


def _on_photo(conn: sqlite3.Connection, event: Event, ctx: BotContext) -> None:
    shop = event.shop_id
    data = ctx.media.read(event.payload["media"])
    result = check_input(data)
    if not result.ok:
        # Rejected before any job exists: nothing billable is created.
        reply_text(conn, shop, result.reason)
        return

    if credits.ensure_trial(conn, shop):
        reply_text(conn, shop, f"Welcome! You have {DEMO_TRIAL_GRANT} demo credits to try the assistant.")

    # One open draft per shop: a new photo replaces an unconfirmed one.
    old = open_draft_for_shop(conn, shop)
    if old is not None:
        transition(conn, old.id, OPEN_DRAFT_STATES, "CANCELLED", error="replaced by a newer photo")

    job = create_draft(conn, shop, event.payload["media"])
    reply_buttons(
        conn,
        shop,
        "Photo looks good. Pick a style:",
        [
            Button(f"{s.label} · {s.cost} credits", "style", job.id, s.key)
            for s in STYLES.values()
        ]
        + [Button("Cancel", "cancel", job.id)],
    )


# ---- postbacks -----------------------------------------------------------


def _on_postback(conn: sqlite3.Connection, event: Event) -> None:
    shop = event.shop_id
    action = event.payload.get("action")
    if action == "credits":
        _reply_balance(conn, shop)
        return

    job = _job_for(conn, event)
    if job is None:
        reply_text(conn, shop, "That photo is no longer active. Send a new photo to start again.")
        return

    if action == "style":
        _choose_style(conn, job, event.payload.get("value"))
    elif action == "mode":
        _choose_mode(conn, job, event.payload.get("value"))
    elif action == "confirm":
        _confirm(conn, job)
    elif action == "cancel":
        _cancel(conn, job)
    else:
        reply_text(conn, shop, "Sorry, I didn't understand that button.")


def _job_for(conn: sqlite3.Connection, event: Event) -> Job | None:
    job_id = event.payload.get("job_id")
    if job_id is None:
        return None
    job = get_job(conn, int(job_id))
    if job is None or job.shop_id != event.shop_id:
        return None
    return job


def _choose_style(conn: sqlite3.Connection, job: Job, style_key: str | None) -> None:
    style = STYLES.get(style_key or "")
    if style is None:
        reply_text(conn, job.shop_id, "Unknown style.")
        return
    if job.state not in OPEN_DRAFT_STATES:
        reply_text(conn, job.shop_id, "This photo is already confirmed.")
        return
    # Changing style after the confirm screen sends the job back to DRAFT.
    transition(conn, job.id, OPEN_DRAFT_STATES, "DRAFT", style=style.key, cost=style.cost, mode=None)
    reply_buttons(
        conn,
        job.shop_id,
        f"{style.label}: {style.description}\nAdd shop / menu / price text to the image?",
        [
            Button("Image only", "mode", job.id, "image_only"),
            Button("Add text", "mode", job.id, "add_text"),
        ],
    )


def _choose_mode(conn: sqlite3.Connection, job: Job, mode: str | None) -> None:
    if mode not in ("image_only", "add_text") or job.state not in OPEN_DRAFT_STATES or not job.style:
        reply_text(conn, job.shop_id, "Please pick a style first.")
        return
    if mode == "image_only":
        transition(conn, job.id, OPEN_DRAFT_STATES, "AWAITING_CONFIRM", mode=mode,
                   shop_name=None, menu_name=None, price_text=None)
        _send_confirm(conn, job.id)
    else:
        transition(conn, job.id, OPEN_DRAFT_STATES, "DRAFT", mode=mode,
                   shop_name=None, menu_name=None, price_text=None)
        reply_text(
            conn,
            job.shop_id,
            "Type the text exactly as it should appear, separated by |\n"
            "Shop name | Menu | Price\n"
            "Example: Baan Somtum | Som tam Thai | 60 baht\n"
            "Only what you type will be used.",
        )


def _send_confirm(conn: sqlite3.Connection, job_id: int) -> None:
    job = get_job(conn, job_id)
    assert job is not None and job.style and job.cost is not None
    style = STYLES[job.style]
    bal = credits.balance(conn, job.shop_id)
    lines = [f"Style: {style.label}"]
    if job.mode == "add_text":
        fields = job.confirmed_fields()
        lines.append("Text on image: " + " · ".join(fields.values()))
    else:
        lines.append("Text on image: none")
    lines.append(f"Cost: {job.cost} demo credits (you have {bal.available})")
    lines.append("Nothing is generated until you confirm.")
    reply_buttons(
        conn,
        job.shop_id,
        "\n".join(lines),
        [Button(f"Confirm · {job.cost} credits", "confirm", job.id), Button("Cancel", "cancel", job.id)],
    )


def _confirm(conn: sqlite3.Connection, job: Job) -> None:
    if job.state != "AWAITING_CONFIRM":
        if job.state in ("QUEUED", "GENERATING", "SENDING", "QC_PENDING", "DELIVERED"):
            reply_text(conn, job.shop_id, "Already confirmed. You won't be charged twice.")
        else:
            reply_text(conn, job.shop_id, "This photo can't be confirmed any more. Send a new photo.")
        return
    assert job.cost is not None
    try:
        reserved = credits.reserve(conn, job.shop_id, job.id, job.cost)
    except credits.InsufficientCredits as exc:
        reply_text(
            conn,
            job.shop_id,
            f"Not enough credits: you have {exc.available}, this needs {exc.needed}. "
            "Ask the admin to add demo credits, then tap Confirm again.",
        )
        return
    moved = transition(conn, job.id, ["AWAITING_CONFIRM"], "QUEUED", confirmed_at=now_iso())
    if not moved and reserved:
        # Should be impossible inside one transaction, but never keep credits held for nothing.
        credits.release(conn, job.shop_id, job.id, "confirm raced with another state change")
        return
    reply_text(conn, job.shop_id, f"Confirmed. {job.cost} credits reserved. Editing your photo now…")


def _cancel(conn: sqlite3.Connection, job: Job) -> None:
    if transition(conn, job.id, OPEN_DRAFT_STATES, "CANCELLED", error="cancelled by shop"):
        reply_text(conn, job.shop_id, "Cancelled. No credits were used.")
    else:
        reply_text(conn, job.shop_id, "This photo is already in progress and can't be cancelled here.")


# ---- text ----------------------------------------------------------------


def _on_text(conn: sqlite3.Connection, event: Event) -> None:
    shop = event.shop_id
    text = (event.payload.get("text") or "").strip()

    if text.lower() in CREDIT_WORDS:
        _reply_balance(conn, shop)
        return

    draft = open_draft_for_shop(conn, shop)
    if draft is not None and draft.state == "DRAFT" and draft.mode == "add_text":
        fields = parse_fields(text)
        if fields is None:
            reply_text(conn, shop, f"Please use: Shop name | Menu | Price (each up to {MAX_FIELD_LEN} characters).")
            return
        update_fields(conn, draft.id, ["DRAFT"], **fields)
        transition(conn, draft.id, ["DRAFT"], "AWAITING_CONFIRM")
        _send_confirm(conn, draft.id)
        return

    reply_buttons(
        conn,
        shop,
        "Send a photo of your dish to start. I'll make it ready to post.",
        [Button("My credits", "credits")],
    )


def parse_fields(text: str) -> dict[str, str | None] | None:
    """Parse 'Shop | Menu | Price'. Values are kept verbatim (trimmed); nothing is invented."""
    parts = [p.strip() for p in text.split("|")]
    if len(parts) > 3 or not any(parts):
        return None
    parts += [""] * (3 - len(parts))
    if any(len(p) > MAX_FIELD_LEN for p in parts):
        return None
    shop_name, menu_name, price_text = (p or None for p in parts)
    return {"shop_name": shop_name, "menu_name": menu_name, "price_text": price_text}


def _reply_balance(conn: sqlite3.Connection, shop: str) -> None:
    bal = credits.balance(conn, shop)
    held = f" ({bal.held} reserved for a photo in progress)" if bal.held else ""
    reply_text(conn, shop, f"You have {bal.available} demo credits{held}.")

