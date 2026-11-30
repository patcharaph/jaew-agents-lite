"""The approval gate (SPEC.md §6).

Agents can only *draft*: their single write path for outbound work is
`ApprovalQueue.draft`, which inserts a PENDING row. They are never given an
outbound adapter.

Anything leaving the system goes through `execute`, which refuses unless the row
is APPROVED. It flips APPROVED to SENT and performs the send in the same
transaction, so an approval is sent at most once and a failed send never leaves
a row marked SENT.

The admin approve action is the only caller of `execute`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Protocol

from jaew_lite.activity import log_activity
from jaew_lite.db import now_iso, tx
from jaew_lite.redact import redact

KINDS = ("status_report", "social_post", "github_issue")

# Layer 2 agent identities. They may draft, but they can never be the actor that sends.
AGENT_NAMES = frozenset({"orchestrator", "monitor", "content", "ops"})


class NotApproved(Exception):
    pass


@dataclass(frozen=True)
class Approval:
    id: int
    kind: str
    agent: str
    title: str
    body: str
    payload: dict[str, Any]
    status: str
    decided_by: str | None
    decision_reason: str | None
    created_at: str

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Approval:
        return cls(
            id=r["id"], kind=r["kind"], agent=r["agent"], title=r["title"], body=r["body"],
            payload=json.loads(r["payload"]), status=r["status"], decided_by=r["decided_by"],
            decision_reason=r["decision_reason"], created_at=r["created_at"],
        )


class ApprovalQueue:
    """The only thing an agent can do with outbound work: propose it."""

    def __init__(self, conn: sqlite3.Connection, log_suffix: str = "") -> None:
        self._conn = conn
        self._suffix = f" {log_suffix}" if log_suffix else ""

    def draft(
        self,
        *,
        kind: str,
        agent: str,
        title: str,
        body: str,
        payload: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
        inputs: str = "",
    ) -> int | None:
        """Insert a PENDING draft. Returns its id, or None if `dedupe_key` was already drafted."""
        if kind not in KINDS:
            raise ValueError(f"unknown approval kind {kind!r}")
        with tx(self._conn):
            row = self._conn.execute(
                """
                INSERT INTO approvals (kind, agent, title, body, payload, dedupe_key)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (dedupe_key) DO NOTHING
                RETURNING id
                """,
                (kind, agent, redact(title, 200), redact(body, 8000),
                 json.dumps(payload or {}, ensure_ascii=False), dedupe_key),
            ).fetchone()
            if row is None:
                log_activity(self._conn, agent, f"draft {kind}", "skipped", inputs=inputs,
                             detail=f"already drafted ({dedupe_key}){self._suffix}")
                return None
            log_activity(self._conn, agent, f"draft {kind}", "drafted", inputs=inputs,
                         detail=f"{title}{self._suffix}", approval_id=row["id"])
            return row["id"]


def get_approval(conn: sqlite3.Connection, approval_id: int) -> Approval | None:
    r = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
    return Approval.from_row(r) if r else None


def list_approvals(conn: sqlite3.Connection, status: str | None = None, limit: int = 200) -> list[Approval]:
    if status:
        rows = conn.execute("SELECT * FROM approvals WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit))
    else:
        rows = conn.execute("SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (limit,))
    return [Approval.from_row(r) for r in rows]


def decide(conn: sqlite3.Connection, approval_id: int, *, approve: bool, actor: str, reason: str = "") -> bool:
    """A human decision. Only PENDING rows can be decided. Rejections need a reason."""
    reason = reason.strip()
    if not approve and len(reason) < 3:
        raise ValueError("a rejection needs a reason")
    status = "APPROVED" if approve else "REJECTED"
    with tx(conn):
        cur = conn.execute(
            """
            UPDATE approvals SET status = ?, decided_by = ?, decision_reason = ?, decided_at = ?, updated_at = ?
             WHERE id = ? AND status = 'PENDING'
            """,
            (status, actor, reason or None, now_iso(), now_iso(), approval_id),
        )
        if cur.rowcount != 1:
            return False
        a = get_approval(conn, approval_id)
        assert a is not None
        log_activity(conn, f"human:{actor}", f"{'approve' if approve else 'reject'} {a.kind}",
                     status.lower(), inputs=f"approval #{a.id} from {a.agent}", detail=reason or a.title,
                     approval_id=a.id)
    return True


# ---- outbound adapters (all mocked in this demo) ----------------------------


class OutboundAdapter(Protocol):
    channel: str

    def send(self, conn: sqlite3.Connection, approval: Approval) -> str: ...


class MockOutboxAdapter:
    """Records what would have been sent. No network, ever."""

    def __init__(self, channel: str) -> None:
        self.channel = channel

    def send(self, conn: sqlite3.Connection, approval: Approval) -> str:
        conn.execute(
            "INSERT INTO outbox (approval_id, channel, title, body) VALUES (?, ?, ?, ?)",
            (approval.id, self.channel, approval.title, approval.body),
        )
        return f"recorded in mock {self.channel} outbox"


def default_adapters() -> dict[str, OutboundAdapter]:
    """kind -> adapter. A real GitHub/social adapter would slot in here, behind the same gate."""
    return {
        "status_report": MockOutboxAdapter("team-inbox"),
        "social_post": MockOutboxAdapter("social"),
        "github_issue": MockOutboxAdapter("github-issues"),
    }


def execute(
    conn: sqlite3.Connection, approval_id: int, adapters: dict[str, OutboundAdapter], *, actor: str
) -> str:
    """Perform the outbound action for an APPROVED item, exactly once. Humans only."""
    if actor.split(":", 1)[0] in AGENT_NAMES or actor.startswith("manual:"):
        raise NotApproved(f"{actor!r} is not a human approver; agents can only draft")
    try:
        with tx(conn):
            cur = conn.execute(
                "UPDATE approvals SET status = 'SENT', sent_at = ?, updated_at = ? WHERE id = ? AND status = 'APPROVED'",
                (now_iso(), now_iso(), approval_id),
            )
            if cur.rowcount != 1:
                a = get_approval(conn, approval_id)
                raise NotApproved(f"approval #{approval_id} is {a.status if a else 'missing'}, not APPROVED")
            a = get_approval(conn, approval_id)
            assert a is not None
            result = adapters[a.kind].send(conn, a)
            conn.execute("UPDATE approvals SET send_result = ? WHERE id = ?", (result, approval_id))
            log_activity(conn, f"human:{actor}", f"send {a.kind}", "approved",
                         inputs=f"approval #{a.id}", detail=result, approval_id=a.id)
            return result
    except NotApproved:
        raise
    except Exception as exc:
        with tx(conn):
            conn.execute(
                "UPDATE approvals SET status = 'SEND_FAILED', send_result = ?, updated_at = ? WHERE id = ? AND status = 'APPROVED'",
                (redact(f"{type(exc).__name__}: {exc}", 300), now_iso(), approval_id),
            )
            log_activity(conn, f"human:{actor}", "send", "error", inputs=f"approval #{approval_id}",
                         detail=f"{type(exc).__name__}: {exc}", approval_id=approval_id)
        raise
