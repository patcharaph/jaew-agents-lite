"""`python -m jaew_lite` — run the app locally.

Later milestones start the worker threads from here too, so this stays the one documented command.
"""

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "jaew_lite.main:app",
        host=os.environ.get("JAEW_HOST", "127.0.0.1"),
        port=int(os.environ.get("JAEW_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
