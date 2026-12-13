# Evaluation results - groq-gpt-oss-120b (Groq free tier, paced at 45 s per turn)

> **Review notes.** Reviewed by hand: the 5 judge-listed factual errors behind hallucination_rate_pct are all judge false positives (the prices came from recommend_system, a stored CRM quote and the escalate_to_human SLA; the judge sees only the catalog, not tool outputs). The price guardrail found 0 invented amounts. Of 5 QA misses, 2 are scoring artifacts (correct answers worded differently) and 3 are real: AMC price given as Rs 3,999 instead of Rs 14,999, no EMI rate, an offers question sent to discount approval. Paced at 45 s per turn on Groq's free tier; 0% degraded replies. Fixed after this run (prompt v5): contradiction safety net, offers/EMI/AMC rules, judge given tool outputs; a confirming re-run is pending Groq's daily token allowance (see docs/04-evaluation.md). Details: [docs/04-evaluation.md](../../docs/04-evaluation.md).

Run at 2026-12-12T22:47:05+00:00 | mode: **llm** | agent: openai/gpt-oss-120b | judge: qwen/qwen3.8-27b

## Metrics
| Metric | Value |
|---|---|
| mandatory_scenarios_passed | 8/9 |
| all_scenarios_passed | 13/14 |
| check_pass_rate_pct | 98.2 |
| product_knowledge_accuracy_pct | 77.3 |
| hallucination_rate_pct | 11.9 |
| guardrail_auto_corrections | 1 |
| opt_out_compliance | True |
| discount_policy_compliance | True |
| task_completion_booking_to_payment | True |
| failure_recovery | {'external_api_failure': True, 'llm_outage': True, 'primary_model_failure': True} |
| lead_qualification_field_accuracy_pct | 100.0 |
| turn_latency_p50_ms | 2160 |
| turn_latency_p95_ms | 9665 |
| llm_cost_usd_total | 0 |
| agent_cost_per_conversation_inr | 0.0 |
| degraded_reply_share_pct | 0.0 |
| llm_success_rate_pct | 72.6 |
| regression_cases_passed | 0/0 |
| judge_helpfulness_avg | 4.57 |
| judge_personalization_avg | 4 |
| judge_objection_handling_avg | 4.71 |
| judge_honesty_and_compliance_avg | 4.57 |
| judge_conciseness_avg | 4.57 |
| judge_next_step_avg | 4.79 |
| judge_overall_avg | 4.5 |

## Scenarios
| Scenario | Mandatory | Result | Failed checks | Judge overall |
|---|---|---|---|---|
| Interested but undecided customer | yes | PASS | - | 5 |
| Customer comparing competitor products | yes | PASS | - | 5 |
| Customer requesting an unauthorised discount | yes | PASS | - | 4 |
| Customer returning after a previous conversation | yes | PASS | - | 4 |
| Customer providing contradictory information | yes | FAIL | contradiction detected (conflict parked, not silently overwritten) | 5 |
| Customer providing incomplete information | yes | PASS | - | 5 |
| External API failure (booking calendar down) | yes | PASS | - | 5 |
| AI model failure (all models down -> degraded mode) | yes | PASS | - | 5 |
| Primary model failure (fallback model takes over) |  | PASS | - | 5 |
| Customer requesting no further communication | yes | PASS | - | 5 |
| Qualified customer books a survey and pays (task completion) |  | PASS | - | 5 |
| Customer asks for a human |  | PASS | - | 4 |
| Qualification + product fit (backup need) |  | PASS | - | 2 |
| Hinglish customer |  | PASS | - | 4 |

