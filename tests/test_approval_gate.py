"""The approval gate: no Layer 2 outbound action happens until a human approves it."""

import pytest

from jaew_lite.activity import recent_activity
from jaew_lite.approvals import (
    ApprovalQueue,
    NotApproved,
    decide,
    execute,
    get_approval,
)
from jaew_lite.redact import redact


class SpyAdapter:
    def __init__(self, channel="spy", fail=False):
        self.channel = channel
        self.sent: list[int] = []
        self.fail = fail

    def send(self, conn, approval):
        if self.fail:
            raise RuntimeError("channel down")
        self.sent.append(approval.id)
        return "spy sent"


def _spies():
    spy = SpyAdapter()
    return spy, {"status_report": spy, "social_post": spy, "github_issue": spy}


def _draft(conn, **kw):
    args = {"kind": "social_post", "agent": "content", "title": "Post", "body": "Hello"} | kw
    return ApprovalQueue(conn).draft(**args)


def _outbox(conn):
    return conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]


def test_pending_draft_cannot_be_sent(conn):
    spy, adapters = _spies()
    aid = _draft(conn)
    assert get_approval(conn, aid).status == "PENDING"
    with pytest.raises(NotApproved):
        execute(conn, aid, adapters, actor="someone")
    assert spy.sent == [] and get_approval(conn, aid).status == "PENDING"


def test_rejected_draft_is_never_sent(conn):
    spy, adapters = _spies()
    aid = _draft(conn)
    with pytest.raises(ValueError):
        decide(conn, aid, approve=False, actor="admin", reason="")  # reason required
    assert decide(conn, aid, approve=False, actor="admin", reason="off-brand tone")
    with pytest.raises(NotApproved):
        execute(conn, aid, adapters, actor="admin")
    assert spy.sent == []
    # A decided item can't be re-decided.
    assert decide(conn, aid, approve=True, actor="admin") is False


def test_approved_draft_is_sent_exactly_once(conn):
    spy, adapters = _spies()
    aid = _draft(conn)
    assert decide(conn, aid, approve=True, actor="admin")
    assert execute(conn, aid, adapters, actor="admin") == "spy sent"
    with pytest.raises(NotApproved):
        execute(conn, aid, adapters, actor="admin")
    assert spy.sent == [aid]
    assert get_approval(conn, aid).status == "SENT"


def test_failed_send_is_not_marked_sent(conn):
    adapters = {k: SpyAdapter(fail=True) for k in ("status_report", "social_post", "github_issue")}
    aid = _draft(conn)
    decide(conn, aid, approve=True, actor="admin")
    with pytest.raises(RuntimeError):
        execute(conn, aid, adapters, actor="admin")
    assert get_approval(conn, aid).status == "SEND_FAILED"
    assert recent_activity(conn)[0]["result"] == "error"


def test_dedupe_key_prevents_duplicate_drafts(conn):
    assert _draft(conn, dedupe_key="post:job:1") is not None
    assert _draft(conn, dedupe_key="post:job:1") is None
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1
    assert [r["result"] for r in recent_activity(conn)] == ["skipped", "drafted"]


def test_admin_flow_blocks_until_approve(client, conn):
    aid = _draft(conn, kind="github_issue", agent="ops", title="Job 7 failed", body="details")
    assert _outbox(conn) == 0
    page = client.get("/admin/approvals").text
    assert "Job 7 failed" in page

    client.post(f"/admin/approvals/{aid}/approve")
    assert get_approval(conn, aid).status == "SENT"
    assert _outbox(conn) == 1
    assert client.post(f"/admin/approvals/{aid}/approve").status_code == 409
    assert _outbox(conn) == 1

    rid = _draft(conn, title="Second")
    assert client.post(f"/admin/approvals/{rid}/reject", data={"reason": ""}).status_code == 422
    client.post(f"/admin/approvals/{rid}/reject", data={"reason": "not now"})
    assert get_approval(conn, rid).status == "REJECTED"
    assert _outbox(conn) == 1

    for url in ["/admin/approvals?status=", f"/admin/approvals/{aid}", "/admin/outbox", "/admin/activity"]:
        assert client.get(url).status_code == 200, url
    activity = client.get("/admin/activity").text
    assert "approve github_issue" in activity and "reject social_post" in activity


def test_sample_draft_button(client, conn):
    client.post("/admin/approvals/sample")
    assert conn.execute("SELECT status FROM approvals").fetchone()[0] == "PENDING"
    assert _outbox(conn) == 0


def test_activity_log_and_drafts_redact_secrets(conn):
    fake = "sk-or-v1-" + "0123456789abcdef" * 2
    _draft(conn, title="leak?", body=f"key was {fake}", inputs=f"token={fake}")
    body = conn.execute("SELECT body FROM approvals").fetchone()[0]
    inputs = recent_activity(conn)[0]["inputs_summary"]
    assert fake not in body and fake not in inputs
    assert "[REDACTED]" in body
    assert redact("Authorization: Bearer abcdefghijklmnopqrstuvwxyz") == "Authorization: [REDACTED]"
