import ast
import sqlite3
from pathlib import Path

import pytest

from jaew_lite.activity import recent_activity
from jaew_lite.agents import Orchestrator, run_agents
from jaew_lite.agents.base import DEFAULT_SPEC_PATH, AgentContext, SpecError, load_spec
from jaew_lite.agents.monitor import MonitorAgent
from jaew_lite.approvals import list_approvals
from jaew_lite.db import connect_readonly, now_iso
from jaew_lite.jobs import add_flag
from jaew_lite.jobs import get_job

AGENTS_DIR = Path(__file__).resolve().parents[1] / "src" / "jaew_lite" / "agents"


# ---- helpers ---------------------------------------------------------------


def _deliver(chat, workers, photo, text: str | None = "Baan Somtum | Som tam Thai | 60 baht"):
    chat.send_photo(photo())
    chat.tap("Wooden")
    if text is None:
        chat.tap("Image only")
    else:
        chat.tap("Add text")
        chat.send_text(text)
    chat.tap("Confirm")
    workers.drain_generation(chat.conn)
    return chat.conn.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()["id"]


def _ctx(conn, settings):
    return AgentContext(spec=load_spec(), ro=connect_readonly(settings.database_path), rw=conn)


def _drafts(conn, kind=None):
    return [a for a in list_approvals(conn) if kind is None or a.kind == kind]


def _outbox(conn):
    return conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]


# ---- SPEC.md contract ------------------------------------------------------------


def test_repo_spec_loads_with_all_required_sections():
    spec = load_spec()
    assert spec.path == DEFAULT_SPEC_PATH
    assert spec.ref("Approval gate").startswith("§")
    assert len(spec.sha) == 12


def test_agents_refuse_to_run_without_spec(conn, settings, tmp_path):
    s = settings.model_copy(update={"spec_path": tmp_path / "missing.md"})
    summary = run_agents(s)
    assert summary.error and "SPEC.md" in summary.error
    assert _drafts(conn) == []
    assert recent_activity(conn)[0]["result"] == "error"


def test_agents_refuse_spec_missing_sections(tmp_path):
    p = tmp_path / "SPEC.md"
    p.write_text("# spec\n\n## 1. What this product is\n", encoding="utf-8")
    with pytest.raises(SpecError, match="missing required sections"):
        load_spec(p)


def test_every_draft_and_log_line_carries_the_spec_hash(chat, workers, photo, conn, settings):
    _deliver(chat, workers, photo)
    job = get_job(conn, conn.execute("SELECT id FROM jobs").fetchone()[0])
    add_flag(conn, "provider_error", "simulated", job_id=job.id, shop_id=job.shop_id)
    summary = run_agents(settings)
    sha = load_spec().sha
    assert summary.drafted
    for a in _drafts(conn):
        assert f"SPEC.md @ {sha}" in a.body, a.kind
    agent_rows = [r for r in recent_activity(conn) if not r["agent"].startswith("human")]
    assert agent_rows and all(sha in r["detail"] for r in agent_rows)


# ---- Monitor -----------------------------------------------------------------


def test_monitor_cannot_write_and_reports_metrics(chat, workers, photo, conn, settings):
    _deliver(chat, workers, photo)
    ctx = _ctx(conn, settings)
    with pytest.raises(sqlite3.OperationalError):
        ctx.ro.execute("UPDATE jobs SET state = 'CANCELLED'")
    with pytest.raises(sqlite3.OperationalError):
        ctx.ro.execute("INSERT INTO credit_ledger (shop_id, entry_type, amount, idempotency_key, actor) VALUES ('x','GRANT',1,'k','m')")

    res = MonitorAgent().run(ctx)
    [report] = _drafts(conn, "status_report")
    assert res.drafted == [report.id]
    assert report.status == "PENDING" and "Delivered today: 1" in report.body
    # Same numbers again: no duplicate report.
    assert MonitorAgent().run(ctx).drafted == []
    ctx.ro.close()


def test_monitor_flags_attention(chat, workers, photo, conn, settings):
    _deliver(chat, workers, photo)
    conn.execute(
        "INSERT INTO events (event_id, shop_id, kind, status, lease_owner, lease_until) VALUES ('stuck', 's', 'text', 'PROCESSING', 'dead', ?)",
        (now_iso(-600),),
    )
    ctx = _ctx(conn, settings)
    MonitorAgent().run(ctx)
    report = _drafts(conn, "status_report")[0]
    assert "ATTENTION" in report.title and "stuck leases: 1 event(s)" in report.body
    ctx.ro.close()


# ---- Content -------------------------------------------------------------------


def test_content_drafts_posts_from_confirmed_fields_only(chat, workers, photo, conn, settings):
    with_text = _deliver(chat, workers, photo)
    image_only = _deliver(chat, workers, photo, text=None)
    run_agents(settings)
    posts = _drafts(conn, "social_post")
    assert len(posts) == 1
    post = posts[0]
    assert post.payload["job_id"] == with_text
    first_lines = post.body.split("\n---")[0].rstrip("\n")
    assert first_lines == "Som tam Thai at Baan Somtum\n60 baht"
    assert post.payload["fields"] == {"shop_name": "Baan Somtum", "menu_name": "Som tam Thai", "price_text": "60 baht"}
    skipped = [r for r in recent_activity(conn, agent="content") if r["result"] == "skipped"]
    assert any(f"job #{image_only}" in r["inputs_summary"] for r in skipped)

    run_agents(settings)  # no duplicates
    assert len(_drafts(conn, "social_post")) == 1


