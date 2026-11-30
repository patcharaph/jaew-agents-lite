# jaew-agents-lite

[![CI](https://github.com/patcharaph/jaew-agents-lite/actions/workflows/ci.yml/badge.svg)](https://github.com/patcharaph/jaew-agents-lite/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A multi-agent AI food-photo assistant: a demo of an **AI application pipeline**, **agent orchestration**, and a **human approval gate**. Built with Python, FastAPI and SQLite, and runnable locally with one command.

## What this is, and why it exists

This is a **portfolio / architecture demo**. It shows three things working together:

1. **An AI application pipeline.** A shop sends a food photo, which goes through intake → durable queue → worker → image checks → style + confirm → credit reserve → model call → post-process + auto-check → caption → delivery (or refund).
2. **A multi-agent layer around the app.** An Orchestrator plans the work, and Monitor, Content and Ops specialists act on it. All of them read a shared master spec ([`SPEC.md`](SPEC.md)) before acting.
3. **A human-in-the-loop approval gate.** Agents can draft posts, status reports and GitHub issues, but **nothing leaves the system until a human approves it** in the admin UI.

It is **inspired by a real production LINE bot**, Jaew Jad Jaan (แจ๋วจัดจาน), where small food shops send a real photo and an AI edit makes it ready to post. This repo shows that product's *architecture and operating model* only. **No production code, prompts, pricing, customer data, or secrets are in this repo.** Credit amounts are demo values, LINE is replaced by a mock chat page, and the default AI provider is a deterministic mock that needs no key.

> Rules every agent and contributor follows: **[SPEC.md](SPEC.md)**.

> **Security:** `/admin` grants credits and approves outbound actions. **Never expose it without `JAEW_ADMIN_PASSWORD`.** See [Security](#security).

## Screenshots

All screenshots come from `python -m jaew_lite.demo` with the mock provider and synthetic images. No real shops or photos are shown.

| Mock chat (stands in for LINE) | Approval queue: agent drafts wait for a human |
|---|---|
| <img src="docs/screenshots/mock-chat.png" alt="Mock chat: style, text, confirm screen with demo cost, delivered 4:5 image with caption" width="360"> | <img src="docs/screenshots/approval-queue.png" alt="Approval queue listing a social post draft and a GitHub issue draft, both pending"><br><br><img src="docs/screenshots/approval-issue-draft.png" alt="Ops agent GitHub issue draft with evidence, SPEC rules and not-a-band-aid checklist, with Approve and Reject buttons"> |

| Admin: jobs + open flags | Admin: job detail with ledger |
|---|---|
| <img src="docs/screenshots/admin-jobs.png" alt="Jobs list with a delivered job and a failed job flagged needs-human"> | <img src="docs/screenshots/admin-job-detail.png" alt="Job detail: input photo, 4:5 output with text band, confirmed text, RESERVE and CONSUME entries"> |

| Activity log: every agent step and human decision | Credits: append-only ledger |
|---|---|
| <img src="docs/screenshots/activity-log.png" alt="Activity log with orchestrator plan, monitor/ops/content drafts and runs, and the human approval and send"> | <img src="docs/screenshots/admin-credits.png" alt="Credits page: add demo credits form with required reason, balances, ledger"> |

## Architecture

```mermaid
flowchart LR
  subgraph layer1 [Layer 1 - App pipeline: one photo, one job]
    Chat[Mock chat / webhook] --> Intake[Event intake<br/>idempotent event_id]
    Intake --> Q[Durable queue<br/>leased claims]
    Q --> Check[Image check<br/>Pillow, no model]
    Check --> Confirm[Style + confirm<br/>no model call before this]
    Confirm --> Reserve[RESERVE credits]
    Reserve --> AI[AI edit interface<br/>mock or OpenRouter]
    AI --> Post[4:5 post-process<br/>+ auto-check + optional text]
    Post --> Cap[Caption<br/>confirmed fields only]
    Cap --> Deliver{Deliver + CONSUME<br/>or FAILED + RELEASE}
    Deliver -->|failure| Flags[(flags)]
  end
  subgraph layer2 [Layer 2 - Agent team: drafts only]
    Spec[SPEC.md] --> Orch[Orchestrator]
    Orch --> Mon[Monitor<br/>read-only metrics]
    Orch --> Content[Content<br/>post drafts]
    Orch --> Ops[Ops<br/>issue drafts]
    Mon --> Gate[Approval queue]
    Content --> Gate
    Ops --> Gate
    Gate --> Human[Human approve / reject<br/>in admin]
    Human -->|approved only| Out[Outbound adapter<br/>mock outbox]
  end
  Deliver -.-> Mon
  Flags -.-> Ops
  Deliver -.-> Content
```

Job lifecycle:

```mermaid
stateDiagram-v2
  [*] --> DRAFT: photo passes check
  DRAFT --> AWAITING_CONFIRM: style + text chosen
  AWAITING_CONFIRM --> QUEUED: Confirm (RESERVE)
  DRAFT --> CANCELLED
  AWAITING_CONFIRM --> CANCELLED
  QUEUED --> GENERATING: generation loop claims (lease)
  GENERATING --> SENDING: auto-check passed
  GENERATING --> QC_PENDING: review-before-send ON
  QC_PENDING --> SENDING: human approves
  SENDING --> DELIVERED: CONSUME
  GENERATING --> FAILED: RELEASE + flag
  QC_PENDING --> FAILED: human rejects (RELEASE)
```

## Run it locally

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 for you if it is missing. No API key or `.env` is required.

```bash
git clone https://github.com/patcharaph/jaew-agents-lite.git
cd jaew-agents-lite
uv sync                          # create .venv from uv.lock

uv run python -m jaew_lite.demo  # optional: seed a delivered job, a failed job, and agent drafts
uv run python -m jaew_lite       # API + chat loop + generation loop in one process
```

The database (`data/jaew.db`) is created and migrated automatically on startup. Then open:

| URL | What |
|---|---|
| <http://127.0.0.1:8000/chat/demo-shop> | Mock chat (stands in for LINE) |
| <http://127.0.0.1:8000/admin/jobs> | Jobs, review queue, open flags |
| <http://127.0.0.1:8000/admin/credits> | Balances, append-only ledger, "add demo credits" (reason required) |
| <http://127.0.0.1:8000/admin/approvals> | Approval queue for agent drafts |
| <http://127.0.0.1:8000/admin/activity> | Activity log + **Run agents now** |
| <http://127.0.0.1:8000/admin/outbox> | What was "sent" after approval (mock channels) |
| <http://127.0.0.1:8000/healthz> | Health, schema version, active provider |

Alternatives: `uv run uvicorn jaew_lite.main:app --reload` (the workers start inside the app, too), and `uv run python -m jaew_lite.agents` to run the agent team once from the CLI.

By default the app listens on `127.0.0.1`. `python -m jaew_lite` refuses to bind any other host unless `JAEW_ADMIN_PASSWORD` is set (see [Security](#security)).

### A two-minute walkthrough

1. In the **mock chat**, send any food photo (JPG/PNG, at least 480px on the short side). You get 10 **demo** credits on first use.
2. Pick a style, then **Add text** and type `Baan Somtum | Som tam Thai | 60 baht`. The confirm screen shows the demo cost and your balance. **Confirm**.
3. A few seconds later the edited 4:5 image arrives with a caption built only from your text. The **Credits** page shows `RESERVE` then `CONSUME`.
4. To see the failure path, restart with `JAEW_MOCK_FAILURE=uncertain`. A confirmed job fails without a retry, the credits are `RELEASE`d, and a flag appears in **Jobs**.
5. Open **Activity** and click **Run agents now**. Drafts appear in **Approvals**: a status report, a social post and a GitHub issue draft. The **Outbox** stays empty until you click **Approve & send**.
6. Turn on **Settings → Review before send**. New jobs now wait in `QC_PENDING` until you approve or reject them.

### Tests

```bash
uv run pytest
```

No test needs an API key or network access. CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs `uv sync --locked` and `uv run pytest` on Python 3.12 for every PR. Highlights:

- **Credit ledger:** reserve → capture, reserve → refund, double-confirm idempotency (at both the intake and ledger level), concurrent confirms can't overspend, and the ledger is append-only (`tests/test_credits.py`, `tests/test_confirm_flow.py`).
- **Uncertain AI failure:** it is never retried, and a stale `GENERATING` lease is failed for a human instead of being re-run (`tests/test_pipeline.py`).
- **Approval gate:** drafts are never sent before approval, an approved draft is sent exactly once, a failed send is not marked sent, agents have no import path to the sender, the send path refuses agent identities, two agent runs produce zero sends, and every agent run is logged (`tests/test_approval_gate.py`, `tests/test_agents.py`).
- **Admin exposure:** with no password, `/admin` refuses non-loopback and proxied requests, a blank `JAEW_ADMIN_PASSWORD=` counts as unset, and the server refuses a public bind (`tests/test_admin_exposure.py`).
- **Full mock-chat flow:** photo → style → text → confirm → delivered image, plus credits (`tests/test_pipeline.py`).

## Configuration

Everything is optional. See [`.env.example`](.env.example), and copy it to `.env` to override. `.env` is git-ignored.

| Variable | Default | Purpose |
|---|---|---|
| `JAEW_DATABASE_PATH` | `data/jaew.db` | SQLite file |
| `JAEW_MEDIA_DIR` | `data/media` | Uploaded and generated images |
| `JAEW_AI_PROVIDER` | `mock` | `mock` or `openrouter` |
| `OPENROUTER_API_KEY` | *(blank)* | Used only if the provider is `openrouter`. Without it, the app falls back to mock |
| `JAEW_MOCK_FAILURE` | `none` | Demo fault injection: `known`, `known_once`, `uncertain` |
| `JAEW_REVIEW_BEFORE_SEND` | `false` | Default for incident mode (also switchable in admin) |
| `JAEW_ADMIN_PASSWORD` | *(blank)* | HTTP Basic auth for `/admin` (user `admin`). **Required before `/admin` is reachable from anything but localhost.** Blank means local-only |
| `JAEW_HOST` / `JAEW_PORT` | `127.0.0.1` / `8000` | Bind address for `python -m jaew_lite`. A non-loopback host requires `JAEW_ADMIN_PASSWORD` |
| `JAEW_AGENTS_INTERVAL_SECONDS` | `0` | Run the agent team periodically (0 = manual only) |
| `JAEW_FONT_PATH` | *(none)* | A TTF with Thai glyphs (e.g. Noto Sans Thai) to render Thai text on images |

## Design decisions

**Credit reserve / capture / refund, not "decrement balance".**
A model call can take tens of seconds and can fail, time out, or be rejected by a human reviewer after the shop has already confirmed. If you just decrement a balance, you have to choose between charging before you know the result (and writing ad-hoc refunds later) and charging after (and letting two confirms both pass the balance check). Here the ledger is append-only:
- `RESERVE` holds the credits at confirm time.
- `CONSUME` captures them in the same transaction as delivery.
- `RELEASE` returns them on any failure.

Balances are derived from the rows, so every credit has an audit trail. Idempotency keys (`job:<id>:reserve`) make double-taps and retried events harmless. Every check-then-write runs under `BEGIN IMMEDIATE`, so concurrent confirms can't overspend.

**A durable queue and worker, not a model call in the request thread.**
The webhook (or the mock chat) only *records* the event, with an idempotent `event_id`, and returns. Workers claim rows with a time-limited lease, using a single `UPDATE … RETURNING`, which is SQLite's equivalent of `SKIP LOCKED`. If a worker crashes, its lease expires and the work is visible instead of lost. Chat replies and AI generation run on **separate loops**, so a 60-second image edit never delays "got your photo". A model call made in the request thread would hold the connection open, hit platform timeouts, and lose the job on any restart.

**Known vs. uncertain AI failures.**
A connect error or a 503 means nothing was produced, so one retry is safe. A read timeout *after* the request was sent is different: the provider may have generated, and billed for, an image we never received, and retrying could double-generate. Those jobs fail immediately, release the credits, and are flagged `needs_human`. An expired `GENERATING` lease (a worker that died mid-call) is treated the same way.

**An approval gate on agent output.**
Agents are useful for noticing things and drafting the response. They are risky when they act directly: posting off-brand copy, spamming the team, or filing duplicate tickets. So the agents' only write path is `ApprovalQueue.draft()`. They read the database through a read-only connection and are never given an outbound adapter, A test fails if agent code imports the send path, and `execute()` itself refuses an agent identity as the actor. The admin's **Approve** is the only caller of `execute()`, which flips `APPROVED → SENT` and sends in one transaction, so an approval is sent at most once. Every step lands in the activity log with secrets redacted: the orchestrator's plan, each draft, each specialist's run (including "nothing new"), and each human decision and send.

**A shared `SPEC.md` instead of band-aid fixes.**
When an agent, or a person, sees a failure, the tempting fix is local: retry this job, loosen this check, add a discount line to this caption. Each local fix can quietly break a product rule. So every agent loads `SPEC.md` before acting and refuses to run without it, and every draft is stamped with the spec's hash. Ops' issue drafts list *which SPEC rules the fix must respect*, plus a "not a band-aid" checklist. Recurring flags become one issue about the pattern, not N symptom tickets.

**Confirmed text only.**
The image text band, the caption and the social post are built only from fields the shop typed and confirmed. A caption that introduces a number the shop didn't confirm is dropped, and the image still goes out. A job with no confirmed fields gets no post.

## Case study: the production product behind this demo

> This summary describes the real product only at the level of architecture. Numbers are deliberately left as placeholders until verified figures are published. **No metrics here are invented.**

**Problem.** Small food shops (street stalls, family restaurants) need good photos to sell on delivery apps and social media, but they don't have the time, equipment or skills for food photography. They already live in LINE, so a separate app or website is friction.

**Approach.** A LINE bot: the shop sends a real photo of the actual dish, picks a style, optionally adds its own name, menu and price, confirms the credit cost, and gets back an edited image that is ready to post. The real dish is kept as it is; only the light, background and presentation change. A credit ledger tracks usage.

**Architecture split.**
- *Layer 1* is a single, boring, linear pipeline per photo (durable intake, a queue, a worker, checks, reserve, model call, auto-check, delivery or refund) with auto-delivery as the normal path and a review-before-send switch for incidents.
- *Layer 2* is a separate team of agents around the product that monitors, drafts content and files issue drafts, with a human approving every outbound action.

Keeping the two layers apart meant the customer path stayed simple and predictable, while the "smart" work happened where a human could check it.

**What was learned.**
- Treat an uncertain model outcome as uncertain. A blind retry can mean paying twice and confusing the shop.
- Reserve-then-capture credits made refunds a non-event instead of a support ticket.
- "No model call before confirm" removed a whole class of disputes.
- Agents were most useful as drafters with a human gate, not as autonomous actors.
- A single written spec stopped well-meant local fixes from eroding the product rules.

**Results.** `[TODO: real metrics — shops onboarded, photos processed, delivery success rate, median time to deliver, cost per image, share of jobs needing a human]`

## Security

- **`/admin` must not be public without `JAEW_ADMIN_PASSWORD`.** The admin can grant credits, approve or reject jobs held for review, and approve agent drafts for sending. It is protected in three ways:
  - With no password, `/admin` answers **direct loopback requests only** (`127.0.0.1` / `::1`). Requests from other addresses, or with proxy headers (`X-Forwarded-For`, `Forwarded`), get `403`, even if the proxy runs on the same machine.
  - `python -m jaew_lite` **refuses to start** on a non-loopback `JAEW_HOST` unless a password is set.
  - A blank `JAEW_ADMIN_PASSWORD=` (as in `.env.example`) counts as *unset*, never as an empty password.
- Before deploying anywhere reachable, set a strong `JAEW_ADMIN_PASSWORD` and serve over HTTPS. Basic auth sends the password with every request, and the admin forms have no CSRF tokens, so keep `/admin` off the public internet even with a password, if you can (VPN, IP allow-list or SSO proxy).
- The shop-facing mock chat (`/chat`) is intentionally not behind admin auth. It is a demo stand-in for LINE.

## Secret scan

- `tests/test_no_secrets.py` runs with every `pytest` and in CI. It fails if a `.env` file is tracked, if a key-shaped string (OpenRouter/OpenAI-style keys, GitHub tokens, AWS keys, private keys) appears in any tracked file, or if a secret in `.env.example` has a value.
- For a deeper scan of the full git history, use the free [gitleaks](https://github.com/gitleaks/gitleaks) CLI:

  ```bash
  gitleaks git -v .
  ```

- At runtime, the activity log and agent drafts pass through `redact()`, `/healthz` never shows the key, and the key is held as a `SecretStr`.

## Project layout

```
src/jaew_lite/
  main.py            FastAPI app factory, /healthz, worker lifecycle
  config.py          settings (pydantic-settings, .env)
  db.py              SQLite connections, tx(), forward-only migrations
  intake.py          single entry point for webhook + mock chat events
  queue.py           durable event queue with leased claims
  bot.py             chat flow: image check, style, text, confirm (no model calls)
  credits.py         append-only ledger: GRANT / RESERVE / CONSUME / RELEASE
  pricing.py         DEMO credit amounts and styles
  images.py          Pillow input check, 4:5 post-process, text band, auto-check
  providers.py       ImageEditor / TextModel: mock (default) + optional OpenRouter
  pipeline.py        generation: retry policy, deliver + capture, fail + release
  worker.py          chat loop + generation loop (+ optional agents loop)
  approvals.py       approval queue, the gate (execute), mock outbound adapters
  activity.py        activity log
  redact.py          secret redaction for logs and drafts
  agents/            orchestrator, monitor, content, ops (+ SPEC.md loader)
  routes_chat.py     mock chat + /webhook/events
  routes_admin.py    admin: jobs, credits, settings, approvals, outbox, activity
  demo.py            `python -m jaew_lite.demo` seed script
  templates/         Jinja2 pages (no Node, no SPA)
tests/               pytest, no API key needed (CI: .github/workflows/ci.yml)
docs/screenshots/    README screenshots (demo seed, synthetic images)
SPEC.md              master spec: read first
```

## Limitations and next steps

- Single-node SQLite by design, for zero setup. The queue and ledger patterns map directly to Postgres (`FOR UPDATE SKIP LOCKED`, the same append-only ledger).
- The admin is local-only without a password, with Basic auth and no CSRF tokens when a password is set. See [Security](#security).
- Outbound channels are mocks. A real GitHub or social adapter would slot in behind `execute()` and the same gate.
- The OpenRouter adapter is tested against a mocked transport, not the live API. Model names are configurable placeholders.
- The agents are rule-based and deterministic. An LLM could draft text behind the existing `TextModel` interface, still bound by `SPEC.md` and the gate.

## License

[MIT](LICENSE)
