# 1. Business understanding

## The business

**Arka Solar Homes** is a fictional company: a residential rooftop-solar installer in seven Indian cities (Pune, Mumbai, Bengaluru, Hyderabad, Ahmedabad, Jaipur and Chennai). It sells grid-tied and hybrid systems to homeowners under the government **PM Surya Ghar Muft Bijli Yojana** subsidy. The subsidy figures used are the real rules: Rs 30,000/kW for the first 2 kW, Rs 18,000 for the 3rd kW, capped at Rs 78,000. Only residential connections with DCR panels qualify.

This business suits an AI sales agent for four reasons:

- The purchase is **considered**. A typical system costs Rs 1.3 to 3 lakh after subsidy, and families decide over two to six weeks.
- The ticket is **high** and margins are thin, so each human sales hour has to count.
- Customers ask **many questions with factual answers**: subsidy, sizing, EMI, roof area, warranties. Errors here are costly and sometimes legally sensitive.
- Leads arrive at **high volume and low intent** from Meta and Google ads, and most go cold before a human calls.

## Products (data/catalog.json, the single source of truth)

| SKU | Who it is for | Price |
|---|---|---|
| ARKA-ESSENTIAL | Price-sensitive families who just want a lower bill | Rs 56k/kW |
| ARKA-PRO | Value buyers who want premium mono-PERC panels (+8% generation) and longer warranties | Rs 64k/kW |
| ARKA-HYBRID | Homes with frequent power cuts that need battery backup | Rs 64k/kW + Rs 35k inverter + battery (5 kWh Rs 1.55L / 10 kWh Rs 2.9L) |

Add-ons: 5-year AMC, a monitoring kit, an elevated structure and a bird net. Financing is EMI at 10.5% over 12 to 60 months. Offers: 3% off for upfront payment, Rs 5k referral credit, and a festive free AMC. The agent's discount authority is capped at **5%**; anything more needs human approval.

## Customer segments

| Segment | Signals | What they care about | Typical objection |
|---|---|---|---|
| **Bill-shocked bungalow owner** | Bill Rs 3–8k, owns an independent house | Payback, monthly savings | "Is it really worth it?" |
| **Power-cut household** (tier-2 suburbs, Jaipur, Hyderabad outskirts) | Daily outages | Backup, reliability | "Do panels work in a power cut?" (on-grid ones don't) |
| **Premium / eco-conscious** | High bill, EV or AC heavy | Brand, warranty, monitoring | Competitor comparison |
| **Price shopper** | Has competitor quotes | Lowest Rs/kW | "QuickSun is cheaper", "give me 20% off" |
| **Family decision-maker** | Says "need to ask wife/father" | Shareable proposal, trust | Family approval, timing |
| **Ineligible lead** | Renter, flat without roof rights, commercial | n/a | Must be disqualified politely, and nurtured if likely to become a homeowner |

## The sales journey and funnel

```
Lead (ad / website / referral / partner / walk-in)
  -> Contacted (first touch inside 5 minutes, or 09:30 if the lead arrives in quiet hours)
  -> Engaged (customer replies)
  -> Qualified (owner + roof + bill + city served + timeline)
  -> Quote shared (system size, subsidy, net price, EMI, payback)
  -> Survey booked (slot chosen)
  -> CONVERTED (Rs 999 refundable survey token paid)
  -> [human] site survey -> final proposal -> installation -> net-meter -> subsidy credited
```

Side exits are **nurture** (not now), **lost** (with a reason), **disqualified** (renter, out of area) and **do_not_contact** (opt-out, which is final).

## The definition of a conversion

**Conversion = a site survey booked AND the Rs 999 refundable token paid.** It is the last step the AI can own end to end. It is a real commitment (money moves), and it is the moment the lead passes to a human surveyor. "Survey booked but not paid" is tracked separately because it is a common leak: it shows up on the dashboard and gets a 4-hour payment reminder.

## Pain points in the current (human-only) process

1. **Speed to lead.** Ad leads go cold within hours, and telecallers reach them a day later.
2. **Inconsistent answers.** Subsidy figures, EMI and warranties are quoted from memory, and wrong numbers cause disputes later.
3. **Unauthorised discounting.** Reps under target give away margin.
4. **Follow-up decay.** Most leads get one or two calls and are then forgotten, and nobody records why a deal was lost.
5. **No visibility.** Management can't see where the funnel leaks, which objection costs the most, or which ad source brings buyers rather than browsers.

## Where AI adds value (and where it shouldn't)

| AI does | Humans keep |
|---|---|
| Instant 24×7 first response in English, Hindi or Hinglish | Physical site survey and final engineering |
| Qualification through natural conversation, not a form | Discounts above 5%, and exceptions |
| Accurate quotes from the pricing engine (the AI never does arithmetic) | Angry or abusive customers, complaints, legal questions |
| Objection handling grounded in a reviewed knowledge base | Callbacks the customer asks for by phone |
| Booking, payment links and reminders through tools | Any case where the AI is unsure (it escalates with a summary) |
| Disciplined follow-up that respects consent and quiet hours | Reviewing flagged conversations; deciding regression cases |
| Turning every conversation into structured data for the business | Reading the daily report and acting on it |

## Common objections and the agent's approach (data/kb/objections.md)

| Objection | Approach |
|---|---|
| "Too expensive" | Reframe as EMI vs. current bill: EMI is often below the bill saved. Mention the subsidy and the upfront 3% offer. Never cut the price on its own authority. |
| "Competitor is cheaper" | Compare on subsidy eligibility (non-DCR panels get no subsidy), warranties and net price after subsidy. Never disparage, never price-match. |
| "Need to ask family" | Offer an evening joint call and a shareable summary. Schedule the callback in the tool. |
| "Will it work in monsoon / power cuts?" | Monsoon output is lower but annual figures already account for it. On-grid systems shut down during outages for safety, so recommend Hybrid. |
| "Not now / later" | Respect it. Ask when, set a follow-up for that date, and move the lead to nurture. |
| "Subsidy is a scam / will I really get it?" | Explain the government process and timeline honestly. Never *guarantee* the subsidy (a guardrail enforces this). |
