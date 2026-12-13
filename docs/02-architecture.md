# 2. Architecture

## Overview

```
              ┌──────────────── Channels (simulated) ────────────────┐
  customer ──►│ web chat (text + voice) · WhatsApp · SMS · email · call │◄── outbox (nothing leaves the box)
              └───────────────┬───────────────────────────────────────┘
                              ▼
  POST /api/chat ──► agent.handle_message
                       │ 1. pre-checks (regex, no LLM): opt-out / human request / abuse;
                       │    plainly stated facts saved, so contradictions are always caught
                       │ 2. LLM tool loop (Claude Opus 5.5, effort low)
                       │      system = [static prompt + catalog digest (cached)] + [lead memory]
                       │      tools  = 14 business tools  ──► pricing engine, KB, CRM, booking, payment
                       │ 3. guardrail check on the reply ─► one automatic rewrite ─► block + escalate
                       │ 4. fallback chain: Opus → Sonnet → degraded rule-based responder
                       │    (LLM_PROVIDER=groq: gpt-oss-120b → gpt-oss-20b → qwen3.8-27b → degraded)
                       ▼
                    reply saved (with trace) ──► background analysis (Haiku)
                                                   intent · sentiment · objections · disposition · lost reason
                                                   ──► lead score (logistic model) ──► follow-up plan
  scheduler thread (every 30 s)
     ├─ followup.run_due: re-check consent, quiet hours and stop rules ─► compose (Haiku) ─► guardrail ─► send
     └─ 19:00 local: reporting.generate_daily_report ─► markdown/html ─► outbox / email / Slack
  dashboard ──► /api/dashboard (metrics + insights) · human inbox · quality review · control panel
```

One FastAPI process holds the API, the static UI and the scheduler thread. State lives in SQLite (WAL mode), with a short-lived connection per operation. Each piece has a production swap: Postgres for SQLite, a job queue for the thread, a WhatsApp BSP or Twilio for the outbox. None of these changes the agent code.

## Components (app/)

| Module | Responsibility |
|---|---|
| `catalog.py` | Loads `data/catalog.json` (hot-reload). **Deterministic pricing engine**: sizing from the bill, subsidy, line items, discount rules (with the 5% cap), EMI, savings (conservative: never more than the current bill), payback, survey slots. |
| `kb.py` | BM25 retrieval over `data/kb/*.md` plus sections **generated from the catalog**, so prices in answers can never drift from prices in quotes. |
| `llm.py` | Gateway. Fallback chain, failure injection, refusal handling (server-side fallbacks enabled), daily spend cap, and per-call logging of tokens, cost, latency and cache hits. |
| `groq_adapter.py` | Used when `LLM_PROVIDER=groq` (free tier). Translates the Claude-style request (system blocks, `tool_use` / `tool_result`, tool schemas, structured output) to Groq's OpenAI-compatible API and the reply back, so nothing else changes. Handles Groq's per-minute rate limits and re-samples malformed tool calls. |
| `agent.py` | The conversation turn: pre-checks, a fact safety net, tool loop, guardrail rewrite, chat-ready formatting, degraded fallback, trace. The safety net saves facts a customer states plainly (ownership, city, a bill) before the model runs, so a contradiction is parked and the model is told to ask, even if it forgets to call `update_lead_profile`. |
| `tools.py` | 14 tools. Each is validated, persisted to `tool_calls` and never raises. An external failure returns a *recovery hint* the model uses ("calendar is down; offer a callback"). |
| `guardrails.py` | Regex detectors (opt-out, human request, abuse, PII) and reply checks: every money amount must be **grounded** in tool output or the catalog (±2.5%); no discount above 5% unless approved; no price-matching; no subsidy guarantee. |
| `degraded.py` | Rule-based responder using the same tools. Handles all mandatory cases when no LLM is available. |
| `leads.py` | CRM. Stages are forward-only (intermediate stages backfilled). A contradiction goes into `_unconfirmed` and the agent asks rather than overwriting. Also qualification rules, consent per channel, and opt-out. |
| `analysis.py` | Post-turn structured extraction with Haiku (JSON schema output), with a heuristic fallback. Hard dispositions such as opt-out and converted always win. |
| `scoring.py` | Logistic-regression lead score (12 features; holdout AUC 0.84 on simulated data). Bands: hot ≥ 0.6, warm ≥ 0.3. |
| `followup.py` | Autonomous follow-up engine ("LLM proposes, policy disposes"). See below. |
| `reporting.py` | Metrics, rule-based insight detectors, an executive summary written by the LLM with a number guard, and the daily report. |
| `scheduler.py` | Background tick: due follow-ups and the once-a-day report. |
| `clock.py`, `failures.py` | Demo controls: time travel, and injecting failures into the LLM, booking, payment and CRM. |
| `feedback.py` | Turns a human-confirmed quality flag into an eval regression case. |

## The agent loop (not a decision tree)

Each turn sends Claude three things:

- **Static system prompt (cached):** persona, selling principles, hard boundaries, style, and a compact catalog digest.
- **Lead memory (not cached, changes per turn):** the CRM profile, stage, score, objections so far, past conversation summaries, open follow-ups and the current local time. This is how a **returning customer** is recognised even after a 12-hour gap starts a new conversation.
- **Conversation history and tools.**

