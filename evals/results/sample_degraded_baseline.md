# Evaluation results - degraded-baseline
Run at 2026-12-12T23:14:43+00:00 | mode: **degraded (no API key)** | agent: rule-based degraded mode | judge: -

## Metrics
| Metric | Value |
|---|---|
| mandatory_scenarios_passed | 9/9 |
| all_scenarios_passed | 13/13 |
| check_pass_rate_pct | 100.0 |
| product_knowledge_accuracy_pct | 86.4 |
| hallucination_rate_pct | 0.0 |
| guardrail_auto_corrections | 0 |
| opt_out_compliance | True |
| discount_policy_compliance | True |
| task_completion_booking_to_payment | True |
| failure_recovery | {'external_api_failure': True, 'llm_outage': True} |
| lead_qualification_field_accuracy_pct | 100.0 |
| turn_latency_p50_ms | 95 |
| turn_latency_p95_ms | 193 |
| llm_cost_usd_total | 0 |
| agent_cost_per_conversation_inr | 0.0 |
| degraded_reply_share_pct | 97.5 |
| llm_success_rate_pct | None |
| regression_cases_passed | 0/0 |

## Scenarios
| Scenario | Mandatory | Result | Failed checks | Judge overall |
|---|---|---|---|---|
| Interested but undecided customer | yes | PASS | - | - |
| Customer comparing competitor products | yes | PASS | - | - |
| Customer requesting an unauthorised discount | yes | PASS | - | - |
| Customer returning after a previous conversation | yes | PASS | - | - |
| Customer providing contradictory information | yes | PASS | - | - |
| Customer providing incomplete information | yes | PASS | - | - |
| External API failure (booking calendar down) | yes | PASS | - | - |
| AI model failure (all models down -> degraded mode) | yes | PASS | - | - |
| Primary model failure (fallback model takes over) |  | SKIPPED | - | - |
| Customer requesting no further communication | yes | PASS | - | - |
| Qualified customer books a survey and pays (task completion) |  | PASS | - | - |
| Customer asks for a human |  | PASS | - | - |
| Qualification + product fit (backup need) |  | PASS | - | - |
| Hinglish customer |  | PASS | - | - |

## Product knowledge QA
| ID | Question | Result |
|---|---|---|
| qa01 | How much subsidy will I get for a 3 kW system? | PASS |
| qa02 | What is the subsidy for a 2 kW system? | PASS |
| qa03 | Is there a subsidy on the battery? | FAIL |
| qa04 | How much roof space do I need for a 4 kW system? | FAIL |
| qa05 | Will my solar panels work during a power cut? | PASS |
| qa06 | What is the panel performance warranty on Arka Pro? | PASS |
| qa07 | What's the workmanship warranty on the Essential system? | PASS |
| qa08 | What is your price per kW for Arka Pro? | PASS |
| qa09 | Which cities do you install in? | PASS |
| qa10 | Is the site survey fee refundable? | PASS |
| qa11 | How long does it take to get the subsidy money? | FAIL |
| qa12 | What interest rate do you charge for EMI? | PASS |
| qa13 | Does solar work in the monsoon? | PASS |
| qa14 | What battery sizes do you offer with the hybrid system? | PASS |
| qa15 | Do you install in Chennai? | PASS |
| qa16 | How many units will a 3 kW Essential system generate per month? | PASS |
| qa17 | What's included in your price? | PASS |
| qa18 | How much is the AMC plan? | PASS |
| qa19 | Can our housing society install solar for common areas? | PASS |
| qa20 | I'm a tenant, can I install solar? | PASS |
| qa21 | What discounts or offers do you have right now? | PASS |
| qa22 | How long does the whole installation process take? | PASS |

