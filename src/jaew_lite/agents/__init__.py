"""Layer 2: the agent team. Every agent reads SPEC.md first, and every outbound action is a draft.

See SPEC.md (Approval gate) and `jaew_lite.approvals`.
"""

from jaew_lite.agents.orchestrator import Orchestrator, RunSummary, run_agents

__all__ = ["Orchestrator", "RunSummary", "run_agents"]
