"""Monitor agent: read-only metrics -> a short status report draft.

It reads through `ctx.ro`, a read-only connection, so it cannot change jobs or
credits even by mistake. Its only output is a `status_report` draft in the
approval queue.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from jaew_lite.agents.base import Agent, AgentContext, AgentResult
from jaew_lite.db import now_iso, utcnow

STUCK_QUEUE_MINUTES = 5
FAILURE_ATTENTION = 3


def collect_metrics(ro: sqlite3.Connection) -> dict:
    today = utcnow().strftime("%Y-%m-%d")
    now = now_iso()
    stale = now_iso(-STUCK_QUEUE_MINUTES * 60)
    one = lambda sql, *p: ro.execute(sql, p).fetchone()[0]  # noqa: E731

    jobs_today = dict(ro.execute("SELECT state, COUNT(*) FROM jobs WHERE created_at >= ? GROUP BY state", (today,)).fetchall())
    grants = ro.execute(
        "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM credit_ledger WHERE entry_type = 'GRANT' AND created_at >= ? AND actor != 'system'",
        (today,),
    ).fetchone()
    return {
        "date": today,
        "jobs_today": jobs_today,
        "delivered_today": one("SELECT COUNT(*) FROM jobs WHERE state = 'DELIVERED' AND delivered_at >= ?", today),
        "failed_today": one("SELECT COUNT(*) FROM jobs WHERE state = 'FAILED' AND updated_at >= ?", today),
        "needs_human_open": one("SELECT COUNT(*) FROM jobs WHERE needs_human = 1 AND id IN (SELECT job_id FROM flags WHERE resolved_at IS NULL)"),
        "qc_pending": one("SELECT COUNT(*) FROM jobs WHERE state = 'QC_PENDING'"),
        "trial_grants_today": one("SELECT COUNT(*) FROM credit_ledger WHERE entry_type = 'GRANT' AND actor = 'system' AND created_at >= ?", today),
        "admin_grants_today": {"count": grants[0], "credits": grants[1]},
        "stuck_event_leases": one("SELECT COUNT(*) FROM events WHERE status = 'PROCESSING' AND lease_until < ?", now),
        "stuck_job_leases": one("SELECT COUNT(*) FROM jobs WHERE state = 'GENERATING' AND lease_until < ?", now),
        "stale_queued_events": one("SELECT COUNT(*) FROM events WHERE status = 'QUEUED' AND created_at < ?", stale),
        "stale_queued_jobs": one("SELECT COUNT(*) FROM jobs WHERE state = 'QUEUED' AND updated_at < ?", stale),
        "failed_events": one("SELECT COUNT(*) FROM events WHERE status = 'FAILED'"),
        "open_flags": one("SELECT COUNT(*) FROM flags WHERE resolved_at IS NULL"),
        "pending_approvals": one("SELECT COUNT(*) FROM approvals WHERE status = 'PENDING'"),
    }


def assess(m: dict) -> list[str]:
    issues = []
    if m["failed_today"] >= FAILURE_ATTENTION:
        issues.append(f"{m['failed_today']} failed jobs today")
    if m["needs_human_open"]:
        issues.append(f"{m['needs_human_open']} job(s) need a human (uncertain outcome or crash)")
    if m["stuck_event_leases"] or m["stuck_job_leases"]:
        issues.append(f"stuck leases: {m['stuck_event_leases']} event(s), {m['stuck_job_leases']} job(s)")
    if m["stale_queued_events"] or m["stale_queued_jobs"]:
        issues.append(
            f"queue not moving for {STUCK_QUEUE_MINUTES}+ min: {m['stale_queued_events']} event(s), {m['stale_queued_jobs']} job(s); is the worker running?"
        )
    if m["failed_events"]:
        issues.append(f"{m['failed_events']} intake event(s) failed after retries")
    if m["qc_pending"]:
        issues.append(f"{m['qc_pending']} job(s) waiting in review-before-send")
    return issues


class MonitorAgent(Agent):
    name = "monitor"

    def run(self, ctx: AgentContext) -> AgentResult:
        res = AgentResult(self.name)
        m = collect_metrics(ctx.ro)
        issues = assess(m)
        status = "ATTENTION" if issues else "OK"
        jobs = ", ".join(f"{k} {v}" for k, v in sorted(m["jobs_today"].items())) or "none"
        body = "\n".join(
            [
                f"Status: {status}",
                "",
                f"Jobs created today ({m['date']} UTC): {jobs}",
                f"Delivered today: {m['delivered_today']} · Failed today: {m['failed_today']}",
                f"Trial grants today: {m['trial_grants_today']} · Admin demo grants: "
                f"{m['admin_grants_today']['count']} ({m['admin_grants_today']['credits']} credits)",
                f"Stuck leases: events {m['stuck_event_leases']}, jobs {m['stuck_job_leases']}",
                f"Open flags: {m['open_flags']} · Pending approvals: {m['pending_approvals']}",
                "",
                "Needs attention:" if issues else "Nothing needs attention.",
                *[f"- {i}" for i in issues],
                "",
                f"Rules referenced: {ctx.spec.ref('Delivery')}, {ctx.spec.ref('Credit rules')}.",
                ctx.spec.stamp,
            ]
        )
        # Dedupe on the numbers that matter, not on the approval count its own draft changes.
        stable = {k: v for k, v in m.items() if k != "pending_approvals"}
        digest = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()[:10]
        aid = ctx.queue.draft(
            kind="status_report",
            agent=self.name,
            title=f"Status {m['date']}: {status}",
            body=body,
            payload={"metrics": m},
            dedupe_key=f"status_report:{m['date']}:{digest}",
            inputs=f"read-only metrics for {m['date']}",
        )
        if aid:
            res.drafted.append(aid)
        res.notes.append(f"status {status}")
        return res
