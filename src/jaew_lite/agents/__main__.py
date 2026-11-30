"""`python -m jaew_lite.agents`: run the agent team once and print what was drafted."""

from jaew_lite.agents import run_agents
from jaew_lite.config import get_settings
from jaew_lite.db import init_db


def main() -> int:
    settings = get_settings()
    init_db(settings.database_path)
    summary = run_agents(settings)
    if summary.error:
        print(f"agents did not run: {summary.error}")
        return 1
    print(f"plan: {' -> '.join(summary.plan)}")
    for r in summary.results:
        print(f"  {r.agent}: drafted {r.drafted or 'nothing new'}")
    print("Review drafts at /admin/approvals. Nothing is sent until a human approves it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
