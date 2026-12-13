# 6. Limitations and next steps

## What has been verified and what hasn't

| Area | Status |
|---|---|
| Degraded-mode agent, tools, pricing, guardrails, CRM, follow-ups, scheduler, reporting, dashboard APIs | Verified: unit tests (40 pass), eval suite (9/9 mandatory), end-to-end smoke run, every API endpoint returns 200 on the seeded database |
| LLM agent loop (request shape, tool loop, rewrite, fallback, degraded fallback) | Verified only against a **fake Anthropic client** in `tests/test_llm_loop.py` |
| Groq free-tier path (`LLM_PROVIDER=groq`) | Verified against a **fake Groq server** (full agent turns, tool use, JSON mode, fallback, rate-limit wait, tool-call retry). **Run with a real free key**: `scripts.check_llm` passes for all three models, and the **full eval suite** ran on it (8/9 mandatory, judge 4.5/5, 0 invented amounts; see [04](04-evaluation.md#results-llm-agent-on-groqs-free-tier-measured)). The misses were fixed afterwards; a confirming re-run is pending the free tier's daily token allowance. The free tier's 8,000 tokens a minute per model allows about two customer messages a minute; faster bursts wait or get a degraded reply |
| Claude agent against the real API | **Not run.** There were no Claude credentials on the build machine. The first thing to do with a key: `python -m evals.run_evals` and `python -m evals.benchmark_models` |
| Docker image | Built and run locally: it starts in ~10 s as a non-root user and seeds itself; every page loads, and chat, reports, failure switches and file writes work |
| Render deploy | **Live** at https://credresolve-assignment.onrender.com (free plan, kept awake by an uptime monitor). The AI agent runs on Groq's free tier; two live test messages were answered in AI mode with tool use |
| Data persistence on Render free | **None.** No persistent disk: a redeploy or restart reseeds the demo data. Production would use a managed database |
| Dashboard figures in the seeded demo | **Synthetic.** The seeder backdates 90 fictional leads and writes plausible LLM-call logs, tagged `prompt_version = seed-synthetic`. They show what the dashboard and report look like; they are not measurements |
| Lead-scoring model | Trained on **simulated** outcomes (holdout AUC 0.84). It needs retraining on real outcomes before its scores mean anything |

## Known limitations

1. **Channels are simulated.** WhatsApp, SMS, email and calls go to an outbox table. Production needs a WhatsApp Business Solution Provider (with approved templates for messages outside the 24-hour window), an SMS gateway with DLT-registered templates, and an email provider.
2. **Voice is browser-only.** Web Speech API in Chrome. A phone agent needs telephony, streaming speech recognition tuned for Indian English and Hindi, and lower-latency turns, which means a faster model or streaming.
3. **Retrieval is lexical (BM25).** Fine for a small, term-heavy KB. Paraphrases and Hinglish queries can miss; this caused the 3 QA misses in degraded mode. Next step: hybrid BM25 plus embeddings.
4. **Single process, SQLite.** Good for a demo and a small team. To scale: Postgres, a job queue (follow-ups, analysis, reports) and several stateless API workers. The per-lead lock in `analysis.py` is process-local today.
5. **Payment and booking are mocks.** The payment page and survey calendar are simulated, though the failure modes are realistic and can be injected. A real gateway needs webhooks, idempotency keys and reconciliation.
6. **Guardrails check numbers, not every claim.** The grounding check covers money amounts and discount and guarantee language. A wrong non-numeric claim (for example a warranty term) is caught only by the judge or analyst review, not before sending.
7. **Language.** The prompt handles English, Hindi and Hinglish. Other Indian languages (Marathi, Tamil, Telugu, Kannada, Gujarati) aren't evaluated.
8. **The LLM judge is one model, and it doesn't see tool outputs.** In the Groq run, all 5 factual errors it reported were prices that came from tools or CRM memory. Next step: pass tool outputs to the judge. Its scores should be calibrated against a human-graded sample (about 50 conversations) before anyone trusts them.
9. **Consent capture is assumed.** Leads are treated as having consented through the ad form. A production system needs auditable consent records per channel and purpose (DPDP Act 2023).
10. **No authentication on the customer side.** Anyone with the URL can chat as any lead in the demo. Production needs signed per-lead links or a channel identity.
11. **The live demo runs on free-tier open models, not Claude.** Groq's free tier allows about two customer messages a minute and 200,000 tokens a day per model (roughly 60-100 customer messages a day across the three), shared by everyone using the link. Beyond that, replies wait up to ~25 s or come from degraded mode. The open models also follow the prompt less closely than Claude: they needed medium reasoning effort, a reminders block and a reply formatter to call tools reliably and write chat-style text.

## Next steps, in priority order

1. With a Claude key, run the LLM evals and benchmark; choose Opus or Sonnet using the decision rule; publish the numbers in `docs/03` next to the Groq results.
2. Re-run the Groq eval on prompt v5 once the daily allowance has refilled, to confirm the fixes made after the first run (contradiction safety net, offers, EMI, AMC, judge evidence).
3. Put basic auth on `/dashboard`, and move to a host with a persistent database before real traffic.
4. Run 100 LLM-simulated conversations (`scripts/simulate_traffic.py`), review the flags, and seed the regression set.
5. Hybrid retrieval, plus claim-level grounding for warranties and timelines.
6. Real WhatsApp integration (templates, 24-hour session rules) and a payment-gateway webhook.
7. Retrain lead scoring on the first ~500 real outcomes; A/B test follow-up timing policies.
