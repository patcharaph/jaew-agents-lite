"""Content agent: drafts a social post from a delivered job's confirmed fields only.

SPEC.md (Text and claims): never invent copy, claims, prices or metrics. A job with
no confirmed fields gets no post, because there would be nothing true to say. The
output is a `social_post` draft, never a live post.
"""

from __future__ import annotations

from jaew_lite.agents.base import Agent, AgentContext, AgentResult
from jaew_lite.pricing import STYLES
from jaew_lite.providers import caption_is_grounded

LOOKBACK_LIMIT = 20


def compose_post(fields: dict[str, str]) -> str:
    """Template that only rearranges the shop's own words."""
    menu, shop, price = fields.get("menu_name"), fields.get("shop_name"), fields.get("price_text")
    lines = []
    if menu and shop:
        lines.append(f"{menu} at {shop}")
    elif menu or shop:
        lines.append(menu or shop)
    if price:
        lines.append(price)
    return "\n".join(lines)


class ContentAgent(Agent):
    name = "content"

    def run(self, ctx: AgentContext) -> AgentResult:
        res = AgentResult(self.name)
        rows = ctx.ro.execute(
            """
            SELECT j.* FROM jobs j
             WHERE j.state = 'DELIVERED'
               AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.dedupe_key = 'social_post:job:' || j.id)
             ORDER BY j.id DESC LIMIT ?
            """,
            (LOOKBACK_LIMIT,),
        ).fetchall()
        rule = ctx.spec.ref("Text and claims")
        for j in rows:
            fields = {k: j[k] for k in ("shop_name", "menu_name", "price_text") if j[k]}
            if not fields:
                ctx.log(self.name, "skip job", "skipped", inputs=f"job #{j['id']}",
                        detail=f"no confirmed text fields, so no post ({rule})")
                continue
            post = compose_post(fields)
            if not caption_is_grounded(post, fields):  # defence in depth
                ctx.log(self.name, "skip job", "error", inputs=f"job #{j['id']}", detail="post not grounded in confirmed fields")
                continue
            style = STYLES.get(j["style"] or "")
            body = "\n".join(
                [
                    post,
                    "",
                    "---",
                    f"Image: job #{j['id']} output ({style.label if style else 'edited photo'})",
                    "Every word above was typed and confirmed by the shop. No other claims were added.",
                    f"Rules: {rule}, {ctx.spec.ref('Approval gate')}.",
                    ctx.spec.stamp,
                ]
            )
            aid = ctx.queue.draft(
                kind="social_post",
                agent=self.name,
                title=f"Post for job #{j['id']}: {post.splitlines()[0]}",
                body=body,
                payload={"job_id": j["id"], "image": j["output_media"], "fields": fields},
                dedupe_key=f"social_post:job:{j['id']}",
                inputs=f"delivered job #{j['id']} confirmed fields: {', '.join(fields)}",
            )
            if aid:
                res.drafted.append(aid)
        return res