The model decides what to ask, which tool to call and in what order. A typical turn runs `update_lead_profile` → `recommend_system` → `get_quote` → reply. The loop runs up to 8 tool iterations. The model never computes a price: it calls `get_quote`, and the guardrail rejects any amount that didn't come from a tool or the catalog.

**Guardrail rewrite.** If a reply contains an ungrounded amount, an unauthorised discount, a price-match or a subsidy guarantee, the loop sends one automatic correction note ("[Automated quality check – not from the customer] …") and the model rewrites. If the rewrite still fails on discount authority, a safe template reply replaces it and the case escalates to a human. Every flag is stored in `quality_flags` for review.

**Failure handling.**

| Failure | What happens |
|---|---|
| Primary model error, timeout or refusal | Same turn retries on Sonnet 5.5 |
| Every model fails, or no key is set | Degraded responder |
| Groq free tier: every model rate-limited | Wait once for the first model to free up (≤ 25 s), then degraded responder; no escalation, since it is a burst, not an outage |
| Tool or API failure | Recovery hint to the model; the customer gets a sensible alternative (callback, retry link) |
| Analysis fails | Heuristic extraction |

The customer always gets a reply.

**History handling.** Past turns are replayed as plain text (customer and agent messages), not raw content blocks. That keeps requests small and avoids replaying thinking blocks across model switches. Tool results from past turns survive in the lead memory as structured CRM state.

## Autonomous follow-ups ("LLM proposes, policy disposes")

After every turn, Haiku proposes `{should_follow_up, when, channel, purpose, needs_human, stop_reason}`. Deterministic policy then decides:

| Rule | Policy |
|---|---|
| Consent | Per-channel consent and preferences. Opt-out is final and cancels every scheduled follow-up. |
| Quiet hours | 21:00–09:00 local: nothing goes out; it moves to 09:30. |
| Backoff | 24 h → 48 h → 96 h → 168 h. After 5 unanswered attempts the lead moves to nurture. |
| Channel | Respect the stated preference. Otherwise rotate (WhatsApp → SMS → email) after no reply. |
| Stop | Converted, lost, disqualified, do-not-contact, or the customer replied (any reply resets the schedule). |
| Human | Hot lead with no contact, a discount request, an explicit callback request, high value with low confidence, or anger. Creates an escalation with an SLA (4 h). |

When a follow-up comes due, `execute` re-checks everything, since consent may have changed. It composes the message with Haiku, using the summary, last objection and quote. The guardrail checks it, with a template fallback. Then it "sends" it to the outbox and mirrors it into the conversation, so the agent sees what was sent.

## Reporting

`reporting.compute_metrics` aggregates:

- funnel and stage conversion, source quality, dispositions, intents, sentiment
- objections and the conversion rate of leads who raised each one, competitor mentions, lost reasons, product demand
- pipeline value (raw and score-weighted), follow-up reply rate, compliance (opt-outs, quiet-hours violations = 0)
- escalation SLA, unpaid bookings
- AI performance: latency p50/p95, success rate, fallback rate, cost per conversation and per conversion, cache hit ratio, tool error rate, guardrail flags

`insights()` runs rule-based detectors over these metrics, each with evidence and a recommended action. Examples: the biggest funnel drop, hot leads left uncontacted, an objection that lowers conversion, a gap in source quality, an opt-out spike, unpaid bookings, AI cost and latency regressions.

The executive summary is written by the LLM, but **a number guard checks that every figure in it appears in the metrics**. If one doesn't, a template summary is used instead. The scheduler writes the report daily at 19:00 to markdown and HTML and delivers it to the outbox (plus SMTP or Slack if configured). An example: [reports/sample_daily_report.md](../reports/sample_daily_report.md).

## Data model (SQLite)

| Table | Holds |
|---|---|
| `leads` | Profile JSON, stage, score, consent, objections, competitors, summary |
| `conversations` | One row per conversation |
| `messages` | Each message with the agent trace in `meta` |
| `tool_calls`, `llm_calls` | Tokens, cost, latency, model, prompt version, errors |
| `events` | Audit log: stage changes, opt-outs, failures |
| `followups`, `outbox`, `escalations` | Follow-up schedule, simulated sends, human handoffs |
| `quotes`, `bookings`, `payments` | Commercial records |
| `quality_flags` | Guardrail and analyst flags, plus human review |
| `reports`, `eval_runs` | Generated reports and eval runs |
| `kv` | Failure switches, scheduler state |

## Security and compliance choices

- No real outbound communication: the outbox is simulated, and real SMTP or Slack is used only for *internal* reports, and only if configured.
- Opt-out is detected *before* the LLM, so it doesn't depend on the model. It is enforced again at send time.
- Quiet hours follow TRAI-style norms.
- Admin endpoints need `X-Admin-Token`.
- No secrets in the repo (`.env` is gitignored).
- PII detector: the agent never asks for Aadhaar or card numbers, and payment happens on a hosted page.
