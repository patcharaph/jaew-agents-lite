"""`python -m jaew_lite` — run the app locally.

Later milestones start the worker threads from here too, so this stays the one documented command.
"""

import os

import uvicorn

from jaew_lite.config import LOOPBACK_HOSTS, get_settings


def main() -> None:
    host = os.environ.get("JAEW_HOST", "127.0.0.1")
    if host not in LOOPBACK_HOSTS and get_settings().admin_password is None:
        # /admin must not be public without a password. Refuse rather than warn.
        raise SystemExit(
            f"Refusing to listen on {host}: set JAEW_ADMIN_PASSWORD first. "
            "Without it, /admin (credits, approvals) would be open to anyone who can reach this host."
        )
    uvicorn.run("jaew_lite.main:app", host=host, port=int(os.environ.get("JAEW_PORT", "8000")))


if __name__ == "__main__":
    main()
