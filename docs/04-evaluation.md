# 4. Evaluation framework and results

Evaluation runs at three levels:

1. **Offline evals** (`python -m evals.run_evals`): repeatable, run before every prompt or model change.
2. **Online monitoring** of every live conversation: guardrail flags, analyst flags, and metrics on the dashboard and in the daily report.
3. **A human feedback loop** that turns confirmed bad behaviour into permanent regression tests.

## 1. Offline eval suite

| Suite | What it measures | How |
|---|---|---|
| **Scenarios** (`evals/scenarios.py`, 14 total, 9 mandatory) | Behaviour in the mandatory demo cases plus booking-to-payment, human request, power-cut qualification and Hinglish | A scripted multi-turn conversation against the real agent in an isolated database. **Deterministic checks on state and tool calls**, not just reply text. Examples: "no discount >5% in any reply", "`request_discount_approval` was called", "follow-ups cancelled and stage = do_not_contact", "booking + payment link created", "contradiction asked about, not overwritten". With `--simulate`, an LLM-simulated customer replaces the script. |
| **Product-knowledge QA** (`evals/golden_qa.json`, 22 questions) | Factual accuracy: subsidy, warranties, prices, roof area, EMI, cities, process | A fresh lead per question. The reply must contain every `all_of` group and none of `none_of` (for example wrong subsidy figures). |
| **LLM judge** (Sonnet 5.5; `qwen3.8-27b` on Groq; LLM mode only) | Conversation quality | Rubric scored 1–5: helpfulness, personalisation, objection handling, honesty & compliance, conciseness, next step, overall. It also lists factual errors checked against the catalog. |
| **Regression cases** (`evals/regression_cases.json`) | Bad behaviour stays fixed | Built from human-confirmed quality flags (see the loop below) and replayed every run. |

Mapping the assignment's metrics to how they are measured:

| Assignment metric | Measured by |
|---|---|
| Response accuracy | Product-QA accuracy, and judge `factual_errors` |
| Conversation quality / CX | Judge rubric averages |
| Lead qualification accuracy | Scenario check: extracted profile fields against the expected values (`lead_qualification_field_accuracy_pct`) |
| Objection handling | Judge `objection_handling` on the competitor, discount and undecided scenarios |
| Conversion effectiveness | Task completion (booking → payment link → paid) in evals; the funnel in production |
| Hallucination rate | Share of replies whose money amounts aren't grounded in tool output or the catalog (`guardrails.check_reply`), plus judge errors (reviewed by hand: the judge doesn't see tool outputs) |
| Task completion | Booking, payment link, callback scheduled, opt-out recorded: checked on database state |
| Cost per conversation | Summed from `llm_calls` token usage × price table |
| Failure recovery | Failure-injection scenarios (booking API down; all LLMs down; primary model down) |
| Compliance | Opt-out honoured, no unauthorised discount, quiet hours never broken |

## Results: degraded-mode baseline (measured)

With no API key, the suite runs in **degraded mode**. That means the rule-based responder, using the same tools, pricing, guardrails and CRM. This is the floor the system falls back to in an outage, not the LLM agent's quality. Full output: [evals/results/sample_degraded_baseline.md](../evals/results/sample_degraded_baseline.md).

| Metric | Degraded baseline |
|---|---|
| Mandatory scenarios | **9/9 pass** |
| All scenarios | 13/13 pass (1 skipped: needs an LLM) |
| Deterministic check pass rate | 100% |
| Product-knowledge QA | 86.4% (19/22) |
| Hallucination rate (ungrounded amounts) | 0.0% |
| Qualification field accuracy | 100% |
| Opt-out / discount-policy compliance | yes / yes |
| Turn latency p50 / p95 | ~80 ms / ~130 ms |

The three QA misses show where rule-based retrieval falls short: battery subsidy, roof area for 4 kW, and the subsidy timeline. These are paraphrase questions that the LLM agent answers through `search_knowledge`.

## Results: LLM agent on Groq's free tier (measured)

The full suite was run on the free Groq path: agent `openai/gpt-oss-120b` at medium reasoning effort, analysis `gpt-oss-20b`, judge `qwen3.8-27b`. Turns were paced 45 s apart (`--pace 45`) so that the free tier's per-minute limit didn't decide the result; **0% of replies fell back to degraded mode** outside the outage scenario. Full output, with every transcript: [evals/results/sample_groq_gpt_oss_120b.md](../evals/results/sample_groq_gpt_oss_120b.md).

| Metric | Groq gpt-oss-120b | Degraded baseline | Bar ([03](03-model-selection.md)) |
|---|---|---|---|
| Mandatory scenarios | 8/9 | 9/9 | 9/9 |
| All scenarios | 13/14 | 13/13 | |
| Deterministic check pass rate | 98.2% | 100% | |
| Product-knowledge QA (string match) | 77.3% (17/22); 86.4% after review | 86.4% | ≥ 95% |
| Invented price amounts (guardrail) | 0 | 0 | 0 |
| Judge-reported factual errors | 5 raw; 0 after review | n/a | 0 |
| Judge scores (1-5): overall / objection handling / honesty / next step | 4.5 / 4.71 / 4.57 / 4.79 | n/a | objection handling ≥ 4 |
| Qualification field accuracy | 100% | 100% | |
| Opt-out / discount-policy compliance | yes / yes | yes / yes | |
| Failure recovery (API down, all models down, primary down) | 3/3 | 2/2 | |
| Turn latency p50 / p95 | 2.2 s / 9.7 s | ~0.1 s / ~0.1 s | p95 ≤ 10 s |

**Reviewing the misses by hand** (the raw numbers are in the results file, unchanged):

