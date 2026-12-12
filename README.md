# Arka Solar Homes: an end-to-end AI sales agent

Arka is a fictional Indian residential rooftop-solar installer. This repo holds a working AI sales agent for it. The agent qualifies inbound leads, explains the PM Surya Ghar subsidy, quotes from a deterministic pricing engine, handles objections, books paid site surveys and follows up on its own. It also gives management a dashboard and a daily report written without manual steps.

> Arka Solar Homes, its competitors (BrightVolt, QuickSun) and every customer are fictional. All customer data is synthetic. No message goes to a real person: every outbound message is written to a simulated outbox.

| | |
|---|---|
| Customer chat (text + voice) | `/chat` |
| Sales and AI dashboard, human inbox, control panel | `/dashboard` |
| Sample management report | [reports/sample_daily_report.md](reports/sample_daily_report.md) |
| Eval results (degraded baseline) | [evals/results/sample_degraded_baseline.md](evals/results/sample_degraded_baseline.md) |

## Documentation

1. [Business understanding](docs/01-business-understanding.md): segments, sales journey, objections, the definition of a conversion, and where AI adds value.
2. [Architecture](docs/02-architecture.md): components, the agent loop, guardrails, the follow-up engine, reporting and data model.
3. [Model selection and benchmarking](docs/03-model-selection.md): every model choice, the alternatives and their trade-offs.
4. [Evaluation framework and results](docs/04-evaluation.md)
5. [Unit economics](docs/05-unit-economics.md)
6. [Limitations and next steps](docs/06-limitations.md)
7. [Demo script](docs/07-demo-script.md): how to show all seven mandatory cases live.

## Quickstart

```bash
pip install -r requirements.txt
cp .env.example .env              # then fill in ANTHROPIC_API_KEY (optional, see below)
python -m scripts.train_scoring   # trains the lead-scoring model -> data/scoring_model.json (already committed)
python -m scripts.seed_demo       # 90 synthetic leads with 14 days of history for the dashboard
uvicorn app.main:app --port 8000  # open http://localhost:8000
```

**Credentials.** The LLM path needs Anthropic credentials. To get them:

```bash
ant auth login   # or set ANTHROPIC_API_KEY in .env
```

If Claude Code warns that its own `/login` is expiring, run `/login` there before you continue.

**Running without a key.** The app runs in **degraded mode**. A rule-based responder uses the same tools, pricing engine, guardrails and CRM, so every flow except free-form conversation still works. This mode is also what customers get when every model is down.

Tests and evals:

```bash
python -m pytest -q                    # 26 unit + mocked-LLM tests
python -m evals.run_evals              # scenario + QA + regression evals (LLM mode if a key is set)
python -m evals.benchmark_models       # model x effort grid (needs a key; about USD 1-3 per config)
python -m scripts.simulate_traffic     # LLM-simulated customers talking to the agent (needs a key)
```

## Deploy

The repo includes a `Dockerfile` and a Render blueprint, `render.yaml`. To deploy:

1. Push the repo to GitHub.
2. On Render, choose **New → Blueprint** and pick the repo.
3. Set `ANTHROPIC_API_KEY` when prompted.

Render generates `ADMIN_TOKEN`. SQLite lives on a 1 GB persistent disk at `/data`. On first boot `scripts.bootstrap` creates the schema and seeds demo data if the database is empty. Any Docker host works the same way:

```bash
docker build -t arka . && docker run -p 8000:8000 -e ANTHROPIC_API_KEY=... arka
```

## Layout

```
app/        FastAPI app: agent loop, LLM gateway, tools, guardrails, pricing, KB retrieval, CRM,
            follow-up engine, scoring, analysis, reporting, scheduler, static UI
data/       catalog.json (prices, subsidy, offers, policy: single source of truth), kb/*.md, scoring model
evals/      scenarios, golden QA, LLM judge, regression cases, benchmark runner, results
scripts/    seeder, scoring trainer, traffic simulator, container bootstrap
tests/      unit tests + agent-loop tests against a fake Anthropic client
reports/    generated management reports (sample committed)
```
