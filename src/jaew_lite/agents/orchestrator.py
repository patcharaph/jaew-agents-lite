"""Orchestrator: reads open work, decides which specialists to run, never sends anything.

The plan is deterministic, so it is easy to test:
- Monitor always runs (its report is deduplicated when nothing has changed).
- Ops runs when there are open flags without an issue draft.
- Content runs when there are delivered jobs without a post draft.
- The orchestrator notes, but does not act on, items waiting for a human.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from jaew_lite.agents.base import Agent, AgentContext, AgentResult, SpecError, load_spec
from jaew_lite.agents.content import ContentAgent
from jaew_lite.agents.monitor import MonitorAgent
from jaew_lite.agents.ops import OpsAgent
from jaew_lite.activity import log_activity
from jaew_lite.config import Settings
from jaew_lite.db import connect, connect_readonly

log = logging.getLogger("jaew_lite.agents")


@dataclass
class RunSummary:
    plan: list[str] = field(default_factory=list)
    results: list[AgentResult] = field(default_factory=list)
    error: str | None = None

    @property
    def drafted(self) -> list[int]:
        return [i for r in self.results for i in r.drafted]


class Orchestrator:
    name = "orchestrator"

    def __init__(self) -> None:
        self.specialists: dict[str, Agent] = {a.name: a for a in (MonitorAgent(), OpsAgent(), ContentAgent())}

    def survey(self, ctx: AgentContext) -> dict[str, int]:
        q = lambda sql: ctx.ro.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "unticketed_flags": q(
                "SELECT COUNT(*) FROM flags f WHERE resolved_at IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM approvals a, json_each(a.payload, '$.flag_ids') je "
                "WHERE a.kind = 'github_issue' AND je.value = f.id)"
            ),
            "delivered_without_post": q(
                "SELECT COUNT(*) FROM jobs j WHERE state = 'DELIVERED' AND NOT EXISTS "
                "(SELECT 1 FROM approvals a WHERE a.dedupe_key = 'social_post:job:' || j.id)"
            ),
            "pending_approvals": q("SELECT COUNT(*) FROM approvals WHERE status = 'PENDING'"),
            "qc_pending": q("SELECT COUNT(*) FROM jobs WHERE state = 'QC_PENDING'"),
        }

    def plan(self, work: dict[str, int]) -> list[str]:
        plan = ["monitor"]
        if work["unticketed_flags"]:
            plan.append("ops")
        if work["delivered_without_post"]:
            plan.append("content")
        return plan

    def run(self, ctx: AgentContext) -> RunSummary:
        summary = RunSummary()
        work = self.survey(ctx)
        summary.plan = self.plan(work)
        ctx.log(
            self.name,
            "plan",
            "drafted",
            inputs=", ".join(f"{k}={v}" for k, v in work.items()),
            detail="run " + " → ".join(summary.plan)
            + (f"; {work['pending_approvals']} item(s) waiting for a human in the approval queue" if work["pending_approvals"] else ""),
        )
        for name in summary.plan:
            agent = self.specialists[name]
            try:
                result = agent.run(ctx)
            except Exception as exc:  # one specialist failing must not stop the others
                log.exception("agent %s failed", name)
                ctx.log(name, "run", "error", detail=f"{type(exc).__name__}: {exc}")
                continue
            summary.results.append(result)
            # One summary line per specialist per run, even when there was nothing to do.
            ctx.log(
                name,
                "run",
                "drafted" if result.drafted else "skipped",
                inputs=f"assigned by orchestrator: {', '.join(summary.plan)}",
                detail=(f"drafted approval(s) {', '.join(f'#{i}' for i in result.drafted)} for human review"
                        if result.drafted else "nothing new to draft")
                + (f"; {'; '.join(result.notes)}" if result.notes else ""),
            )
        ctx.log(
            self.name,
            "finish",
            "drafted" if summary.drafted else "skipped",
            detail=f"{len(summary.drafted)} new draft(s) waiting in the approval queue; nothing was sent",
        )
        return summary


def run_agents(settings: Settings) -> RunSummary:
    """Entry point for the admin button, the CLI, and the optional periodic loop."""
    rw = connect(settings.database_path)
    try:
        try:
            spec = load_spec(settings.spec_path)
        except SpecError as exc:
            log_activity(rw, "orchestrator", "load SPEC.md", "error", detail=str(exc))
            return RunSummary(error=str(exc))
        ro = connect_readonly(settings.database_path)
        try:
            return Orchestrator().run(AgentContext(spec=spec, ro=ro, rw=rw))
        finally:
            ro.close()
    finally:
        rw.close()
