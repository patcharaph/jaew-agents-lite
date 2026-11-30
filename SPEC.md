# SPEC.md — master spec (stub)

> **Every agent, contributor, and doc in this repo reads this file before acting.**
> Fix problems in line with these whole-product rules instead of patching only the symptom in front of you.
>
> Status: **stub (milestone 1)**. Sections will be filled in as the milestones land.

## 1. What this product is / is not

- **Is:** a locally runnable *architecture demo* of an AI food-photo assistant. A small shop sends one real photo, an AI edit makes it ready to post, and a credit ledger tracks usage. Around it, a team of agents watches the app and drafts work for a human to approve.
- **Is not:** the production product. No production code, prompts, glossaries, pricing, customer data, or URLs. No real LINE connection: a mock chat page stands in for it.

## 2. Two layers (never collapse them)

- **Layer 1 — the app.** One linear pipeline per job: one photo in, one edited image out. When checks pass, auto-delivery is the normal path.
- **Layer 2 — the agent team.** Orchestrator, Monitor, Content and Ops agents work *around* the app. They draft work but never act on the outside world directly.

## 3. Credit rules

- The ledger is append-only (`GRANT`, `RESERVE`, `CONSUME`, `RELEASE`). A balance row is never updated in place.
- **There is no model call before the shop confirms the cost.**
- Credits are reserved on confirm, consumed on successful delivery, and released on failure.
- Every reserve carries an idempotency key, so a double-tap cannot reserve twice.
- All credit amounts are **demo** values, not production pricing.

## 4. Delivery

- Auto-delivery after the auto-checks pass is the default.
- `review_before_send` (incident mode, off by default) holds finished jobs in `QC_PENDING` for a human.
- If the AI outcome is uncertain (for example, a timeout after the request was sent), the job is not retried blindly. It fails and is flagged for a human.

## 5. Text and claims

- Overlay text and captions come **only from fields the shop confirmed** (shop, menu, price).
- Never invent copy, claims, or metrics.

## 6. Approval gate

- **Every Layer 2 outbound action** goes to the approval queue: a post, a message, a GitHub issue, an email.
- Until a human approves it in the admin UI, it has no side effect.
- Every agent action is written to the activity log. The log never contains secrets.

## 7. Never add

- Real prompts, glossaries, or system instructions
- Real pricing, credit packs, or unit economics
- Payments, PromptPay, payment QR, slip upload, or slip verification
- Real customer data, shop photos, production URLs, or secrets
- Real LINE channel tokens
- Committed API keys. Only `.env.example`, with blank placeholders.
- A marketing site, or a second cloud/AI provider abstraction
