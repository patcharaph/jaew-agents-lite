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
from jaew_lite.activity import recent_activity
from jaew_lite.approvals import ApprovalQueue, decide, execute, get_approval, list_approvals
from jaew_lite.config import LOOPBACK_HOSTS, Settings
from jaew_lite.deps import SHOP_ID_RE, get_conn, get_settings, templates
from jaew_lite.jobs import get_job
from jaew_lite.messages import list_messages
from jaew_lite.pipeline import deliver, fail_job
from jaew_lite.pricing import STYLES
from jaew_lite.queue import new_event_id
from jaew_lite.runtime import review_before_send, set_review_before_send

_basic = HTTPBasic(auto_error=False)


def require_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    creds: Annotated[HTTPBasicCredentials | None, Depends(_basic)],
) -> str:
    """Return the admin's name.

    /admin must never be public without JAEW_ADMIN_PASSWORD. With no password set, the
    admin only answers direct loopback requests. A request that came through a proxy
    (X-Forwarded-For / Forwarded headers) is refused even if the proxy is on localhost.
    """
    if settings.admin_password is None:
        host = request.client.host if request.client else ""
        proxied = "x-forwarded-for" in request.headers or "forwarded" in request.headers
        if host not in LOOPBACK_HOSTS or proxied:
            raise HTTPException(
                status_code=403,
                detail="Admin is local-only. Set JAEW_ADMIN_PASSWORD before exposing /admin beyond localhost.",
            )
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


# ---- Layer 2: approval queue, outbox, activity log ---------------------------

APPROVAL_STATUSES = ["PENDING", "APPROVED", "REJECTED", "SENT", "SEND_FAILED"]


@router.get("/approvals", response_class=HTMLResponse)
def approvals_page(request: Request, conn: Conn, status: str | None = "PENDING") -> HTMLResponse:
    status = status or None
    if status and status not in APPROVAL_STATUSES:
        raise HTTPException(status_code=400, detail="unknown status")
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM approvals GROUP BY status").fetchall())
    return templates.TemplateResponse(
        request,
        "admin_approvals.html",
        {"items": list_approvals(conn, status), "status": status, "statuses": APPROVAL_STATUSES, "counts": counts},
    )


@router.get("/approvals/{approval_id}", response_class=HTMLResponse)
def approval_detail(request: Request, approval_id: int, conn: Conn) -> HTMLResponse:
    a = get_approval(conn, approval_id)
    if a is None:
        raise HTTPException(status_code=404)
    row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
    sent = conn.execute("SELECT * FROM outbox WHERE approval_id = ?", (approval_id,)).fetchone()
    return templates.TemplateResponse(request, "admin_approval.html", {"a": a, "row": row, "sent": sent})


@router.post("/approvals/{approval_id}/approve")
def approval_approve(request: Request, approval_id: int, conn: Conn, admin: Admin) -> RedirectResponse:
    if not decide(conn, approval_id, approve=True, actor=admin):
        raise HTTPException(status_code=409, detail="already decided")
    # The human's approval is what releases the outbound action. Nothing else calls execute().
    execute(conn, approval_id, request.app.state.outbound_adapters, actor=admin)
    return _back(f"/admin/approvals/{approval_id}")


@router.post("/approvals/{approval_id}/reject")
def approval_reject(
    approval_id: int, conn: Conn, admin: Admin, reason: Annotated[str, Form(max_length=300)] = ""
) -> RedirectResponse:
    try:
        ok = decide(conn, approval_id, approve=False, actor=admin, reason=reason)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=409, detail="already decided")
    return _back(f"/admin/approvals/{approval_id}")


@router.post("/approvals/sample")
def approval_sample(conn: Conn, admin: Admin) -> RedirectResponse:
    """Demo helper: put one hand-made draft in the queue to try the gate before agents exist."""
    aid = ApprovalQueue(conn).draft(
        kind="status_report",
        agent=f"manual:{admin}",
        title="Sample status report (manual)",
        body="This is a hand-made draft used to try the approval gate.\nApproving it records it in the mock team inbox.",
        inputs="admin clicked 'create sample draft'",
    )
    return _back(f"/admin/approvals/{aid}" if aid else "/admin/approvals")


@router.get("/outbox", response_class=HTMLResponse)
def outbox_page(request: Request, conn: Conn) -> HTMLResponse:
    rows = conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 100").fetchall()
    return templates.TemplateResponse(request, "admin_outbox.html", {"rows": rows})


@router.get("/activity", response_class=HTMLResponse)
def activity_page(request: Request, conn: Conn, agent: str | None = None) -> HTMLResponse:
    agents = [r[0] for r in conn.execute("SELECT DISTINCT agent FROM activity_log ORDER BY agent")]
    return templates.TemplateResponse(
        request,
        "admin_activity.html",
        {"rows": recent_activity(conn, agent=agent or None), "agents": agents, "agent": agent},
    )


@router.post("/agents/run")
def agents_run(settings: AppSettings) -> RedirectResponse:
    """Run the orchestrator once. Agents only draft; review results in the approval queue."""
    from jaew_lite.agents import run_agents

    run_agents(settings)
    return _back("/admin/activity")
