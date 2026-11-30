"""Admin (Layer 1 operations): jobs, demo credit grants, review-before-send.

Server-rendered with Jinja2. Optional HTTP Basic auth via JAEW_ADMIN_PASSWORD.
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from jaew_lite import credits
from jaew_lite.config import Settings
from jaew_lite.deps import SHOP_ID_RE, get_conn, get_settings, templates
from jaew_lite.jobs import get_job
from jaew_lite.messages import list_messages
from jaew_lite.pipeline import deliver, fail_job
from jaew_lite.pricing import STYLES
from jaew_lite.queue import new_event_id
from jaew_lite.runtime import review_before_send, set_review_before_send

_basic = HTTPBasic(auto_error=False)


def require_admin(
    settings: Annotated[Settings, Depends(get_settings)],
    creds: Annotated[HTTPBasicCredentials | None, Depends(_basic)],
) -> str:
    """Return the admin's name. Open when no password is configured (local demo)."""
    if settings.admin_password is None:
        return "admin"
    ok = creds is not None and secrets.compare_digest(
        creds.username.encode(), settings.admin_user.encode()
    ) & secrets.compare_digest(creds.password.encode(), settings.admin_password.get_secret_value().encode())
    if not ok:
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Basic"})
    return creds.username


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Admin = Annotated[str, Depends(require_admin)]

JOB_STATES = ["DRAFT", "AWAITING_CONFIRM", "QUEUED", "GENERATING", "SENDING", "QC_PENDING", "DELIVERED", "FAILED", "CANCELLED"]


def _back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


@router.get("", response_class=HTMLResponse)
def admin_home() -> RedirectResponse:
    return _back("/admin/jobs")


@router.get("/jobs", response_class=HTMLResponse)
def jobs_list(request: Request, conn: Conn, settings: AppSettings, state: str | None = None) -> HTMLResponse:
    if state and state not in JOB_STATES:
        raise HTTPException(status_code=400, detail="unknown state")
    sql = "SELECT * FROM jobs"
    params: tuple = ()
    if state:
        sql += " WHERE state = ?"
        params = (state,)
    jobs = conn.execute(sql + " ORDER BY id DESC LIMIT 200", params).fetchall()
    counts = dict(conn.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
    flags = conn.execute(
        "SELECT * FROM flags WHERE resolved_at IS NULL ORDER BY id DESC LIMIT 20"
    ).fetchall()
    return templates.TemplateResponse(
        request,
        "admin_jobs.html",
        {
            "jobs": jobs,
            "counts": counts,
            "states": JOB_STATES,
            "state": state,
            "flags": flags,
            "review_on": review_before_send(conn, settings),
            "styles": STYLES,
        },
    )


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: int, conn: Conn) -> HTMLResponse:
    job = get_job(conn, job_id)
    if job is None:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request,
        "admin_job.html",
        {
            "job": job,
            "style": STYLES.get(job.style or ""),
            "ledger": credits.ledger_for(conn, job_id=job_id),
            "flags": conn.execute("SELECT * FROM flags WHERE job_id = ? ORDER BY id", (job_id,)).fetchall(),
            "messages": list_messages(conn, job.shop_id)[-12:],
        },
    )


@router.post("/jobs/{job_id}/qc-approve")
def qc_approve(job_id: int, conn: Conn) -> RedirectResponse:
    job = get_job(conn, job_id)
    if job is None or job.state != "QC_PENDING":
        raise HTTPException(status_code=409, detail="job is not waiting for review")
    deliver(conn, job_id)
    return _back(f"/admin/jobs/{job_id}")


@router.post("/jobs/{job_id}/qc-reject")
def qc_reject(job_id: int, conn: Conn, admin: Admin, reason: Annotated[str, Form(min_length=3, max_length=300)]) -> RedirectResponse:
    job = get_job(conn, job_id)
    if job is None or job.state != "QC_PENDING":
        raise HTTPException(status_code=409, detail="job is not waiting for review")
    fail_job(conn, job, f"rejected in review by {admin}: {reason.strip()}", flag_kind="qc_rejected")
    return _back(f"/admin/jobs/{job_id}")


@router.post("/flags/{flag_id}/resolve")
def resolve_flag(flag_id: int, conn: Conn) -> RedirectResponse:
    from jaew_lite.db import now_iso, tx

    with tx(conn):
        conn.execute("UPDATE flags SET resolved_at = ? WHERE id = ? AND resolved_at IS NULL", (now_iso(), flag_id))
    return _back("/admin/jobs")


@router.get("/credits", response_class=HTMLResponse)
def credits_page(request: Request, conn: Conn, error: str | None = None) -> HTMLResponse:
    shops = [r[0] for r in conn.execute("SELECT DISTINCT shop_id FROM credit_ledger ORDER BY shop_id")]
    balances = [(s, credits.balance(conn, s)) for s in shops]
    recent = conn.execute("SELECT * FROM credit_ledger ORDER BY id DESC LIMIT 50").fetchall()
    return templates.TemplateResponse(
        request,
        "admin_credits.html",
        {"balances": balances, "recent": recent, "form_token": new_event_id(), "error": error},
    )


@router.post("/credits/grant")
def credits_grant(
    conn: Conn,
    admin: Admin,
    shop_id: Annotated[str, Form(max_length=40)],
    amount: Annotated[int, Form(ge=1, le=100)],
    reason: Annotated[str, Form(max_length=200)],
    form_token: Annotated[str, Form(min_length=8, max_length=64)],
) -> RedirectResponse:
    shop_id = shop_id.strip().lower()
    if not SHOP_ID_RE.fullmatch(shop_id):
        return _back("/admin/credits?error=Invalid+shop+id")
    if len(reason.strip()) < 3:
        return _back("/admin/credits?error=A+reason+is+required")
    # form_token makes a double-submitted form a single grant.
    credits.grant(conn, shop_id, amount, key=f"admin-grant:{form_token}", reason=reason, actor=f"admin:{admin}")
    return _back("/admin/credits")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, conn: Conn, settings: AppSettings) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin_settings.html",
        {
            "review_on": review_before_send(conn, settings),
            "provider": request.app.state.workers.providers.name,
            "admin_auth": settings.admin_password is not None,
        },
    )


@router.post("/settings/review-before-send")
def toggle_review(conn: Conn, on: Annotated[str, Form()]) -> RedirectResponse:
    set_review_before_send(conn, on == "1")
    return _back("/admin/settings")
