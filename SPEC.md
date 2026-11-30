# SPEC.md — master spec

> **Every agent, contributor, and doc in this repo reads this file before acting.**
> Fix problems in line with these whole-product rules, not by patching only the symptom in front of you.
> If a change would break a rule here, change the rule first, in a reviewed PR, or don't make the change.
>
> The agents load this file on every run and **refuse to run** if it is missing or if a numbered section below is missing (`jaew_lite/agents/base.py`). Every draft is stamped with this file's hash.

## 1. What this product is / is not

- **Is:** a locally runnable *architecture demo* of an AI food-photo assistant. A small shop sends one real photo of a dish, an AI edit makes it ready to post, and an append-only credit ledger tracks usage. Around that app, a small team of agents watches the system and drafts work for a human to approve.
- **Is not:** the production product it is inspired by. This repo contains no production code, prompts, glossaries, pricing, customer data, photos, URLs, or secrets.
- **Channel:** a mock chat page stands in for LINE, and there is no live LINE webhook. The mock chat writes to the same intake queue a webhook would.
- **AI:** behind one small interface (`ImageEditor`, `TextModel`). The default is a deterministic mock with no network. An optional OpenRouter adapter is used only when a key is configured.

## 2. Two layers (never collapse them)

- **Layer 1, the app.** One linear pipeline per job: one photo in, one edited image out.
  `intake → queue → worker → image check → style + confirm → reserve credits → AI edit → post-process + auto-check → caption → deliver (capture) or fail (release)`.
  Auto-delivery after checks pass is the normal path. There is no swarm of agents inside a customer job.
- **Layer 2, the agent team.** An Orchestrator, Monitor, Content, and Ops agent work *around* the app.
  - They read the database through a read-only connection.
  - They write only drafts (to the approval queue) and activity-log lines.
  - They never change jobs or credits, and never act on the outside world directly.
- Chat replies and AI generation run on **separate loops**, so a slow model call never blocks a chat reply.

## 3. Credit rules

- The ledger is **append-only**, with four entry types: `GRANT`, `RESERVE`, `CONSUME`, `RELEASE`.
  - Balances are derived from the rows and are never stored or edited in place. Database triggers reject `UPDATE`/`DELETE`.
- **No model call happens before the shop confirms the cost.** A job reaches `QUEUED` only after Confirm, and the generation loop only claims `QUEUED` jobs.
- A job's credits move as follows:
  - `RESERVE` on confirm.
  - Then `CONSUME` on successful delivery, **or** `RELEASE` on failure, rejection, or cancel. Never both.
- Every entry has an idempotency key. A double-tap, retry, or re-sent event cannot reserve, capture, or release twice.
- Balance checks and writes happen in one write transaction, so concurrent confirms cannot overspend.
- All amounts are **demo** values (`pricing.py`), not production pricing. Demo credits come only from the one-time trial grant, or from an admin grant with a required reason.

## 4. Delivery

- **Normal path:** after auto-checks pass, deliver automatically and capture credits in the same transaction.
- **Review-before-send** (incident mode, off by default, switchable at runtime in admin): finished jobs wait in `QC_PENDING` with credits still reserved. A human approves the job (which delivers it and captures credits) or rejects it (which refunds).
- **Retries:** at most **one** retry, and only on a *known*, retryable provider failure, such as a connect error, 429, or 5xx.
- **Uncertain outcome:** if the request may have been processed and we don't know the result (a read timeout, a dropped connection, or a worker that died mid-call), **do not retry blindly**. Fail the job, release the credits, set `needs_human`, and write a flag.
- **Auto-checks before delivery:** the output opens, is 1080×1350 (4:5), is not blank, and is under the preview size cap. Don't loosen a check just to make a failing job pass.
- Every failure tells the shop, releases credits, and writes a flag that the Monitor and Ops agents can see.

## 5. Text and claims

- Overlay text, captions, and social posts use **only fields the shop typed and confirmed**: shop name, menu, price. They are stored verbatim.
- Never invent copy, prices, discounts, health claims, rankings, or metrics.
  - A caption that introduces a number the shop didn't confirm is dropped.
  - A job with no confirmed fields gets no caption and no post.
- Portfolio and case-study numbers stay as `[TODO: real metrics]` until real, verified figures exist.

## 6. Approval gate

- **Every Layer 2 outbound action** goes to the approval queue first. That covers a social post, a status report to the team, a GitHub issue, an email, and a message to a shop.
- Until a human approves it in admin, it has **no side effect**. Agents are not given outbound adapters. Only the admin Approve action can call `execute()`, which sends an approved item at most once.
- A rejection needs a reason, and a decided item cannot be decided again.
- Agents may only *draft*, through `ApprovalQueue.draft()`. `execute()` refuses an agent identity as the actor, and only a human's Approve in admin sends.
- Every agent action is written to the activity log: the orchestrator's plan, each draft (or skipped duplicate), each specialist's run (including "nothing new"), each error, and each human decision and send. A log line records time, agent, action, inputs summary, result and the `SPEC.md` hash. The log and the drafts pass through redaction and never contain secrets.
- **`/admin` must never be public without `JAEW_ADMIN_PASSWORD`.**
  - Without a password it answers direct loopback requests only, and proxied requests are refused.
  - The server refuses to bind a non-loopback host.
  - A blank value counts as unset.

## 7. Never add

- Real prompts, glossaries, or system instructions from any production system
- Real pricing, credit packs, or unit economics
- Payments, PromptPay, payment QR codes, slip upload, or slip verification
- Real customer data, real shop photos, production URLs, or secrets
- Real LINE channel tokens, or a live LINE webhook (not needed for this demo)
- Committed API keys. Ship only `.env.example` with blank placeholders. `.env` is git-ignored, and `tests/test_no_secrets.py` enforces this.
- A marketing site, video, a second cloud provider, or a second AI-provider abstraction
- An agent with write access to jobs or credits, or an agent that can send without approval
- A way to reach `/admin` from outside localhost without `JAEW_ADMIN_PASSWORD`
