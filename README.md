# jaew-agents-lite

Multi-agent AI food-photo assistant on LINE — demo of AI pipeline + agent orchestration with human approval (Python, FastAPI).

> **Status: milestone 1 (scaffold).** Only the app skeleton, settings, SQLite setup and a health endpoint exist so far. Progress is tracked in issue #1.

This is a portfolio / architecture demo. It is inspired by a real production LINE food-photo assistant (Jaew Jad Jaan — แจ๋วจัดจาน), but **no production code, prompts, or pricing are in this repo**. Read [`SPEC.md`](SPEC.md) for the product and architecture rules that every agent and contributor follows.

## Run locally

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 for you if it is missing.

```bash
uv sync                       # create .venv from uv.lock
uv run python -m jaew_lite    # start the app on http://127.0.0.1:8000
# or: uv run uvicorn jaew_lite.main:app --reload
```

Then open <http://127.0.0.1:8000/healthz>. The SQLite database is created and migrated automatically at `data/jaew.db` on startup.

No `.env` is needed. To override the defaults, copy `.env.example` to `.env`. `.env` is git-ignored, so never commit it.

## Tests

```bash
uv run pytest
```

No API key is required.

## Secret scan

`tests/test_no_secrets.py` runs with `pytest`. It fails if a `.env` file is tracked or if a key-shaped string appears in any tracked file. For a deeper scan of the full git history with the free [gitleaks](https://github.com/gitleaks/gitleaks) CLI:

```bash
gitleaks git -v .
```

## Layout

```
src/jaew_lite/
  config.py     settings (pydantic-settings, .env)
  db.py         SQLite connection + forward-only migrations
  main.py       FastAPI app factory, /healthz
  __main__.py   `python -m jaew_lite`
tests/
SPEC.md         master spec — read first
```

_Architecture diagram, design decisions and case study: coming in milestone 8._
