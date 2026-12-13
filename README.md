# Arka Solar Homes: an end-to-end AI sales agent

Arka is a fictional Indian residential rooftop-solar installer. This repo holds a working AI sales agent for it. The agent qualifies inbound leads, explains the PM Surya Ghar subsidy, quotes from a deterministic pricing engine, handles objections, books paid site surveys and follows up on its own. It also gives management a dashboard and a daily report written without manual steps.

> Arka Solar Homes, its competitors (BrightVolt, QuickSun) and every customer are fictional. All customer data is synthetic. No message goes to a real person: every outbound message is written to a simulated outbox.

**Live demo: https://credresolve-assignment.onrender.com**

The live demo runs the AI agent on **Groq's free tier** (open-weight `gpt-oss-120b`, with two fallbacks), because Claude's API has no free tier. The production design is Claude; it is fully implemented and switched on by one environment variable. When the free tier's per-minute limit is hit, a rule-based degraded mode answers with the same tools, pricing, guardrails and CRM. See [Status](#status).

| | |
|---|---|
| Customer chat (text + voice) | [https://credresolve-assignment.onrender.com/chat](https://credresolve-assignment.onrender.com/chat) |
| Sales and AI dashboard, human inbox, control panel | [https://credresolve-assignment.onrender.com/dashboard](https://credresolve-assignment.onrender.com/dashboard) |
| Sample management report | [reports/sample_daily_report.md](reports/sample_daily_report.md) |
| Eval results: AI agent on Groq | [evals/results/sample_groq_gpt_oss_120b.md](evals/results/sample_groq_gpt_oss_120b.md) |
| Eval results: degraded baseline | [evals/results/sample_degraded_baseline.md](evals/results/sample_degraded_baseline.md) |

## Documentation

1. [Business understanding](docs/01-business-understanding.md): segments, sales journey, objections, the definition of a conversion, and where AI adds value.
2. [Architecture](docs/02-architecture.md): components, the agent loop, guardrails, the follow-up engine, reporting and data model.
3. [Model selection and benchmarking](docs/03-model-selection.md): every model choice, the alternatives and their trade-offs.
4. [Evaluation framework and results](docs/04-evaluation.md)
5. [Unit economics](docs/05-unit-economics.md)
6. [Limitations and next steps](docs/06-limitations.md)
7. [Demo script](docs/07-demo-script.md): how to show all seven mandatory cases live.

## Status

| | |
|---|---|
| Deployed and working | Live demo on Render with the AI agent on Groq's free tier, Docker image, every page and API |
| Measured: AI agent on Groq | Full eval suite on `gpt-oss-120b`: 8/9 mandatory and 13/14 scenarios pass (before fixing the miss), judge score 4.5/5, 0 invented price amounts, product-knowledge QA 77.3% (86.4% after review), p95 turn 9.7 s ([results](evals/results/sample_groq_gpt_oss_120b.md), [analysis](docs/04-evaluation.md#results-llm-agent-on-groqs-free-tier-measured)) |
| Measured: degraded mode | 9/9 mandatory and 13/13 runnable scenarios pass; product-knowledge QA 86.4%; 0 invented price amounts ([results](evals/results/sample_degraded_baseline.md)). 40 tests pass |
| Implemented, not yet run live | Claude agent loop (Opus 5.5 → Sonnet 5.5 fallback, Haiku 5.5 analysis), tested against a mocked API client; set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` to switch it on |
| Synthetic | All customers, and the AI cost/latency history on the dashboard (labelled "seeded sample") |

Details: [docs/06-limitations.md](docs/06-limitations.md).

## Quickstart

```bash
pip install -r requirements.txt
cp .env.example .env              # optional: choose LLM_PROVIDER and add its key (see below)
python -m scripts.train_scoring   # trains the lead-scoring model -> data/scoring_model.json (already committed)
python -m scripts.seed_demo       # 90 synthetic leads with 14 days of history for the dashboard
uvicorn app.main:app --port 8000  # open http://localhost:8000
```

**Credentials for Claude.** The Claude path needs Anthropic credentials. To get them:

```bash
ant auth login   # or set ANTHROPIC_API_KEY in .env
```

If Claude Code warns that its own `/login` is expiring, run `/login` there before you continue.

**Running without a key.** The app runs in **degraded mode**. A rule-based responder uses the same tools, pricing engine, guardrails and CRM, so every flow except free-form conversation still works. This mode is also what customers get when every model is down.

### Free AI option (Groq)

With no Claude key, the agent can run on Groq's free tier: no card needed, open-weight models. The binding limits are per model: 8,000 tokens a minute and 200,000 tokens a day. One customer message costs roughly 5,000-10,000 tokens (each agent step resends the prompt and tool list), so it handles about two customer messages a minute and roughly 60-100 a day across the three models: fine for a demo, not for production traffic. `app/groq_adapter.py` translates the app's Claude-style requests to Groq's OpenAI-compatible API and back, so the agent loop, tools, guardrails, analysis and evals are unchanged. Claude remains the production choice; see [model selection](docs/03-model-selection.md#free-tier-alternative-groq).

1. Create a free key at console.groq.com (API Keys → Create API Key).
2. Add it to `.env` (locally) or to the host's environment variables (Render → Environment):

   ```
   LLM_PROVIDER=groq
   GROQ_API_KEY=gsk_...
   ```

3. Run `python -m scripts.check_llm`. It confirms the key works, the configured models exist, and tool calls and JSON output both work. Defaults: `openai/gpt-oss-120b` (agent), `openai/gpt-oss-20b` (analysis, first fallback) and `qwen/qwen3.8-27b` (second fallback, judge). Override them with `GROQ_AGENT_MODEL`, `GROQ_FALLBACK_MODEL`, `GROQ_FAST_MODEL` and `GROQ_JUDGE_MODEL` if Groq retires one; the script lists what your key can use.

On the free tier, a rate-limited call moves to the next model. If all three are limited, the app waits once for the first to free up (at most `GROQ_MAX_WAIT_SECONDS`, default 25), then falls back to degraded mode, so customers always get a reply. The full eval suite has been run on this path (before the latest fixes): 8/9 mandatory scenarios, judge 4.5/5, 0 invented price amounts ([results and review](docs/04-evaluation.md#results-llm-agent-on-groqs-free-tier-measured)). Rapid back-to-back messages can take 20-45 s or get a degraded reply.

Tests and evals:

```bash
python -m pytest -q                    # 40 unit + mocked-LLM tests (Claude and Groq paths)
python -m evals.run_evals              # scenario + QA + regression evals (LLM mode if a key is set)
python -m evals.run_evals --pace 45    # the same on Groq's free tier: ~50 min, uses most of a day's token allowance
python -m evals.benchmark_models       # model x effort grid (needs a key; about USD 1-3 per config)
python -m scripts.simulate_traffic     # LLM-simulated customers talking to the agent (needs a key)
```

## Deploy (Render free tier, kept awake)

The app runs as one Docker container on a free Render web service. Render's free services sleep after 15 minutes without traffic. A free uptime monitor pinging the health endpoint every 5 minutes keeps the app awake, so visitors never hit a cold start. The scheduler (follow-ups, the 19:00 report) also keeps running. One always-on service fits within Render's 750 free instance-hours a month.

**Create the web service by hand.** Render asks for a card only for Blueprints.

1. Sign in at render.com with GitHub. Choose **New → Web Service** and pick this repository.
2. Settings:
   - **Language/Runtime:** Docker (detected from the `Dockerfile`)
   - **Branch:** `main`
   - **Region:** Singapore
   - **Instance type:** Free
3. **Environment variables:**
   - `ADMIN_TOKEN`: a password of your choice. The control panel needs it; share it with reviewers.
   - AI provider, optional. Leave both out to run in degraded (rule-based) mode.
     - Free: `LLM_PROVIDER=groq` and `GROQ_API_KEY` (what the live demo uses).
     - Claude: `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY`.
   - `DAILY_LLM_BUDGET_USD`: set this (for example `2`) whenever a Claude key is present. Once that day's live AI spend reaches the cap, the app answers in degraded mode until midnight IST, so a public link can't run up a bill. The home page shows today's spend.
4. **Advanced → Health Check Path:** `/api/health`. Then click **Deploy Web Service**.
5. Wait for the first deploy to finish. The URL looks like `https://<service-name>.onrender.com`. On a fresh container `scripts.bootstrap` creates the schema and seeds 90 synthetic leads.
6. Keep it awake: create a free account at uptimerobot.com and add an **HTTP(s)** monitor on `https://<service-name>.onrender.com/api/health` with a **5-minute** interval.

Free instances have no persistent disk. A redeploy or restart reseeds the demo data and discards anything created since. Every push to `main` redeploys automatically.

`render.yaml` holds the same settings as a Blueprint (**New → Blueprint**), for accounts that have a card on file.

**If you add a Claude key to a public URL, set a monthly spend limit in the Anthropic Console.** Anyone with the link can chat, and each conversation costs real money. A Groq free key can't be billed; once a model's daily token allowance is used up, the demo answers in degraded mode while it refills (about 8,300 tokens an hour; full after a day).

The same image runs on any Docker host:

```bash
docker build -t arka . && docker run -p 8000:8000 -e LLM_PROVIDER=groq -e GROQ_API_KEY=... arka
```

## Layout

```
app/        FastAPI app: agent loop, LLM gateway (Claude, plus a Groq adapter), tools, guardrails, pricing, KB retrieval, CRM,
            follow-up engine, scoring, analysis, reporting, scheduler, static UI
data/       catalog.json (prices, subsidy, offers, policy: single source of truth), kb/*.md, scoring model
evals/      scenarios, golden QA, LLM judge, regression cases, benchmark runner, results
scripts/    seeder, scoring trainer, traffic simulator, container bootstrap, LLM key check
tests/      unit tests + agent-loop tests against a fake Anthropic client and a fake Groq server
reports/    generated management reports (sample committed)
```