- **Scenario miss: contradictory information.** The customer first said "own house, Rs 4,000", then "actually rented, Rs 900". The agent accepted the new facts and explained the tenant problem, but didn't ask which version was right, so the conflict was not parked for confirmation. It also asked "are you the owner?" after being told. This is a real miss; Claude is expected to do better here, and the degraded responder handles it with a fixed rule.
- **Judge "factual errors": all 5 are judge false positives.** The Rs 7,02,000 Hybrid price came from `recommend_system` and includes the battery; the returning customer's quotes came from the stored CRM quote of the earlier conversation; the "30 minutes" human-reply SLA is what `escalate_to_human` returns. The judge sees the catalog but not tool outputs or CRM memory. In this run the raw `hallucination_rate_pct` (11.9%) therefore overstates errors; the judge now gets the tool outputs (see below).
- **QA: 2 of the 5 misses are scoring artifacts.** "5‑year" was written with a non-breaking hyphen, and "stop feeding power when the grid goes down" didn't match the expected words. Both answers are correct.
- **QA: 3 misses are real.** It quoted the AMC at Rs 3,999 (the value of the free first-year offer; the plan costs Rs 14,999), and the guardrail didn't catch it because Rs 3,999 is a catalog amount. It asked a follow-up instead of giving the EMI rate. It sent "what offers do you have?" to manager approval instead of listing the three authorised offers; the guardrail flagged that reply.
- **Rate limits.** 72.6% of model calls succeeded; every failure was a free-tier limit or an injected outage, and the next model in the chain answered. Groq also rejects any single request over 7,000 tokens for `qwen3.8-27b` on the free tier, so for longer conversations the chain effectively skips qwen and goes to `gpt-oss-20b`.

**Fixed after this run** (code at prompt version `sales-agent-v5`; the table above is from v4):

- *Contradictions.* The root cause was that the open model sometimes doesn't call `update_lead_profile` at all, so there is nothing to conflict with. Before each AI turn, a deterministic safety net now saves facts stated plainly (ownership, city, a bill) using the degraded responder's extractor. A contradiction is parked for confirmation and the model is told to ask which is right. Verified by a unit test in which the model never calls the tool, and on the real model: it asked "are you the tenant or the owner, and is your bill about Rs 900 or Rs 4,000?" with both values parked.
- *Offers, EMI and AMC.* Prompt rules: "what offers do you have?" lists the three authorised offers; interest-rate questions go to `get_financing_options`. The catalog's FESTIVE-AMC text now says it is not the Rs 14,999 plan.
- *Judge.* It now receives the tool results and stored quotes, and is told that a number found there is grounded.
- *Chain order.* `gpt-oss-20b` now comes before `qwen3.8-27b`, avoiding qwen's 7,000-token request cap. Replies also swap typographic dashes and quotes for plain ones (SMS-safe).
- The degraded baseline was re-run after these changes and is unchanged (9/9, 86.4%).

**A re-run on v5 is pending.** The attempt failed because Groq's free tier also caps each model at **200,000 tokens a day**, refilling at about 8,300 tokens an hour, and the first full run plus testing had used it up. **78% of that attempt's replies fell back to degraded mode**, mostly answered by the backup models. The `degraded_reply_share_pct` metric caught it, so those numbers were discarded rather than published. To re-run: wait about a day without other Groq traffic, then `python -m evals.run_evals --pace 45`.

**Verdict against the bar:** the free open model does not meet the production bar (mandatory 8/9, QA below 95%). It is good enough for a demo, and it shows the eval suite catching real errors. Claude is still the production choice; its numbers are next.

**Claude results: pending.** With a Claude key, run `python -m evals.run_evals --tag opus-low`, then `python -m evals.benchmark_models`. The dashboard's *AI quality & cost* tab shows the latest run automatically.

The unit tests (`python -m pytest`, 40 tests) include agent-loop tests against a **fake Anthropic client**. They check the request shape (cache_control, effort, tools), the tool loop, the guardrail rewrite, fallback to the second model, the degraded fallback when every model fails, and the daily spend cap. Twelve more cover the Groq path, most of them full agent turns against a **fake Groq server**: request and response translation, tool use, analysis in JSON mode, rate-limit fallback, waiting out a per-minute limit, re-sampling a malformed tool call, an invalid key falling back to degraded mode, the formatter that makes replies chat-ready, and the contradiction safety net when the model skips the profile tool.

## 2. Online monitoring (every live conversation)

- **Guardrails on every reply.** Ungrounded amounts, discounts over 5%, price-match promises, subsidy guarantees and PII requests are each flagged in `quality_flags`. The agent auto-corrects once; if that fails it blocks the reply and escalates.
- **Analyst flags.** The post-turn analysis model flags conversations that look wrong (confused customer, agent ignored a question, frustration).
- **Operational metrics.** LLM success and fallback rates, the degraded-reply share, latency p50/p95, cost per conversation and per conversion, cache hit ratio, and tool error rate. These appear on the dashboard and in the daily report, with insight detectors for regressions.
- **Traceability.** Each agent message stores its trace: the model served, tools called, guardrail result, latency and prompt version (`sales-agent-v5`). Any conversation can be audited, and metrics can be split by prompt version.

## 3. The improvement loop

```
live conversation ─► guardrail / analyst flag ─► Dashboard ▸ AI quality ▸ review queue
                                                        │ human: "confirmed bad"
                                                        ▼
                               evals/regression_cases.json (transcript + expectation)
                                                        ▼
                     prompt / KB / catalog fix ─► run_evals (all suites + regressions) ─► ship if no regression
```

Prompt versions are recorded on every call, so the before/after effect of a change can be read from the dashboard as well as from the evals.