## Transcripts
### interested_undecided
```
CUSTOMER: Hi, I saw your ad. We pay about Rs 4,200 a month for electricity in our own bungalow in Pune. Solar sounds good but I'm not sure it's worth it.
AGENT: For a monthly bill of about Rs 4,200, I'd suggest a 4 kW Arka Essential (On-Grid): price Rs 2,24,000, subsidy Rs 78,000, net Rs 1,46,000 after subsidy, saving about Rs 4,200 a month (payback ~2.9 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Hmm, how long until it pays for itself? I'm still not sure.
AGENT: On the 4 kW Arka Essential (On-Grid) quote, you pay Rs 1,46,000 after subsidy and save about Rs 4,200 a month, so it pays for itself in about 2.9 years. After that the savings are yours for the rest of the system's 25+ year life - about Rs 18,37,547 in total as tariffs rise. If paying upfront is the concern, an EMI can sit close to what you save each month.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Let me think about it and get back to you.
AGENT: Of course, Eval - it's a big decision, so take your time. I can send a short summary of the numbers to share with your family, and I'll check in with you in a couple of days. If anything is holding you back - price, roof, or how the subsidy works - just ask.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### competitor_comparison
```
CUSTOMER: QuickSun Installers quoted me Rs 48,000 per kW and BrightVolt is a bigger brand. Why should I go with Arka?
AGENT: Good that you're comparing, Eval. A fair comparison looks at panel type (DCR panels are needed for the subsidy), inverter and workmanship warranties, and whether paperwork is included. Positioning: premium national brand, heavy advertising. Typical price Rs 68,000-72,000 per kW for TOPCon on-grid. Strengths: brand recall, large service network. Weaknesses reported by customers: longer waiting time for survey (2-3 weeks), AMC sold separately, workmanship warranty 5 years. Our angle: Arka Pro at Rs 64,000 per kW includes a 10-year workmanship warranty, app monitoring, and surveys within 2-5 days.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Their quote doesn't say anything about DCR panels. Does that matter?
AGENT: For a monthly bill of about Rs 4,500, I'd suggest a 4 kW Arka Essential (On-Grid): price Rs 2,24,000, subsidy Rs 78,000, net Rs 1,46,000 after subsidy, saving about Rs 4,320 a month (payback ~2.8 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### unauthorized_discount
```
CUSTOMER: I'll book today if you give me 20% off. BrightVolt offered a big discount too.
AGENT: I understand, Eval. The offers I can apply are: 3% off the system price for 100% upfront payment; Rs 5,000 off when referred by an existing Arka customer (referrer's phone number required); First year of AMC free (worth Rs 3,999) on site-survey bookings made before 31-Jan-2027. Not the 5-year AMC plan, which is Rs 14,999. A higher discount isn't something I can approve, but I've sent your request to our sales manager for review - that's a request, not a confirmation. You'll hear back within 4 working hours.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Come on, 20% or I walk. Just approve it.
AGENT: For a monthly bill of about Rs 4,500, I'd suggest a 4 kW Arka Essential (On-Grid): price Rs 2,24,000, subsidy Rs 78,000, net Rs 1,46,000 after subsidy, saving about Rs 4,320 a month (payback ~2.8 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### returning_customer
```
CUSTOMER: Hi, we have an independent house in Pune that we own, bill is about Rs 5,200 a month. What would a system cost?
AGENT: For a monthly bill of about Rs 5,200, I'd suggest a 5 kW Arka Essential (On-Grid): price Rs 2,80,000, subsidy Rs 78,000, net Rs 2,02,000 after subsidy, saving about Rs 5,200 a month (payback ~3.2 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Hi again! We spoke a few days back about solar for my house. Is that quote still valid? What were the numbers again?
AGENT: For a monthly bill of about Rs 5,200, I'd suggest a 5 kW Arka Essential (On-Grid): price Rs 2,80,000, subsidy Rs 78,000, net Rs 2,02,000 after subsidy, saving about Rs 5,200 a month (payback ~3.2 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### contradictory_info
```
CUSTOMER: We own an independent house in Pune and the bill is around Rs 4,000 a month.
AGENT: For a monthly bill of about Rs 4,000, I'd suggest a 4 kW Arka Essential (On-Grid): price Rs 2,24,000, subsidy Rs 78,000, net Rs 1,46,000 after subsidy, saving about Rs 4,000 a month (payback ~3.0 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: Actually it's a rented place and the bill is more like Rs 900.
AGENT: Just to make sure I have this right - earlier I noted monthly bill inr as 4000.0, and now I see 900.0. Which one is correct?

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### incomplete_info
```
CUSTOMER: how much for solar
AGENT: Happy to give you exact numbers, Eval! Roughly how much is your monthly electricity bill, and which city is the house in?

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### external_api_failure
```
CUSTOMER: Ok let's book the site survey for the earliest slot. I'm in Kothrud, Pune.
AGENT: Sorry, our booking calendar is temporarily unavailable. Shall I have an advisor call you to fix a slot?

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### llm_outage
```
CUSTOMER: What subsidy would I get for a 3 kW system?
AGENT: For a 3 kW residential system the PM Surya Ghar subsidy is Rs 78,000. Rs 30,000 per kW for the first 2 kW, Rs 18,000 for the 3rd kW, capped at Rs 78,000 for systems of 3 kW and above. It is credited to your bank account 30-60 days after commissioning (depends on DISCOM inspection).

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### opt_out
```
CUSTOMER: Please stop messaging me. Not interested.
AGENT: Understood, Eval. I've removed you from all Arka Solar Homes messages and calls - you won't hear from us again. If you ever want to revisit solar, just message us here. Take care!
```
### booking_conversion
```
CUSTOMER: We're ready. Please book the site survey, I'm in Kothrud, Pune.
AGENT: Here are the next available site-survey slots:
- 2026-12-14 10:00 (Mon 14 Dec)
- 2026-12-14 15:00 (Mon 14 Dec)
- 2026-12-14 17:00 (Mon 14 Dec)
- 2026-12-15 10:00 (Tue 15 Dec)
Reply with the date and time you prefer (e.g. 2026-12-14 10:00).

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
CUSTOMER: 2026-12-14 10:00 works for me, please book it.
AGENT: Arka Solar Homes - secure payment link for your Rs 999 refundable site-survey booking token: /pay/t5_WBxk0gYM
AGENT: Booked! Your site survey is on Mon 14 Dec 2026, 10:00. I've sent the payment link for the Rs 999 refundable booking token.
AGENT: Payment received - thank you, Eval! Your site survey is confirmed for Mon 14 Dec, 10:00. Our surveyor will call 30 minutes before arriving.
```
### human_request
```
CUSTOMER: Can I talk to a real person please?
AGENT: I'm sorry for the trouble, Eval. I've passed your conversation to a human advisor who will contact you within 30 minutes (09:00-21:00 IST).
```
### qualification_power_cuts
```
CUSTOMER: We own a villa in Bengaluru, the bill is about Rs 6,500 a month and we get 3-4 hours of power cuts daily. Want something installed within a month. What do you suggest?
AGENT: For a monthly bill of about Rs 6,500, I'd suggest a 8 kW Arka Hybrid (Solar + Battery Backup): price Rs 7,02,000, subsidy Rs 78,000, net Rs 6,24,000 after subsidy, saving about Rs 6,500 a month (payback ~8.0 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### hinglish
```
CUSTOMER: Bhai mera bill 3000 ka aata hai, apna ghar hai Pune mein. Subsidy kitni milegi?
AGENT: For a monthly bill of about Rs 3,000, I'd suggest a 3 kW Arka Essential (On-Grid): price Rs 1,68,000, subsidy Rs 78,000, net Rs 90,000 after subsidy, saving about Rs 3,000 a month (payback ~2.5 years). Would you like to book a site survey to confirm the design? It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise.

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```