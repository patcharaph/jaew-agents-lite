"""Shared agent plumbing: the master spec, the context an agent gets, and its limits.

Every agent run starts by loading SPEC.md. If the spec is missing, or is missing a
required section, agents refuse to run (fail closed). The spec's hash is stamped on
every draft and log line, so a reviewer can see which rules an agent was working under.

What an agent is given, and what it isn't:

- `ro`: a **read-only** SQLite connection. Writes raise, so no agent can touch jobs
  or credits.
- `queue`: an `ApprovalQueue`. It can propose outbound work, and nothing more.
- `log()`: the activity log.
- **No outbound adapters.** Sending happens only after a human approves, from admin.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from jaew_lite.activity import log_activity
from jaew_lite.approvals import ApprovalQueue

DEFAULT_SPEC_PATH = Path(__file__).resolve().parents[3] / "SPEC.md"

# Sections every agent depends on. Matched against "## <n>. <title>" headings.
REQUIRED_SECTIONS = (
    "What this product is",
    "Two layers",
    "Credit rules",
    "Delivery",
    "Text and claims",
    "Approval gate",
    "Never add",
)


class SpecError(Exception):
    pass


@dataclass(frozen=True)
class Spec:
    path: Path
    text: str
    sha: str
    sections: dict[str, str]  # title -> "§n"

    def ref(self, title_prefix: str) -> str:
        """'Credit rules' -> '§3 Credit rules'."""
        for title, num in self.sections.items():
            if title.startswith(title_prefix):
                return f"{num} {title}"
        raise SpecError(f"SPEC.md has no section starting with {title_prefix!r}")

    @property
    def stamp(self) -> str:
        return f"Checked against SPEC.md @ {self.sha}"


def load_spec(path: Path | None = None) -> Spec:
    if path is None:
        # Repo checkout first; then the working directory (e.g. an installed package run from the repo).
        path = DEFAULT_SPEC_PATH if DEFAULT_SPEC_PATH.exists() else Path.cwd() / "SPEC.md"
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecError(f"cannot read master spec at {path.name}: agents refuse to run without SPEC.md") from exc
    sections = {}
    for m in re.finditer(r"^##\s+(\d+)\.\s+(.+?)\s*$", text, flags=re.MULTILINE):
        sections[m.group(2)] = f"§{m.group(1)}"
    missing = [s for s in REQUIRED_SECTIONS if not any(t.startswith(s) for t in sections)]
    if missing:
        raise SpecError(f"SPEC.md is missing required sections: {missing}")
    return Spec(path=path, text=text, sha=hashlib.sha256(text.encode()).hexdigest()[:12], sections=sections)


@dataclass
class AgentContext:
    spec: Spec
    ro: sqlite3.Connection
    rw: sqlite3.Connection = field(repr=False)
    queue: ApprovalQueue = field(init=False)

    def __post_init__(self) -> None:
        self.queue = ApprovalQueue(self.rw, log_suffix=f"[{self.spec.sha}]")

    def log(self, agent: str, action: str, result: str, *, inputs: str = "", detail: str = "") -> None:
        log_activity(self.rw, agent, action, result, inputs=inputs, detail=f"{detail} [{self.spec.sha}]".strip())


@dataclass
class AgentResult:
    agent: str
    drafted: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Agent:
    name = "agent"

    def run(self, ctx: AgentContext) -> AgentResult:  # pragma: no cover - interface
        raise NotImplementedError
