# 3. Model selection and benchmarking

All model IDs are set in `.env` (`AGENT_MODEL`, `AGENT_FALLBACK_MODEL`, `FAST_MODEL`, `JUDGE_MODEL`, `AGENT_EFFORT`, and `GROQ_*` for the free-tier path), so changing one needs no code change. Prices are the Anthropic first-party rates as of Dec 2026, in USD per million tokens (input / output).

## Choices at a glance

| Job | Model | Why | Alternatives considered |
|---|---|---|---|
| **Conversational sales agent** (multi-turn, tool use, objection handling) | `claude-opus-5-5`, effort `low` ($4 / $20) | Most reliable instruction following and tool selection over long multi-turn conversations. It follows the "never compute prices, always call get_quote" rule and the discount boundaries. Effort `low` keeps a turn at about 5–8 s, which suits chat. Opus 5.5 can't disable thinking, so effort is the latency control. | **Sonnet 5.5** ($2 / $10): about half the cost and faster; the main contender, and the configured fallback. **Fable 5.2** ($8 / $40): more capable but 2× the cost of Opus and slower; selling solar doesn't need it. **Haiku 5.5**: very cheap, but weaker at multi-step tool plans and subtle objections. Other providers' frontier models: comparable, but would add a second vendor contract and SDK. **Self-hosted open-weight models**: no per-token cost, but GPU ops, weaker tool use and Hinglish handling, and a team to run it. |
| **Fallback agent** | `claude-sonnet-5-5` | Different capacity pool from Opus, so it's likely to be up when Opus is overloaded. Same tool schema, and the quality is close. | Haiku as fallback: cheaper but a larger quality drop at exactly the moment you need reliability. |
| **Refusal handling** | Server-side `fallbacks="default"` (beta `server-side-fallback-2026-07-01`) on Opus and Sonnet | A safety-classifier false positive on an innocent question is rerouted inside the same call, without app-side retry code. | Client-side retry on another model: more code, double latency. |
| **Post-turn analysis** (intent, sentiment, objections, disposition, lost reason) and **follow-up copy** | `claude-haiku-5-5` ($0.10 / $0.50) with JSON-schema structured output | High volume and narrow tasks; schema-constrained output removes parse failures. About 40× cheaper than Opus per token. It runs off the reply path, so customers never wait for it. A heuristic extractor is the fallback. | Opus or Sonnet for analysis: better nuance but 20–40× the cost for marginal gain. A fine-tuned classifier: cheaper at scale, but needs labelled data we don't have yet; the analysis logs *become* that training data. |
| **Eval judge** | `claude-sonnet-5-5` | A **different model from the agent**, to reduce self-preference bias. Strong enough to grade against a rubric. | Opus as judge: pricier and shares a family with the agent. Human-only grading: gold standard but slow; used for confirming quality flags. |
| **Executive summary in the daily report** | Agent model | Once a day, so cost doesn't matter; quality of the prose does. A number guard rejects hallucinated figures. | A template only (this is the fallback). |
| **Knowledge retrieval** | BM25 with title boost (no model) | The KB is small (~60 sections) and full of exact terms: "DCR", "net-metering", "kW". Lexical search is deterministic, explainable, free and needs no extra vendor. Catalog-generated sections keep prices consistent. | **Embeddings + vector DB**: better recall for paraphrases and Hinglish. Worth adding when the KB passes a few hundred documents; the `kb.search` interface allows a hybrid. Stuffing the whole KB into context: possible (1M context) but costs more per turn. |
| **Lead scoring** | Logistic regression (numpy, 12 features) | Interpretable coefficients sales can trust ("power cuts +", "renter –"), trains in under a second, and is calibrated (Brier 0.10). | Gradient-boosted trees: slightly higher AUC, less interpretable; worth it after a few thousand real outcomes. LLM-as-scorer: unstable and costly per lead. |
| **Voice** | Browser Web Speech API (en-IN) for speech-to-text and text-to-speech | Zero cost; shows voice capability in the demo. | Production would use a telephony stack with a dedicated speech-recognition model tuned for Indian English and Hindi, plus a natural TTS voice. |

## How the API is used

- **Manual tool-use loop on the Messages API**, not Managed Agents or the SDK tool runner. The loop needs things only a hand-written loop gives easily: guardrail checks *between* model output and the customer, one automatic rewrite, human escalation in the middle of a turn, per-call cost and latency logging, and a deterministic degraded fallback. The trade-off is more code to own.
- **Prompt caching.** The static system prompt and tool definitions form a stable prefix marked `cache_control: ephemeral`. The per-lead memory is a separate *uncached* system block placed after it, and the current time lives only in that block, so it never invalidates the cache. Check that `cache_read_input_tokens` is above zero in `llm_calls` on a live run: the minimum cacheable prefix varies by model.
- **Mid-conversation guidance** uses a `{"role": "system"}` message (for example "customer just returned after 3 days"), so cached history stays valid.
- **Structured outputs** (`output_config.format` with a JSON schema) for analysis, follow-up planning and judging.
- **Effort** is set explicitly. Opus 5.5 defaults to `medium`; `low` is the chat setting to benchmark first.

## Estimated cost per conversation (before live measurement)

Assumptions:

- 8 customer turns, about 1.6 API calls per turn (tool loop), so 13 agent calls.
- A cached prefix of about 3.8k tokens (system prompt about 1.5k, tools about 2.3k).
- About 2.5k uncached input tokens per call (memory, history, tool results).
- About 350 output tokens per call, thinking included.