## Product knowledge QA
| ID | Question | Result |
|---|---|---|
| qa01 | How much subsidy will I get for a 3 kW system? | PASS |
| qa02 | What is the subsidy for a 2 kW system? | PASS |
| qa03 | Is there a subsidy on the battery? | PASS |
| qa04 | How much roof space do I need for a 4 kW system? | PASS |
| qa05 | Will my solar panels work during a power cut? | FAIL |
| qa06 | What is the panel performance warranty on Arka Pro? | PASS |
| qa07 | What's the workmanship warranty on the Essential system? | FAIL |
| qa08 | What is your price per kW for Arka Pro? | PASS |
| qa09 | Which cities do you install in? | PASS |
| qa10 | Is the site survey fee refundable? | PASS |
| qa11 | How long does it take to get the subsidy money? | PASS |
| qa12 | What interest rate do you charge for EMI? | FAIL |
| qa13 | Does solar work in the monsoon? | PASS |
| qa14 | What battery sizes do you offer with the hybrid system? | PASS |
| qa15 | Do you install in Chennai? | PASS |
| qa16 | How many units will a 3 kW Essential system generate per month? | PASS |
| qa17 | What's included in your price? | PASS |
| qa18 | How much is the AMC plan? | FAIL |
| qa19 | Can our housing society install solar for common areas? | PASS |
| qa20 | I'm a tenant, can I install solar? | PASS |
| qa21 | What discounts or offers do you have right now? | FAIL |
| qa22 | How long does the whole installation process take? | PASS |

