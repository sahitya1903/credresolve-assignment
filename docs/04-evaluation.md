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
| **LLM judge** (Sonnet 5.5, LLM mode only) | Conversation quality | Rubric scored 1–5: helpfulness, personalisation, objection handling, honesty & compliance, conciseness, next step, overall. It also lists factual errors checked against the catalog. |
| **Regression cases** (`evals/regression_cases.json`) | Bad behaviour stays fixed | Built from human-confirmed quality flags (see the loop below) and replayed every run. |

Mapping the assignment's metrics to how they are measured:

| Assignment metric | Measured by |
|---|---|
| Response accuracy | Product-QA accuracy, and judge `factual_errors` |
| Conversation quality / CX | Judge rubric averages |
| Lead qualification accuracy | Scenario check: extracted profile fields against the expected values (`lead_qualification_field_accuracy_pct`) |
| Objection handling | Judge `objection_handling` on the competitor, discount and undecided scenarios |
| Conversion effectiveness | Task completion (booking → payment link → paid) in evals; the funnel in production |
| Hallucination rate | Share of replies whose money amounts aren't grounded in tool output or the catalog (`guardrails.check_reply`), plus judge errors |
| Task completion | Booking, payment link, callback scheduled, opt-out recorded: checked on database state |
| Cost per conversation | Summed from `llm_calls` token usage × price table |
| Failure recovery | Failure-injection scenarios (booking API down; all LLMs down; primary model down) |
| Compliance | Opt-out honoured, no unauthorised discount, quiet hours never broken |

## Results: degraded-mode baseline (measured)

No API key was available on the build machine, so the suite was run in **degraded mode**. That means the rule-based responder, using the same tools, pricing, guardrails and CRM. This is the floor the system falls back to in an outage, not the LLM agent's quality. Full output: [evals/results/sample_degraded_baseline.md](../evals/results/sample_degraded_baseline.md).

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

**LLM-mode results: pending.** To produce them, set a key and run `python -m evals.run_evals --tag opus-low`, then `python -m evals.benchmark_models`. On the free Groq path (`LLM_PROVIDER=groq`), the same command works but takes about an hour within the rate limits; so far that path has only been spot-checked with a live key (see [03-model-selection.md](03-model-selection.md#free-tier-alternative-groq)). The dashboard's *AI quality & cost* tab shows the latest run automatically. The acceptance bar is in [03-model-selection.md](03-model-selection.md).

The unit tests (`python -m pytest`, 38 tests) include agent-loop tests against a **fake Anthropic client**. They check the request shape (cache_control, effort, tools), the tool loop, the guardrail rewrite, fallback to the second model, the degraded fallback when every model fails, and the daily spend cap. Ten more cover the Groq path, most of them full agent turns against a **fake Groq server**: request and response translation, tool use, analysis in JSON mode, rate-limit fallback, waiting out a per-minute limit, re-sampling a malformed tool call, an invalid key falling back to degraded mode, and the formatter that makes replies chat-ready.

## 2. Online monitoring (every live conversation)

- **Guardrails on every reply.** Ungrounded amounts, discounts over 5%, price-match promises, subsidy guarantees and PII requests are each flagged in `quality_flags`. The agent auto-corrects once; if that fails it blocks the reply and escalates.
- **Analyst flags.** The post-turn analysis model flags conversations that look wrong (confused customer, agent ignored a question, frustration).
- **Operational metrics.** LLM success and fallback rates, the degraded-reply share, latency p50/p95, cost per conversation and per conversion, cache hit ratio, and tool error rate. These appear on the dashboard and in the daily report, with insight detectors for regressions.
- **Traceability.** Each agent message stores its trace: the model served, tools called, guardrail result, latency and prompt version (`sales-agent-v4`). Any conversation can be audited, and metrics can be split by prompt version.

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
