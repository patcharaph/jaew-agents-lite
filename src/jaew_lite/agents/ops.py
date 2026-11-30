"""Ops / ticket agent: turns flags into GitHub issue *drafts*.

Each draft names the SPEC.md rules the fix has to respect, plus a "not a band-aid"
checklist. The point is to fix the whole-product rule, not only the symptom in one
job. Creating a real GitHub issue is out of scope; an approved draft only reaches
the mock `github-issues` outbox.
"""

from __future__ import annotations

from jaew_lite.agents.base import Agent, AgentContext, AgentResult
from jaew_lite.redact import redact

# flag kind -> (spec sections the fix must respect, what to look at)
PLAYBOOK: dict[str, tuple[tuple[str, ...], str]] = {
    "uncertain_outcome": (
        ("Delivery", "Credit rules"),
        "The provider may have produced (and billed) an image we never received. Check provider-side logs before "
        "re-running; do not add an automatic retry.",
    ),
    "stale_lease": (
        ("Delivery", "Two layers"),
        "A worker died mid-generation. Check worker health and timeouts; keep treating this as an uncertain outcome.",
    ),
    "provider_error": (
        ("Delivery",),
        "Known provider failure after the single allowed retry. Check provider status and error rates.",
    ),
    "qc_failed": (
        ("Delivery", "Text and claims"),
        "Output failed auto-check. Check whether the edit or the post-process produced it; don't loosen the check to pass it.",
    ),
    "qc_rejected": (
        ("Delivery", "Text and claims"),
        "A human rejected the output in review. Look for a pattern across styles before changing anything.",
    ),
    "internal_error": (
        ("Two layers", "Credit rules"),
        "Unexpected exception in the pipeline. Credits were released; find the root cause in code.",
    ),
}
DEFAULT_PLAY = (("Delivery",), "Investigate the flag and its job.")
RECURRING_THRESHOLD = 3


class OpsAgent(Agent):
    name = "ops"

    def run(self, ctx: AgentContext) -> AgentResult:
        res = AgentResult(self.name)
        flags = ctx.ro.execute(
            """
            SELECT f.*, j.state AS job_state, j.attempts AS job_attempts, j.style AS job_style
              FROM flags f LEFT JOIN jobs j ON j.id = f.job_id
             WHERE f.resolved_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM approvals a, json_each(a.payload, '$.flag_ids') je
                                WHERE a.kind = 'github_issue' AND je.value = f.id)
             ORDER BY f.id
            """
        ).fetchall()

        by_kind: dict[str, list] = {}
        for f in flags:
            by_kind.setdefault(f["kind"], []).append(f)

        for kind, items in by_kind.items():
            sections, advice = PLAYBOOK.get(kind, DEFAULT_PLAY)
            rules = [ctx.spec.ref(s) for s in sections] + [ctx.spec.ref("Never add")]
            if len(items) >= RECURRING_THRESHOLD:
                # Several of the same kind: one issue about the pattern, not N symptom tickets.
                aid = self._draft(ctx, kind, items, rules, advice, recurring=True)
                if aid:
                    res.drafted.append(aid)
                continue
            for f in items:
                aid = self._draft(ctx, kind, [f], rules, advice, recurring=False)
                if aid:
                    res.drafted.append(aid)
        return res

    def _draft(self, ctx: AgentContext, kind: str, items: list, rules: list[str], advice: str, *, recurring: bool) -> int | None:
        first = items[0]
        if recurring:
            title = f"[ops] Recurring {kind}: {len(items)} open flags"
            dedupe = "github_issue:flags:" + ",".join(str(f["id"]) for f in items)
        else:
            job = f"job #{first['job_id']}" if first["job_id"] else "no job"
            title = f"[ops] {kind} on {job}"
            dedupe = f"github_issue:flag:{first['id']}"
        evidence = [
            f"- flag #{f['id']} · {f['severity']} · {f['created_at']} · "
            + (f"job #{f['job_id']} ({f['job_state']}, {f['job_attempts']} AI attempt(s), style {f['job_style']})" if f["job_id"] else "no job")
            + f"\n  {redact(f['detail'], 300)}"
            for f in items
        ]
        body = "\n".join(
            [
                "## What happened",
                f"{len(items)} open `{kind}` flag(s)." if recurring else f"An open `{kind}` flag.",
                "",
                "## Evidence",
                *evidence,
                "",
                "## Where to look",
                advice,
                "",
                "## Rules the fix must respect",
                *[f"- {r}" for r in rules],
                "",
                "## Not a band-aid (check before closing)",
                "- [ ] The fix addresses the cause for every job/style, not just this one",
                "- [ ] Credits: still reserve on confirm, capture on delivery, release on failure",
                "- [ ] No automatic retry added for uncertain outcomes",
                "- [ ] No invented text, prices or claims; no real prompts/pricing/secrets added",
                "",
                f"_Drafted by the ops agent. {ctx.spec.stamp}._",
            ]
        )
        return ctx.queue.draft(
            kind="github_issue",
            agent=self.name,
            title=title,
            body=body,
            payload={"labels": ["ops", kind], "flag_ids": [f["id"] for f in items]},
            dedupe_key=dedupe,
            inputs=f"{len(items)} open {kind} flag(s)",
        )
