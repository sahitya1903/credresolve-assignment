"""Degraded mode: a deterministic responder used when no LLM is reachable.

It is intentionally simple and conservative - it never invents anything, uses the same tools (so
prices still come from the pricing engine), keeps the conversation moving towards a survey booking
or a human callback, and is explicit that the assistant is in limited mode. It is the reliability
floor of the system, not the product.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import catalog, db, guardrails, leads, tools

LIMITED_NOTE = "\n\n(Our AI advisor is running in limited mode right now - reply CALL if you'd like a human advisor to call you.)"

CITY_RE = re.compile(r"\b(" + "|".join(["pune", "mumbai", "thane", "navi mumbai", "nashik", "bengaluru", "bangalore",
                                        "hyderabad", "delhi", "chennai", "kolkata", "ahmedabad", "jaipur", "nagpur"])
                     + r")\b", re.I)


def extract_facts(text: str) -> dict:
    t = text.lower()
    f: dict[str, Any] = {}
    m = re.search(r"(?:bill|pay|paying|comes to|around|about)\D{0,25}(?:rs\.?|₹|inr)?\s*(\d[\d,]{2,6})", t) or \
        re.search(r"(?:rs\.?|₹|inr)\s*(\d[\d,]{2,6})\s*(?:/|per|a)?\s*(?:month|pm|monthly)", t) or \
        re.search(r"(\d[\d,]{2,6})\s*(?:rs|rupees|₹)?\s*(?:/|per|a|every)\s*month", t)
    if m:
        f["monthly_bill_inr"] = float(m.group(1).replace(",", ""))
    m = re.search(r"(\d{2,5})\s*(?:sq\.?\s*ft|sqft|square feet|sft)", t)
    if m:
        f["roof_area_sqft"] = float(m.group(1))
    m = re.search(r"(?:want|need|looking for|planning|thinking of|go for)\D{0,20}(\d{1,2}(?:\.\d)?)\s*kw\b", t)
    if m:
        f["desired_kw"] = float(m.group(1))
    m = CITY_RE.search(text)
    if m:
        city = m.group(1).title()
        f["city"] = "Bengaluru" if city == "Bangalore" else city
    if re.search(r"\b(own|owner|my own house|our own house|bought)\b", t) and not re.search(r"\b(rent|tenant)\b", t):
        f["ownership"] = "owner"
    if re.search(r"\b(rent|rented|tenant|landlord)\b", t):
        f["ownership"] = "tenant"
    if re.search(r"\b(flat|apartment|society)\b", t):
        f["property_type"] = "apartment"
    elif re.search(r"\b(bungalow|independent|house|villa|row ?house)\b", t):
        f["property_type"] = "villa" if "villa" in t else ("row_house" if "row" in t else "independent_house")
    if re.search(r"\b(power cut|load ?shedding|outage|no electricity)", t):
        f["power_cuts_hours_per_day"] = 2
    if re.search(r"\b(this month|immediately|asap|right away|urgent)\b", t):
        f["timeline"] = "within_1_month"
    elif re.search(r"\b(next month|1-3 months|couple of months|few weeks)\b", t):
        f["timeline"] = "1_3_months"
    elif re.search(r"\b(next year|later|just exploring|just looking)\b", t):
        f["timeline"] = "just_exploring"
    return f


def respond(ctx: tools.ToolContext, lead: dict, text: str) -> tuple[str, list[dict]]:
    used: list[dict] = []

    def call(name: str, **args: Any) -> dict:
        out, err = tools.run_tool(ctx, name, args)
        used.append({"name": name, "input": args, "error": err})
        return out

    t = text.lower().strip()
    name = (lead.get("name") or "").split(" ")[0] or "there"
    facts = extract_facts(text)
    upd = call("update_lead_profile", fields=facts) if facts else None

    if guardrails.detect_human_request(text) or t in ("call", "call me") or guardrails.detect_abuse(text):
        cat = "angry_customer" if guardrails.detect_abuse(text) else "customer_request"
        call("escalate_to_human", category=cat, reason=f"Degraded mode: {text[:150]}",
             priority="high" if cat == "angry_customer" else "normal")
        return (f"I'm sorry for the trouble, {name}. I've passed your conversation to a human advisor who will "
                "contact you within 30 minutes (09:00-21:00 IST)."), used

    if upd and upd.get("conflicts"):
        c = upd["conflicts"][0]
        return (f"Just to make sure I have this right - earlier I noted {c['field'].replace('_', ' ')} as "
                f"{c['previous_value']}, and now I see {c['new_value']}. Which one is correct?" + LIMITED_NOTE), used

    pct = re.search(r"(\d{1,2})\s*(?:%|percent)", t)
    if re.search(r"\b(discount|cheaper|best price|reduce the price|lower the price|negotiat|best deal)\b", t) or \
            (pct and re.search(r"\b(off|discount)\b", t)):
        offers = "; ".join(d["description"] for d in catalog.catalog()["discount_policy"]["agent_authorized"])
        msg = f"I understand, {name}. The offers I can apply are: {offers}."
        if pct and int(pct.group(1)) > 5:
            call("request_discount_approval", requested=text[:200])
            msg += (" A higher discount isn't something I can approve, but I've sent your request to our sales "
                    "manager for review - that's a request, not a confirmation. You'll hear back within 4 working hours.")
        return msg + LIMITED_NOTE, used

    if re.search(r"\b(brightvolt|quicksun|competitor|other (company|installer|vendor)|another (company|installer|quote)|"
                 r"cheaper elsewhere|quoted)\b", t):
        hits = call("search_knowledge", query=text).get("results", [])
        card = next((h for h in hits if h["source"] == "competitors"), hits[0] if hits else None)
        body = card["text"][:500] if card else ""
        return (f"Good that you're comparing, {name}. A fair comparison looks at panel type (DCR panels are needed "
                f"for the subsidy), inverter and workmanship warranties, and whether paperwork is included. {body}"
                + LIMITED_NOTE), used

    kw_q = re.search(r"(\d{1,2})\s*kw", t)
    if "subsid" in t and kw_q and "batter" not in t:
        kw = float(kw_q.group(1))
        amount = catalog.subsidy_for(kw)
        return (f"For a {kw:g} kW residential system the PM Surya Ghar subsidy is Rs {amount:,}. "
                f"{catalog.catalog()['subsidy']['rules']} It is credited to your bank account "
                f"{catalog.catalog()['subsidy']['typical_credit_days']}." + LIMITED_NOTE), used
    if re.search(r"\b(pay|payment)\b", t) and not re.search(r"pay ?back|pays? for itself", t) and "?" not in t:
        out = call("send_payment_link")
        if out.get("sent"):
            return f"I've sent the Rs {out['amount']} refundable booking-token payment link. " + LIMITED_NOTE, used
    if re.search(r"\b(book|schedule|slot|appointment)\b", t) or (re.search(r"\b(survey|visit)\b", t) and "?" not in t):
        m = re.search(r"(\d{4}-\d{2}-\d{2})\D+(\d{1,2}:\d{2})", t)
        area = (lead.get("profile") or {}).get("address_area") or lead.get("city") or "to be confirmed"
        if m:
            out = call("book_site_survey", date=m.group(1), time=m.group(2).zfill(5), address_area=area)
            if out.get("booked"):
                link = call("send_payment_link")
                return (f"Booked! Your site survey is on {out['slot']}. "
                        + ("I've sent the payment link for the Rs 999 refundable booking token." if link.get("sent")
                           else "I'll send the payment link shortly.")), used
            if out.get("external_api_failure"):
                return ("Sorry, our booking system is temporarily unavailable. I've noted your request and an "
                        "advisor will confirm your slot by phone." + LIMITED_NOTE), used
        slots = call("get_survey_slots", days=3)
        if slots.get("external_api_failure") or "slots" not in slots:
            return ("Sorry, our booking calendar is temporarily unavailable. Shall I have an advisor call you to "
                    "fix a slot?" + LIMITED_NOTE), used
        s = slots["slots"][:4]
        opts = "\n".join(f"- {x['date']} {x['time']} ({x['day']})" for x in s)
        return (f"Here are the next available site-survey slots:\n{opts}\nReply with the date and time you prefer "
                f"(e.g. {s[0]['date']} {s[0]['time']})." + LIMITED_NOTE), used

    profile = db.get_lead(lead["id"])["profile"] or {}
    has_quote = bool(db.scalar("SELECT COUNT(*) FROM quotes WHERE lead_id=?", [lead["id"]]))

    # Payback / worth-it questions about a quote already given: answer from that quote, not the KB.
    if has_quote and re.search(r"pay ?back|pays? (?:for )?itself|recover|break ?even|worth it", t):
        # recommend_system saves one quote per option; pick the one that was pitched (same rule as below).
        rows = db.query("SELECT sku, quote_json FROM quotes WHERE lead_id=? AND created_at=(SELECT MAX(created_at) "
                        "FROM quotes WHERE lead_id=?) ORDER BY id", [lead["id"], lead["id"]])
        pitched = next((r for r in rows if r["sku"] == "ARKA-HYBRID"), rows[0])
        q = json.loads(pitched["quote_json"])
        return (f"On the {q['kw']:g} kW {q['product_name']} quote, you pay {q['display']['net_after_subsidy']} after "
                f"subsidy and save about {q['display']['monthly_saving']} a month, so it pays for itself in about "
                f"{q['simple_payback_years']} years. After that the savings are yours for the rest of the system's "
                f"25+ year life - about {catalog.inr(q['estimated_25yr_savings'])} in total as tariffs rise. "
                "If paying upfront is the concern, an EMI can sit close to what you save each month." + LIMITED_NOTE), used

    # Undecided ("let me think about it"): respect it, offer something useful, and let the follow-up engine check in.
    if re.search(r"\b(think about it|think it over|get back to you|discuss with|talk to my|not sure yet|decide later)\b", t):
        return (f"Of course, {name} - it's a big decision, so take your time. I can send a short summary of the "
                "numbers to share with your family, and I'll check in with you in a couple of days. If anything is "
                "holding you back - price, roof, or how the subsidy works - just ask." + LIMITED_NOTE), used
    if profile.get("monthly_bill_inr") and (not has_quote or re.search(
            r"\b(price|cost|how much|quote|recommend|size|kw|system|bill|saving|emi|worth|payback|backup)\b", t)):
        rec = call("recommend_system")
        quoted = [o for o in rec.get("options", []) if o.get("quote")]
        # prefer the backup-capable product when the customer has power cuts
        opt = next((o for o in quoted if o["sku"] == "ARKA-HYBRID"), None) or (quoted[0] if quoted else None)
        if opt:
            q = opt["quote"]
            return (f"For a monthly bill of about Rs {profile['monthly_bill_inr']:,.0f}, I'd suggest a {q['kw']:g} kW "
                    f"{q['product_name']}: price {q['display']['gross']}, subsidy {q['display']['subsidy']}, "
                    f"net {q['display']['net_after_subsidy']} after subsidy, saving about {q['display']['monthly_saving']} "
                    f"a month (payback ~{q['simple_payback_years']} years). Would you like to book a site survey to confirm the design? "
                    "It needs a Rs 999 token, refunded if the roof is unsuitable and adjusted against the price otherwise." + LIMITED_NOTE), used

    specific_topic = re.search(r"amc|emi|interest|roof|space|battery|warranty|subsid|survey|monsoon|generat|unit|"
                               r"document|process|chennai|delhi|city|cities|tenant|society|per kw|includ|essential|\bpro\b|hybrid", t)
    if not profile.get("monthly_bill_inr") and not specific_topic and \
            re.search(r"\b(how much|price|cost|quote|charges?)\b", t):
        return (f"Happy to give you exact numbers, {name}! Roughly how much is your monthly electricity bill, and "
                "which city is the house in?" + LIMITED_NOTE), used

    if "?" in t or re.search(r"\b(what|how|why|when|does|can|will|is)\b", t):
        hits = call("search_knowledge", query=text).get("results", [])
        if hits:
            return f"{hits[0]['text'][:600]}" + LIMITED_NOTE, used

    missing = (upd or {}).get("qualification", {}).get("missing") or leads.qualification(profile)["missing"]
    questions = {"city": "Which city is the house in?",
                 "property_type": "Is it an independent house, a row house or an apartment?",
                 "ownership": "Do you own the house?",
                 "monthly_bill_inr": "Roughly how much is your monthly electricity bill?",
                 "timeline": "When are you hoping to get solar installed?"}
    if missing:
        return (f"Thanks, {name}! To suggest the right system - {questions[missing[0]]}" + LIMITED_NOTE), used
    return (f"Thanks, {name}. Would you like me to book a site survey (Rs 999 token, refundable if the roof is unsuitable), or have an advisor call you?"
            + LIMITED_NOTE), used
