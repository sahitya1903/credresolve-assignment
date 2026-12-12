# 5. Unit economics

All figures are **planning estimates for a fictional company**, with the assumptions stated so they can be replaced with real data. AI cost per conversation comes from the token model in [03-model-selection.md](03-model-selection.md). Once the system runs live, the dashboard reports the measured value.

## Assumptions (per month, one mid-size city operation)

| Input | Value | Note |
|---|---|---|
| Inbound leads | 3,000 | Meta/Google ads, website, referrals |
| Ad cost per lead | Rs 350 blended | Typical for residential solar lead-gen in India |
| Average system | 4 kW, net price ~Rs 1.9 lakh after subsidy | From the seeded quote mix |
| Installer gross margin | ~18% → **~Rs 34,000 per installation** | Before sales cost |
| Survey → installation close rate | 45% | Human surveyor closes |
| Human telecaller | Rs 35,000/month fully loaded, ~70 meaningful conversations/day | |

## AI cost per lead

| Item | Per conversation |
|---|---|
| Agent turns (Opus 5.5, effort low, ~13 calls) | ≈ Rs 21 |
| Analysis + follow-up copy (Haiku 5.5) | ≈ Rs 0.5 |
| Infra (single container + disk, amortised) | ≈ Rs 0.5 |
| **Total** | **≈ Rs 22** (≈ Rs 12 with Sonnet 5.5 as primary) |

Not every lead turns into a full conversation. Assume 70% engage, with about 3 follow-up touches each.

- **AI cost per lead ≈ Rs 17. That is about 5% of the Rs 350 it costs to acquire the lead.**

## Funnel economics: AI-first vs human-only

| | Human-only (today) | AI-first (target) |
|---|---|---|
| Leads contacted within 5 minutes | ~10% | ~100% (09:30 for night leads) |
| Lead → paid survey | 8% | 12% (*assumption*: faster response + disciplined follow-up; the seeded demo data shows 20%, but it is synthetic) |
| Paid surveys / month | 240 | 360 |
| Installations / month (×45%) | 108 | 162 |
| Telecallers needed | 10 (Rs 3.5 L) | 3 for escalations + callbacks (Rs 1.05 L) |
| AI cost | 0 | 3,000 × Rs 17 ≈ Rs 0.51 L |
| **Sales cost per installation** (excl. ads) | Rs 3,241 | Rs 963 |
| **Ad + sales cost per installation** | Rs 12,963 | Rs 7,444 |
| Gross margin after acquisition, per installation | ~Rs 21,000 | ~Rs 26,500 |

The case doesn't rest on the conversion uplift. **At the same 8% conversion**, AI-first still cuts sales cost per installation from about Rs 3,200 to about Rs 1,440, because AI cost per lead is a small fraction of human handling cost.

## Sensitivities and break-even

- **Model choice.** Moving the agent from Opus to Sonnet 5.5 saves about Rs 9-10 per conversation, or about Rs 20k/month at this volume (~2,100 conversations). Worth doing only if the benchmark shows equal quality (see the decision rule in [03-model-selection.md](03-model-selection.md)).
- **Break-even uplift.** The AI layer costs about Rs 0.5 lakh a month. That pays for itself with **2 extra installations a month** (2 × Rs 34k), which needs about 4-5 extra paid surveys, roughly +0.15 percentage points of lead-to-survey conversion. This holds even before counting telecaller savings.
- **Risk-side value**, not in the table:
  - Discounts above 5% cannot be given without approval. At 2–3% leakage on a Rs 1.9 L ticket, that is about Rs 4–6k per installation protected.
  - Wrong subsidy promises and calls during quiet hours are prevented, which avoids disputes and compliance complaints.

## What the dashboard measures to keep this honest

The **AI quality & cost** tab and the daily report track these from real logs:

- cost per conversation and per conversion
- cache hit ratio and fallback rate
- conversion by source, and the conversion rate of leads after each objection

So the assumptions above get replaced by measured numbers in the first week of live traffic.