# ---- Ops ------------------------------------------------------------------------


def test_ops_turns_flags_into_issue_drafts_with_spec_rules(chat, workers, photo, conn, settings):
    job_id = _deliver(chat, workers, photo)
    add_flag(conn, "uncertain_outcome", "read timeout after request was sent", job_id=job_id, shop_id="shop-a", severity="error")
    run_agents(settings)
    [issue] = _drafts(conn, "github_issue")
    assert issue.title == f"[ops] uncertain_outcome on job #{job_id}"
    assert "## Rules the fix must respect" in issue.body
    assert load_spec().ref("Delivery") in issue.body and load_spec().ref("Credit rules") in issue.body
    assert "Not a band-aid" in issue.body and "No automatic retry added for uncertain outcomes" in issue.body
    run_agents(settings)
    assert len(_drafts(conn, "github_issue")) == 1


def test_ops_groups_recurring_flags_into_one_issue(conn, settings):
    for i in range(4):
        add_flag(conn, "provider_error", f"503 #{i}")
    run_agents(settings)
    [issue] = _drafts(conn, "github_issue")
    assert issue.title == "[ops] Recurring provider_error: 4 open flags"
    assert len(issue.payload["flag_ids"]) == 4
    run_agents(settings)  # the other flags are covered too: no new tickets
    assert len(_drafts(conn, "github_issue")) == 1


# ---- Orchestrator + the gate ----------------------------------------------------------


def test_orchestrator_plan(conn, settings, chat, workers, photo):
    ctx = _ctx(conn, settings)
    orch = Orchestrator()
    assert orch.plan(orch.survey(ctx)) == ["monitor"]
    _deliver(chat, workers, photo)
    add_flag(conn, "qc_failed", "blank output")
    assert orch.plan(orch.survey(ctx)) == ["monitor", "ops", "content"]
    ctx.ro.close()


def test_agents_never_send_without_human_approval(client, chat, workers, photo, conn):
    spy_calls = []

    class Spy:
        def __init__(self, channel):
            self.channel = channel

        def send(self, c, approval):
            spy_calls.append(approval.id)
            return "spy"

    client.app.state.outbound_adapters = {k: Spy(k) for k in ("status_report", "social_post", "github_issue")}
    _deliver(chat, workers, photo)
    add_flag(conn, "provider_error", "simulated")

    client.post("/admin/agents/run")
    client.post("/admin/agents/run")
    drafts = _drafts(conn)
    assert {a.kind for a in drafts} == {"status_report", "social_post", "github_issue"}
    assert all(a.status == "PENDING" for a in drafts)
    assert spy_calls == [] and _outbox(conn) == 0  # gate held

    post = _drafts(conn, "social_post")[0]
    client.post(f"/admin/approvals/{post.id}/approve")
    assert spy_calls == [post.id]  # only the approved one, only once

    page = client.get("/admin/activity").text
    for agent in ("orchestrator", "monitor", "content", "ops"):
        assert f"<td>{agent}</td>" in page, agent


def test_agents_package_has_no_path_to_outbound():
    """Static guard: agent code never imports the send path."""
    forbidden = {"execute", "default_adapters", "MockOutboxAdapter", "decide"}
    for py in AGENTS_DIR.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names = {a.name for a in node.names}
                assert not (names & forbidden), f"{py.name} imports {names & forbidden}"
    assert not hasattr(AgentContext, "adapters")


def test_every_agent_logs_every_run_even_with_nothing_to_do(chat, workers, photo, conn, settings):
    _deliver(chat, workers, photo)
    add_flag(conn, "provider_error", "simulated")

    def run_and_collect():
        before = conn.execute("SELECT COALESCE(MAX(id), 0) FROM activity_log").fetchone()[0]
        run_agents(settings)
        return conn.execute("SELECT agent, action, result, detail FROM activity_log WHERE id > ?", (before,)).fetchall()

    first = run_and_collect()
    runs = {r["agent"]: r["result"] for r in first if r["action"] == "run"}
    assert runs == {"monitor": "drafted", "ops": "drafted", "content": "drafted"}
    assert {(r["agent"], r["action"]) for r in first} >= {("orchestrator", "plan"), ("orchestrator", "finish")}

    # Nothing new: the orchestrator logs a plan that assigns only the monitor, and the
    # monitor still logs its run (as skipped, since its report is unchanged).
    second = run_and_collect()
    plan = next(r for r in second if r["action"] == "plan")
    assert plan["detail"].startswith("run monitor;")
    assert {r["agent"]: r["result"] for r in second if r["action"] == "run"} == {"monitor": "skipped"}
    finish = next(r for r in second if r["action"] == "finish")
    assert finish["result"] == "skipped" and "nothing was sent" in finish["detail"]


def test_agent_identity_can_never_send(conn):
    from jaew_lite.approvals import ApprovalQueue, NotApproved, decide, default_adapters, execute

    aid = ApprovalQueue(conn).draft(kind="social_post", agent="content", title="t", body="b")
    decide(conn, aid, approve=True, actor="admin")
    for agent in ("content", "monitor", "ops", "orchestrator"):
        with pytest.raises(NotApproved, match="not a human"):
            execute(conn, aid, default_adapters(), actor=agent)
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    execute(conn, aid, default_adapters(), actor="admin")
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