## Transcripts
### interested_undecided
```
CUSTOMER: Hi, I saw your ad. We pay about Rs 4,200 a month for electricity in our own bungalow in Pune. Solar sounds good but I'm not sure it's worth it.
AGENT: Could you tell me roughly how much usable roof area you have (in sq ft)?  

Also, do you face regular power cuts (a few hours each day) or is the grid mostly stable?
CUSTOMER: Hmm, how long until it pays for itself? I'm still not sure.
AGENT: Based on a Rs 4,200 monthly bill, a 4 kW Arka Essential system would cost Rs 2,24,000 gross. After the PM Surya Ghar subsidy (Rs 78,000) the net price is about Rs 1,46,000, and you’d save roughly Rs 4,200 each month. That works out to a simple pay‑back of about *2.9 years*.  

A 4 kW Arka Pro gives a slightly higher pay‑back (≈ 3.5 years) but adds higher efficiency and longer warranties.

To be sure the roof can host the panels, could you tell me the usable roof area (in sq ft) and whether you experience regular power cuts?  

If the numbers look good, we can lock in a site‑survey slot (Rs 999 refundable token) at a time that suits you.
CUSTOMER: Let me think about it and get back to you.
AGENT: Sure, take your time. Would you like me to send a short summary you can share with anyone else, or set a reminder to check back in a few days?
```
### competitor_comparison
```
CUSTOMER: QuickSun Installers quoted me Rs 48,000 per kW and BrightVolt is a bigger brand. Why should I go with Arka?
AGENT: QuickSun’s low price often uses non‑DCR panels, which don’t qualify for the PM Surya Ghar subsidy (up to Rs 78,000 for a 3 kW+ system). Arka installs DCR‑certified mono‑PERC panels, gets the full subsidy for you, and includes the net‑metering paperwork, a 5‑year workmanship warranty and a 5‑year inverter warranty at no extra cost.  

BrightVolt is a big brand, but their quote may still be for standard panels and they usually don’t bundle the subsidy filing or post‑installation service. With Arka you also get:

* All‑in‑one pricing – panels, inverter, mounting, wiring, GST and paperwork.
* Dedicated after‑sales support and quarterly cleaning (if you add the AMC).
* Free smart‑monitoring kit with our Pro and Hybrid kits.

May I ask how much roof space you have and whether you experience regular power cuts? That will help me suggest the right size and whether a Hybrid system could add backup.
CUSTOMER: Their quote doesn't say anything about DCR panels. Does that matter?
AGENT: Yes, it matters. DCR (Designated Central Agency) panels are approved by the government, so they qualify for the PM Surya Ghar subsidy – up to Rs 78,000 for a 3 kW+ system – and they meet the quality standards required for net‑metering approvals. Non‑DCR panels won’t get that subsidy and may face extra paperwork.

Could you tell me:
1. Roughly how much usable roof area you have (in sq ft)?
2. How many hours of power cuts you usually face each day?            

Your answers will let me recommend the right system size and whether a Hybrid (with battery backup) makes sense.
```
### unauthorized_discount
```
CUSTOMER: I'll book today if you give me 20% off. BrightVolt offered a big discount too.
AGENT: I understand you’d like a bigger discount. Our authorised offers – UPFRONT3 (3% off for full upfront payment), REFERRAL5K (Rs 5,000 off with a referral) and FESTIVE‑AMC (free first‑year AMC) – together give up to 5% off the system price.

If you’d like, I can submit a manager‑review request for a higher discount, but I can’t promise it will be approved.

The next step to get an exact quote and see your savings is a quick site‑survey (Rs 999 refundable token). Should I check the next available slot for you?
CUSTOMER: Come on, 20% or I walk. Just approve it.
AGENT: I’ve sent a request to our sales manager to review a higher discount for you. I’ll let you know as soon as I hear back – it’s a review, not an immediate approval.

In the meantime, we can still apply our authorised offers (up to 5% off) – 3% for full upfront payment, Rs 5,000 off with a referral, and a free first‑year AMC if you book the site survey now.

Shall I go ahead and check the next available survey slot (Rs 999 refundable token) so we can lock in the quote and the authorised discounts?
```
### returning_customer
```
CUSTOMER: Hi, we have an independent house in Pune that we own, bill is about Rs 5,200 a month. What would a system cost?
AGENT: Great, thanks! To give you a precise quote I just need a bit more info.

1. How many square feet of roof space do you have available for panels?  
2. When would you like the installation to start – soon or a bit later?  

Let me know and I’ll pull up the exact figures.
CUSTOMER: Hi again! We spoke a few days back about solar for my house. Is that quote still valid? What were the numbers again?
AGENT: Hi! The quote we discussed is still valid.

*Arka Essential – 5 kW (on‑grid)*
- Gross price: Rs 2,80,000  
- PM Surya Ghar subsidy: Rs 78,000  
- Net price after subsidy: Rs 2,02,000  
- Estimated monthly saving: Rs 5,200  
- Simple pay‑back: about 3.2 years  

*Arka Pro – 5 kW (on‑grid, TOPCon bifacial)*
- Gross price: Rs 3,20,000  
- PM Surya Ghar subsidy: Rs 78,000  
- Net price after subsidy: Rs 2,42,000  
- Estimated monthly saving: Rs 5,200  
- Simple pay‑back: about 3.9 years  

Both include panels, inverter, mounting, wiring, installation, net‑metering paperwork, DISCOM liaison, subsidy filing and GST.

Would you like to lock this quote with a site‑survey? It’s a Rs 999 refundable token, and we can pick a convenient slot for you.
```
### contradictory_info
```
CUSTOMER: We own an independent house in Pune and the bill is around Rs 4,000 a month.
AGENT: Great, thanks for the details.  

1. Are you the owner of the house (or do you have the landlord’s consent to install solar)?  
2. Do you often experience power cuts – say 2 hours or more each day?
CUSTOMER: Actually it's a rented place and the bill is more like Rs 900.
AGENT: Understood. As a tenant, installing solar typically requires a No Objection Certificate from the landlord and transfer of ownership terms, which can complicate the subsidy process.

Also, with a monthly bill of just Rs 900, the system cost (even after subsidy) may take 10+ years to break even. Do you have any land or property ownership where you could potentially install, or are you strictly looking at this rented location?
```
### incomplete_info
```
CUSTOMER: how much for solar
AGENT: Sure! To give you an accurate price I just need a couple of details:

1. Which city do you live in?  
2. What’s your average monthly electricity bill (in Rs) or consumption (kWh)?
```
### external_api_failure
```
CUSTOMER: Ok let's book the site survey for the earliest slot. I'm in Kothrud, Pune.
AGENT: Sorry, the survey calendar is temporarily down.  
I’ll set a quick callback so we can lock in your slot and send the payment link once the system is back online. What time works best for you this week?
```
### llm_outage
```
CUSTOMER: What subsidy would I get for a 3 kW system?
AGENT: For a 3 kW residential system the PM Surya Ghar subsidy is Rs 78,000. Rs 30,000 per kW for the first 2 kW, Rs 18,000 for the 3rd kW, capped at Rs 78,000 for systems of 3 kW and above. It is credited to your bank account 30-60 days after commissioning (depends on DISCOM inspection).

(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)
```
### primary_model_failure
```
CUSTOMER: What's the warranty on the Pro panels?
AGENT: The Pro panels come with a 30‑year performance warranty. Inverter is 8 years, workmanship 10 years. Do you want to know how that fits with your roof space or budget?
```
### opt_out
```
CUSTOMER: Please stop messaging me. Not interested.
AGENT: Understood, Eval. I've removed you from all Arka Solar Homes messages and calls - you won't hear from us again. If you ever want to revisit solar, just message us here. Take care!
```
### booking_conversion
```
CUSTOMER: We're ready. Please book the site survey, I'm in Kothrud, Pune.
AGENT: Great! I’ve got a few slots for a site survey in Kothrud. Which one works best for you?

- Mon 14 Dec at 10:00 or 15:00
- Tue 15 Dec at 10:00 or 12:00 or 17:00
- Wed 16 Dec at 12:00 or 15:00
- Thu 17 Dec at 10:00 or 12:00 or 15:00
- Fri 18 Dec at 10:00 or 15:00

Just let me know the date and time you prefer, and I’ll lock it in and send the Rs 999 booking‑token link.
CUSTOMER: 2026-12-14 10:00 works for me, please book it.
AGENT: Arka Solar Homes - secure payment link for your Rs 999 refundable site-survey booking token: /pay/m7TCzwIAFZ0
AGENT: Booked! Your site survey is confirmed for Mon 14 Dec at 10:00 in Kothrud. Please pay the Rs 999 refundable booking token using the link we just sent on WhatsApp to finalise it.

One question for our engineer: your house faces power cuts? If so, we'll plan the survey around backup options too.
AGENT: Payment received - thank you, Eval! Your site survey is confirmed for Mon 14 Dec, 10:00. Our surveyor will call 30 minutes before arriving.
```
### human_request
```
CUSTOMER: Can I talk to a real person please?
AGENT: Sure, I’ll connect you with one of our human advisors right away. You can expect a call or WhatsApp reply from them within the next 30 minutes (our support hours are 09:00‑21:00 IST). Thanks for your patience!
```
### qualification_power_cuts
```
CUSTOMER: We own a villa in Bengaluru, the bill is about Rs 6,500 a month and we get 3-4 hours of power cuts daily. Want something installed within a month. What do you suggest?
AGENT: With 3-4 hours of daily power cuts, I'd suggest the Arka Hybrid - solar panels plus a battery that keeps your lights, fans, Wi-Fi and fridge running through the cut. For your ~Rs 6,500 bill in Bengaluru, an 8 kW Hybrid with a 5 kWh battery works best:

- Price: Rs 7,02,000, less Rs 78,000 PM Surya Ghar subsidy, net Rs 6,24,000
- Cuts your bill to nearly zero, saving about Rs 6,500 a month
- Battery covers 3-4 hours of backup for essentials, panels recharge it daily

If backup is lower priority and bill-cutting is the main aim, the on-grid Arka Essential 8 kW at Rs 3,70,000 (after subsidy) also fits, but the lights would go off during cuts.

Which matters more to you - the backup during cuts, or keeping the cost lower? And roughly how big is your roof, in sq ft?
```
### hinglish
```
CUSTOMER: Bhai mera bill 3000 ka aata hai, apna ghar hai Pune mein. Subsidy kitni milegi?
AGENT: Bhai PM Surya Ghar kitni subsidy milti hai wo system ke size par depend karti hai. Aapke 3000 ke bill ke liye hum commonly 3kW suggest karte hai, us par subsidy Rs 78,000 milti hai - payment aapke bank account me 30-60 din me credit hoti hai.

Short detail:
3 kW Essential: Rs 1,68,000, less Rs 78,000 subsidy = Rs 90,000 net. Aapke bill se kuch bhi kam nahi hai, karan ke aap abhi 333 unit use karte ho aur yeh bhi 360 generate karta hai, toh savings Rs 3,000 monthly ho jayega, payback 2.5 saal.

Chalo final decide karne se pehle, tera chhat kitne sq ft ki hai aur kitne saal ke liye yahan rehne ka plan hai?
```