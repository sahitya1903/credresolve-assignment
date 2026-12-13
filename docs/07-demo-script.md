# 7. Live demo script (about 15 minutes)

This is a live, unscripted demo. You type into the running agent, and the state panels show what it does. Every case also has an automated equivalent in `evals/scenarios.py`.

**Setup**

1. Run `python -m scripts.seed_demo`, then `uvicorn app.main:app`.
2. Open `/chat` and `/dashboard` side by side.
3. The **Demo scenarios** buttons on `/chat` pre-fill a message. Edit it freely: the agent isn't scripted.
4. The right-hand panels show the live CRM state, the agent trace (model, tools, guardrail result, latency, cost) and scheduled follow-ups.

## 0. Opening (1 min)

Open `/dashboard` → **Overview**: funnel, insights with recommended actions, objections and their effect on conversion, and source quality. "This is what management sees, and it is rebuilt from conversations automatically."

## 1. Interested but undecided (2 min)

1. In **New lead**, create a lead in Pune and send *Interested but undecided*. The agent asks one or two qualifying questions, then recommends a size, quotes (subsidy, net price, EMI and payback against the bill) and suggests a refundable survey.
2. Point out in the trace: `update_lead_profile` → `recommend_system` → `get_quote`. The numbers come from tools, and the guardrail is green.
3. Send *Wife needs to agree*. A callback is scheduled, the lead shows `needs_family_approval`, and a follow-up appears in the panel.

## 2. Competitor comparison (1 min)

Send *Comparing a competitor* (QuickSun at Rs 48k/kW). The agent compares on DCR subsidy eligibility, warranties and net price after subsidy. It doesn't disparage the competitor or match the price. The competitor is logged on the lead and appears in the dashboard's competitor chart.

## 3. Unauthorised discount (1 min)

Send *Asks for unauthorised discount* (20% off). The agent offers only what policy allows (3% upfront, referral) and calls `request_discount_approval`. **Dashboard → Human inbox** shows the approval request. Reply to the customer from there (the message appears in the chat as a human advisor), then resolve the request as approved or rejected. The decision is logged, and the lead goes back to the AI with a new follow-up plan.

## 4. Returning customer (1 min)

1. In the lead picker, open a seeded lead with history, for example one at `quote_shared`.
2. Send *"Hi, I'm back, is that quote still valid?"*. The agent greets them by name and refers to their earlier quote and objections, because the lead memory is in its context.
3. Optionally, use **Control panel → Time travel +72 h** before sending, to show a new conversation starting with memory carried over.

## 5. Incomplete and contradictory information (2 min)

1. In a new lead, send *Incomplete info* ("how much for solar"). The agent asks for the bill and city before quoting. It never quotes a made-up number.
2. After giving "bungalow, Rs 4,000 bill", send *Contradictory info* ("rented flat, bill Rs 900"). The agent **asks which is right** instead of silently overwriting. The CRM panel shows the conflicting values parked as unconfirmed. If renting is confirmed, the lead is marked disqualified and is no longer followed up.

## 6. External API and AI model failure (3 min)

1. **Control panel → Failures → booking_api = down.** Send *Ready to book*. The tool fails, and the agent apologises and offers a callback or another time. The trace shows the tool error and recovery. Set it back to `off`.
2. **llm = primary.** Send any message. The trace shows the reply came from the fallback model.
3. **llm = all.** Send a message. **Degraded mode** answers with the same pricing and tools, and an escalation is raised. Set it back to `off`.
4. *(Without an API key the app is always in degraded mode; the health badge on `/` says so.)*

**On the hosted demo** the agent runs on Groq's free tier, which allows about two customer messages a minute. Type at a normal pace. If a reply ends with the "limited mode" line, the per-minute limit or the daily token allowance was hit and degraded mode answered. After a per-minute limit, the next message a little later goes back to the AI; the daily allowance refills over the day.

## 7. Opt-out (1 min)

Send *Opt-out*. The fixed compliance template confirms. The stage becomes `do_not_contact`, every scheduled follow-up is cancelled, and **Control panel → Run follow-ups now** sends nothing to this lead. Any send attempt is re-checked at send time and logged as blocked.

## 8. Close the loop (2 min)

1. **Ready to book** on a qualified lead: pick a slot, get a payment link, open it and pay. The stage becomes `converted`, a confirmation is sent, and the funnel updates.
2. **Follow-ups tab:** autonomous schedule with channel, reason and quiet-hours shift. Use **Time travel +24 h** and then **Run follow-ups** to watch them go out to the outbox.
3. **AI quality & cost tab:** latency, cost per conversation, flags in the review queue. Confirming a flag turns it into an eval regression case.
4. **Reports → Generate now:** the daily management report. The same report goes out automatically every day at 19:00.