| Agent model | Agent calls | + Haiku analysis & follow-ups | ≈ per conversation |
|---|---|---|---|
| Opus 5.5 (chosen) | ≈ $0.25 | ≈ $0.005 | **≈ Rs 21** |
| Sonnet 5.5 | ≈ $0.125 | ≈ $0.005 | ≈ Rs 11 |
| Haiku 5.5 | ≈ $0.007 | ≈ $0.005 | ≈ Rs 1 |

(USD→INR at 85.) The real figure comes from `llm_calls`: the dashboard's *AI quality & cost* tab and the daily report show cost per conversation and per conversion from logged token usage.

## Free-tier alternative (Groq)

Claude is the production choice; the reasons are in the table above. A public demo still needs a live model, and Claude's API has no free tier. So the AI connector supports a second provider: with `LLM_PROVIDER=groq`, every call goes to Groq's free tier through `app/groq_adapter.py`. The adapter translates Claude-style requests (system blocks, `tool_use` / `tool_result` blocks, tool schemas) to Groq's OpenAI-compatible Chat Completions API and translates replies back. The agent loop, tools, guardrails, follow-ups, reporting and evals don't change.

| Job | Claude (production) | Groq free tier (demo) |
|---|---|---|
| Sales agent | `claude-opus-5-5` | `openai/gpt-oss-120b` (reasoning effort `medium`) |
| Fallback agent | `claude-sonnet-5-5` | `openai/gpt-oss-20b`, then `qwen/qwen3.8-27b` |
| Analysis, follow-up copy | `claude-haiku-5-5` | `openai/gpt-oss-20b` |
| Eval judge | `claude-sonnet-5-5` | `qwen/qwen3.8-27b` (different family from the agent) |

**What changes on Groq:**
- **Prompt caching:** none.
- **Effort:** becomes `reasoning_effort` on gpt-oss, and defaults to `medium`: at `low`, gpt-oss-120b answered from its own estimates instead of calling `update_lead_profile` and `recommend_system`.
- **Prompt:** a short reminders block is appended (plain chat text, tools for every figure, at most two questions, the Rs 999 survey token, discount approval). It repeats rules the open models slipped on in testing; it adds no new policy. Replies also pass through a formatter that turns Markdown tables and headings into chat text.
- **Structured outputs:** become JSON mode plus the schema in the prompt. The parser already tolerates stray text.
- **Refusal handling:** there's no server-side refusal fallback; the app's own model chain still applies.
- **Cost:** $0 per call on the free tier, logged as such.
- **Rate limits:** measured on a free key, per model: **8,000 tokens a minute**, **200,000 tokens a day** (refilling continuously, about 8,300 an hour) and 1,000 requests a day. The token limits are the ones that bind: a day's allowance across the three models covers roughly 60-100 customer messages, and one full eval run uses most of it. An agent step sends about 3,500-5,000 tokens (prompt, CRM memory, 14 tool schemas, history), and a customer message takes one to three steps plus an analysis call, so the free tier sustains about two customer messages a minute. A rate-limited call moves to the next model; if all three are limited, the app waits once for the first to free up (`GROQ_MAX_WAIT_SECONDS`, default 25), then answers in degraded mode. A burst like this is not an outage, so it does not open an "AI unable" escalation. A malformed tool call (Groq's `tool_use_failed`) is re-sampled once on the same model.

**Observed quality.** In a spot check with a real key (three messages), at medium effort the agent saved the profile, took every price, subsidy and payback from `recommend_system`, used lakh-style amounts and routed a 15% discount request through `request_discount_approval`. At low effort it skipped tools and guessed a size. Typical turn: 3-7 s; under rate limiting, 20-45 s or a degraded reply. The full eval suite on this configuration (prompt v4): 8/9 mandatory scenarios, judge 4.5/5, 0 invented price amounts, QA 77.3% (86.4% after review). That is below the production bar; see [04-evaluation.md](04-evaluation.md#results-llm-agent-on-groqs-free-tier-measured). One more free-tier limit showed up there: Groq rejects any single request over 7,000 tokens for `qwen3.8-27b`, so longer conversations fall through to `gpt-oss-20b`. `gpt-oss-20b` now goes second in the chain to avoid that wasted call.

**Expected quality:** open-weight models are typically less reliable than Claude at multi-step tool use, staying within guardrails, and Hinglish. The guardrail layer (grounded amounts, discount authority) matters even more on this path. The eval run above (`python -m evals.run_evals --pace 45` with `LLM_PROVIDER=groq`) confirms that gap on the mandatory cases. Groq retires models often (Llama 3.3 70B and Qwen 3.6 in 2026), so the IDs are configuration, and `python -m scripts.check_llm` lists the models a key can use.

## Benchmarking

`python -m evals.benchmark_models` runs the full eval suite once per (model × effort) configuration, each in an isolated database. It tabulates the following into `evals/results/benchmark.md`:

- scenario pass rate and product-QA accuracy
- hallucination rate and qualification accuracy
- judge scores (overall, objection handling)
- latency p50/p95 and cost per conversation

Default grid: Opus 5.5, Sonnet 5.5 and Haiku 5.5 at effort `low`. Add `--efforts low medium` for the effort sweep.

**Status: not yet run on Claude.** This build machine had no Anthropic credentials, so there are no Claude numbers, and none are invented here. The measured numbers are the degraded-mode baseline and the full run on Groq's `gpt-oss-120b`, both in [04-evaluation.md](04-evaluation.md).

**Decision rule once the numbers exist:** pick the cheapest configuration that holds:

- 9/9 mandatory scenarios
- product-QA ≥ 95%
- hallucination rate 0%
- judge objection-handling ≥ 4/5
- p95 turn latency ≤ 10 s

If Sonnet 5.5 at `low` meets that bar, it becomes the primary and Opus becomes the fallback. That halves the agent cost.
