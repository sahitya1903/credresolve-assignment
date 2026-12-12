# 3. Model selection and benchmarking

All model IDs are set in `.env` (`AGENT_MODEL`, `AGENT_FALLBACK_MODEL`, `FAST_MODEL`, `JUDGE_MODEL`, `AGENT_EFFORT`), so changing one needs no code change. Prices are the Anthropic first-party rates as of Dec 2026, in USD per million tokens (input / output).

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

## Benchmarking

`python -m evals.benchmark_models` runs the full eval suite once per (model × effort) configuration, each in an isolated database. It tabulates the following into `evals/results/benchmark.md`:

- scenario pass rate and product-QA accuracy
- hallucination rate and qualification accuracy
- judge scores (overall, objection handling)
- latency p50/p95 and cost per conversation

Default grid: Opus 5.5, Sonnet 5.5 and Haiku 5.5 at effort `low`. Add `--efforts low medium` for the effort sweep.

**Status: not yet run.** This build machine had no Anthropic credentials, so no LLM-mode numbers exist yet, and none are invented here. The only measured numbers are the degraded-mode baseline in [04-evaluation.md](04-evaluation.md).

**Decision rule once the numbers exist:** pick the cheapest configuration that holds:

- 9/9 mandatory scenarios
- product-QA ≥ 95%
- hallucination rate 0%
- judge objection-handling ≥ 4/5
- p95 turn latency ≤ 10 s

If Sonnet 5.5 at `low` meets that bar, it becomes the primary and Opus becomes the fallback. That halves the agent cost.
