"""Seed the demo database with ~14 days of SYNTHETIC sales history.

Why: a fresh install has an empty dashboard. This script fabricates a realistic, clearly-labelled
history (leads.synthetic = 1, llm_calls.prompt_version = 'seed-synthetic') built from 10 customer
personas, so funnel/objection/product/lost-reason patterns are visible from minute one. All prices
in the seeded conversations come from the real pricing engine. Live leads created afterwards are
marked LIVE in the UI.

Usage:  python -m scripts.seed_demo [--leads 90] [--seed 7]
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import catalog, clock, db, leads, scoring  # noqa: E402
from app.config import MODEL_PRICING  # noqa: E402

FIRST = ["Aarav", "Vivaan", "Aditya", "Rohan", "Kabir", "Arjun", "Ishaan", "Siddharth", "Rahul", "Nikhil", "Ananya",
         "Diya", "Priya", "Sneha", "Kavya", "Meera", "Pooja", "Neha", "Shreya", "Riya", "Vikram", "Suresh", "Lakshmi",
         "Ganesh", "Farhan", "Imran", "Harpreet", "Joseph", "Anita", "Deepak"]
LAST = ["Sharma", "Patil", "Kulkarni", "Deshpande", "Iyer", "Reddy", "Rao", "Joshi", "Gupta", "Nair", "Menon",
        "Shaikh", "Khan", "Singh", "Pawar", "Bhosale", "Naidu", "Gowda", "Mehta", "Shah"]
CITIES = ["Pune", "Pune", "Pune", "Mumbai", "Thane", "Navi Mumbai", "Nashik", "Bengaluru", "Bengaluru", "Hyderabad"]
SOURCES = [("meta_ads", 0.34), ("google_ads", 0.22), ("website", 0.2), ("referral", 0.12), ("partner", 0.07),
           ("walk_in", 0.05)]

# persona: weight, bill range, outcome probabilities
PERSONAS = {
    "ready_buyer":        dict(w=0.12, bill=(4000, 9000), convert=0.75, product="ARKA-PRO"),
    "undecided_family":   dict(w=0.14, bill=(2800, 5500), convert=0.30, product="ARKA-ESSENTIAL"),
    "price_sensitive":    dict(w=0.14, bill=(2000, 3800), convert=0.15, product="ARKA-ESSENTIAL"),
    "competitor_shopper": dict(w=0.12, bill=(3000, 7000), convert=0.28, product="ARKA-PRO"),
    "backup_seeker":      dict(w=0.10, bill=(4500, 10000), convert=0.40, product="ARKA-HYBRID"),
    "tenant_apartment":   dict(w=0.07, bill=(1500, 3500), convert=0.0, product=None),
    "ghost":              dict(w=0.13, bill=None, convert=0.0, product=None),
    "opt_out":            dict(w=0.04, bill=None, convert=0.0, product=None),
    "low_bill":           dict(w=0.06, bill=(500, 900), convert=0.0, product=None),
    "explorer":           dict(w=0.08, bill=(2500, 6000), convert=0.03, product="ARKA-ESSENTIAL"),
}


class Seeder:
    def __init__(self, rng: random.Random):
        self.rng = rng

    def ts(self, base, minutes: float) -> str:
        t = base + timedelta(minutes=minutes)
        local = clock.to_local(t)
        if local.hour < 9:
            t += timedelta(hours=9 - local.hour)
        elif local.hour >= 21:
            t += timedelta(hours=12)
        return min(t, clock.now() - timedelta(minutes=5)).isoformat(timespec="seconds")

    def llm_rows(self, lead_id, conv_id, at, turns):
        for i in range(turns):
            fell = self.rng.random() < 0.02
            model = "claude-sonnet-5-5" if fell else "claude-opus-5-5"
            p = MODEL_PRICING[model]
            inp, cr, out = self.rng.randint(700, 1600), self.rng.randint(4800, 6200), self.rng.randint(180, 650)
            cost = (inp * p["input"] + cr * p["cache_read"] + out * p["output"]) / 1e6
            db.insert("llm_calls", {"purpose": "agent_turn", "model": model, "lead_id": lead_id, "conversation_id": conv_id,
                                    "input_tokens": inp, "output_tokens": out, "cache_read_tokens": cr,
                                    "latency_ms": self.rng.randint(2200, 7800), "cost_usd": round(cost, 6), "success": 1,
                                    "prompt_version": "seed-synthetic", "created_at": at})
            if fell:
                db.insert("llm_calls", {"purpose": "agent_turn", "model": "claude-opus-5-5", "lead_id": lead_id,
                                        "conversation_id": conv_id, "latency_ms": 30000, "success": 0,
                                        "error": "timeout (seeded)", "prompt_version": "seed-synthetic", "created_at": at})
            h = MODEL_PRICING["claude-haiku-5-5"]
            hi, ho = self.rng.randint(1200, 2600), self.rng.randint(250, 500)
            db.insert("llm_calls", {"purpose": "analysis", "model": "claude-haiku-5-5", "lead_id": lead_id,
                                    "conversation_id": conv_id, "input_tokens": hi, "output_tokens": ho,
                                    "latency_ms": self.rng.randint(900, 2400),
                                    "cost_usd": round((hi * h["input"] + ho * h["output"]) / 1e6, 6), "success": 1,
                                    "prompt_version": "seed-synthetic", "created_at": at})

    def say(self, conv, lead_id, role, text, at, meta=None):
        meta = {"mode": "llm", "total_latency_ms": self.rng.randint(2500, 9000), **(meta or {})} if role == "agent" else (meta or {})
        db.insert("messages", {"conversation_id": conv, "lead_id": lead_id, "role": role, "channel": "whatsapp",
                               "content": text, "created_at": at, "meta_json": json.dumps(meta)})
        db.update("conversations", "id", conv, {"last_message_at": at})

    def stage(self, lead_id, stage, at):
        leads.advance_stage(lead_id, stage, "seed", at=at)

    def run_lead(self, idx: int) -> None:
        r = self.rng
        persona = r.choices(list(PERSONAS), [p["w"] for p in PERSONAS.values()])[0]
        P = PERSONAS[persona]
        name = f"{r.choice(FIRST)} {r.choice(LAST)}"
        city = r.choice(CITIES)
        source = r.choices([s for s, _ in SOURCES], [w for _, w in SOURCES])[0]
        if persona == "ready_buyer" and r.random() < 0.4:
            source = "referral"
        created = clock.now() - timedelta(hours=r.uniform(2, 14 * 24))
        created_iso = self.ts(created, 0)
        lead = leads.create_lead(name, f"+9198{r.randint(10_000_000, 99_999_999)}",
                                 f"{name.split()[0].lower()}.{idx}@example.com", city, source,
                                 f"{source}-dec-2026", r.choice(["whatsapp"] * 4 + ["sms", "email", "call"]),
                                 synthetic=1, created_at=created_iso)
        lid = lead["id"]
        first = name.split()[0]
        t = clock.parse(created_iso)
        conv = db.insert("conversations", {"lead_id": lid, "channel": "whatsapp", "started_at": created_iso,
                                           "last_message_at": created_iso})
        m = 2
        self.say(conv, lid, "agent", f"Hi {first}, this is Aria from Arka Solar Homes. Thanks for your interest in rooftop "
                                     "solar! Roughly how much is your monthly electricity bill? (Reply STOP to opt out.)",
                 self.ts(t, m), {"outbound": True, "kind": "followup"})
        self.stage(lid, "contacted", self.ts(t, m))
        db.insert("followups", {"lead_id": lid, "kind": "followup", "due_at": self.ts(t, m), "channel": "whatsapp",
                                "reason": "New lead - first touch (speed to lead)", "status": "sent",
                                "decided_by": "policy", "created_at": created_iso, "sent_at": self.ts(t, m),
                                "message": "first touch"})
        if persona == "ghost":
            n = r.randint(1, 5)
            for k in range(n):
                at = self.ts(t, 60 * 24 * (k + 1) * 1.6)
                if at >= clock.now_iso():
                    break
                self.say(conv, lid, "agent", f"Hi {first}, following up on solar for your home - happy to share a free "
                                             "savings estimate whenever you're ready. (Reply STOP to opt out.)", at,
                         {"outbound": True, "kind": "followup"})
                db.insert("followups", {"lead_id": lid, "kind": "followup", "due_at": at, "channel": "whatsapp" if k < 2 else "sms",
                                        "reason": "no response", "status": "sent", "decided_by": "policy",
                                        "created_at": at, "sent_at": at, "message": "follow-up"})
            db.update_lead(lid, {"followup_attempts": n, "disposition": "no_response", "intent": "unclear",
                                 "summary": f"{first} has not replied to {n} follow-up(s) since the lead came in via {source}.",
                                 "last_contact_at": at})
            if n >= 5:
                self.stage(lid, "nurture", at)
                db.update_lead(lid, {"lost_reason": "no_response: 5 unanswered follow-ups"})
            self._finish(lid, persona)
            return
        if persona == "opt_out":
            at = self.ts(t, 40)
            self.say(conv, lid, "customer", r.choice(["Stop messaging me", "Not interested, please don't contact me again",
                                                      "STOP"]), at)
            self.say(conv, lid, "agent", f"Understood, {first}. I've removed you from all Arka Solar Homes messages and calls.",
                     at, {"mode": "rule:opt_out"})
            db.update_lead(lid, {"opted_out": 1, "opted_out_at": at, "opt_out_reason": "customer request",
                                 "consent_whatsapp": 0, "consent_sms": 0, "consent_email": 0, "consent_call": 0,
                                 "disposition": "opted_out", "intent": "opt_out", "sentiment": "negative",
                                 "summary": f"{first} asked not to be contacted on the first touch; opt-out recorded.",
                                 "lost_reason": "opted_out"})
            db.log_event(lid, "opted_out", {"scope": "all"}, at=at)
            self.stage(lid, "do_not_contact", at)
            self._finish(lid, persona)
            return

        bill = r.randrange(*P["bill"], 100)
        prof = {"city": city, "monthly_bill_inr": bill}
        at = self.ts(t, 35)
        self.say(conv, lid, "customer", f"Hi, it's around Rs {bill:,} a month. We're in {city}.", at)
        self.stage(lid, "engaged", at)
        turns = 2
        objections, competitors, products = [], [], []
        if persona == "tenant_apartment":
            prof.update(property_type="apartment", ownership="tenant")
            self.say(conv, lid, "customer", "It's a rented flat in a society, can I still put panels?", self.ts(t, 40))
            self.say(conv, lid, "agent", "Thanks for checking! For a rented flat the roof usually belongs to the society and "
                                         "the subsidy needs the connection in your name or the owner's consent. Honestly, it "
                                         "may not work out unless your landlord/society applies.", self.ts(t, 41))
            leads.update_profile(lid, prof, list(prof))
            db.update_lead(lid, {"disposition": "not_eligible", "intent": "information_seeking", "sentiment": "neutral",
                                 "lost_reason": "not_eligible: tenant in apartment, no roof rights",
                                 "summary": f"{first} rents a flat in {city}; not eligible without owner/society. "
                                            "Advised honestly; no further pursuit."})
            self.stage(lid, "disqualified", self.ts(t, 41))
            self.llm_rows(lid, conv, self.ts(t, 41), 2)
            self._finish(lid, persona)
            return
        prof.update(property_type=r.choice(["independent_house", "row_house", "villa"]),
                    ownership=r.choice(["owner", "owner", "family_owned"]))
        if persona == "low_bill":
            leads.update_profile(lid, prof, list(prof))
            self.say(conv, lid, "agent", f"With a Rs {bill:,} bill, solar would take a long time to pay back - I'd be "
                                         "honest that it may not be worth it right now.", self.ts(t, 37))
            db.update_lead(lid, {"disposition": "not_interested", "intent": "information_seeking", "sentiment": "neutral",
                                 "lost_reason": "no_need: bill too low for good payback",
                                 "summary": f"{first}'s bill (Rs {bill:,}) is too low for a good payback; advised honestly."})
            self.stage(lid, "lost", self.ts(t, 37))
            self.llm_rows(lid, conv, self.ts(t, 37), 2)
            self._finish(lid, persona)
            return
        prof["timeline"] = {"ready_buyer": "within_1_month", "explorer": "6_plus_months"}.get(
            persona, r.choice(["within_1_month", "1_3_months", "1_3_months", "3_6_months"]))
        if persona == "backup_seeker":
            prof["power_cuts_hours_per_day"] = r.choice([2, 3, 4])
        leads.update_profile(lid, prof, list(prof))
        sku = P["product"]
        units = bill / catalog.tariff_for(city)
        rec = catalog.recommend_size(bill, None, city, None, None, sku)
        kw = max(rec.get("recommended_kw") or 3, 3 if sku == "ARKA-HYBRID" else 2)
        q = catalog.quote(sku, catalog.nearest_size(sku, kw), 5 if sku == "ARKA-HYBRID" else None, city=city,
                          monthly_units=units)
        products.append(sku)
        db.insert("quotes", {"lead_id": lid, "sku": q["sku"], "kw": q["kw"], "battery_kwh": q.get("battery_kwh"),
                             "net_price": q["net_price_after_subsidy"], "quote_json": json.dumps(q),
                             "created_at": self.ts(t, 38)})
        db.insert("tool_calls", {"conversation_id": conv, "lead_id": lid, "name": "recommend_system", "input_json": "{}",
                                 "output_json": json.dumps(q), "success": 1, "latency_ms": 4, "created_at": self.ts(t, 38)})
        self.say(conv, lid, "agent", f"For your bill I'd suggest a {q['kw']:g} kW {q['product_name']}: "
                                     f"{q['display']['gross']} before subsidy, {q['display']['subsidy']} PM Surya Ghar "
                                     f"subsidy, so {q['display']['net_after_subsidy']} net, saving about "
                                     f"{q['display']['monthly_saving']} a month.", self.ts(t, 38))
        self.stage(lid, "quote_shared", self.ts(t, 38))
        turns += 2
        later = t + timedelta(minutes=50)
        if persona == "undecided_family":
            objections.append({"type": "family_approval", "detail": "needs to discuss with spouse", "resolved": False})
            self.say(conv, lid, "customer", "Sounds good, but I need to discuss with my wife first.", self.ts(later, 0))
            self.say(conv, lid, "agent", "Of course! Shall I schedule a call for both of you - maybe Sunday evening?", self.ts(later, 1))
        elif persona == "price_sensitive":
            objections.append({"type": "price", "detail": "finds the upfront amount high",
                               "resolved": r.random() < 0.4})
            self.say(conv, lid, "customer", "That's too expensive for us right now. Any discount?", self.ts(later, 0))
            self.say(conv, lid, "agent", "I understand. I can apply 3% off for upfront payment, or show you EMI options "
                                         "where the instalment is close to your monthly saving.", self.ts(later, 1))
            if r.random() < 0.3:
                db.insert("escalations", {"lead_id": lid, "conversation_id": conv, "category": "discount",
                                          "reason": "Customer asked for 15% discount", "priority": "normal",
                                          "status": r.choice(["open", "resolved"]), "summary": "",
                                          "created_at": self.ts(later, 1)})
        elif persona == "competitor_shopper":
            comp = r.choice(["QuickSun", "QuickSun", "BrightVolt"])
            competitors.append(comp)
            objections.append({"type": "competitor_cheaper", "detail": f"{comp} quoted lower", "resolved": r.random() < 0.5})
            self.say(conv, lid, "customer", f"{comp} quoted me less. Why Arka?", self.ts(later, 0))
            self.say(conv, lid, "agent", "Good to compare! Could you check whether their quote uses DCR panels (needed for "
                                         "the subsidy) and includes net-metering paperwork and a workmanship warranty?",
                     self.ts(later, 1))
        elif persona == "explorer":
            objections.append({"type": "wait_for_prices", "detail": "waiting for prices to fall", "resolved": False})
            self.say(conv, lid, "customer", "Just exploring for now, maybe next year when prices drop.", self.ts(later, 0))
        elif persona == "backup_seeker":
            self.say(conv, lid, "customer", "We need backup for power cuts, will the battery run the fridge and fans?",
                     self.ts(later, 0))
            if r.random() < 0.5:
                objections.append({"type": "price", "detail": "battery cost is high", "resolved": r.random() < 0.5})
        if r.random() < 0.18:
            objections.append({"type": r.choice(["subsidy_trust", "roof_damage", "monsoon", "payback_doubt"]),
                               "detail": "raised during discussion", "resolved": r.random() < 0.7})
        turns += 2
        # outcome
        p_conv = P["convert"] * (1.25 if source == "referral" else 0.75 if source == "meta_ads" else 1.0)
        outcome_at = later + timedelta(hours=r.uniform(1, 60))
        if outcome_at > clock.now() - timedelta(minutes=10):
            outcome_at = clock.now() - timedelta(minutes=r.uniform(10, 60))
        oat = self.ts(outcome_at, 0)
        disp, intent, sentiment, lost = "interested_undecided", "evaluating", r.choice(["positive", "neutral", "neutral"]), None
        if r.random() < p_conv:
            slot = clock.parse(oat) + timedelta(days=r.randint(1, 5))
            bid = db.insert("bookings", {"lead_id": lid, "slot_start": slot.isoformat(timespec="seconds"),
                                         "address": f"{city} - locality", "sku": sku, "kw": q["kw"], "status": "booked",
                                         "created_at": oat})
            self.say(conv, lid, "customer", "Ok, let's book the survey.", oat)
            self.say(conv, lid, "agent", "Booked! I've sent the Rs 999 refundable booking-token link.", oat)
            self.stage(lid, "survey_booked", oat)
            db.log_event(lid, "survey_booked", {"booking_id": bid}, at=oat)
            paid = r.random() < 0.82
            db.insert("payments", {"lead_id": lid, "booking_id": bid, "amount": 999, "purpose": "survey_token",
                                   "token": f"seed{lid}", "status": "paid" if paid else "created", "created_at": oat,
                                   "paid_at": oat if paid else None})
            if paid:
                self.stage(lid, "converted", oat)
                disp, intent, sentiment = "converted", "purchase_ready", "positive"
            else:
                disp, intent = "survey_booked", "purchase_ready"
            for o in objections:
                o["resolved"] = True
        else:
            roll = r.random()
            if persona == "explorer":
                self.stage(lid, "nurture", oat)
                disp, lost = "not_interested", "timing: buying next year"
            elif roll < 0.35:
                reason = {"price_sensitive": "price: budget", "competitor_shopper": "chose_competitor: went with cheaper quote",
                          "undecided_family": "timing: family not convinced", "backup_seeker": "price: battery too costly"}.get(
                    persona, "other: no clear reason")
                self.stage(lid, "lost", oat)
                disp, lost, sentiment = "not_interested", reason, r.choice(["neutral", "negative"])
            else:
                disp = {"undecided_family": "needs_family_approval", "price_sensitive": "price_objection",
                        "competitor_shopper": "comparing_competitors"}.get(persona, "interested_undecided")
                if r.random() < 0.5:
                    self.stage(lid, "qualified", oat)
                # pending follow-up in the future
                due = clock.now() + timedelta(hours=r.uniform(1, 40))
                db.insert("followups", {"lead_id": lid, "kind": "followup", "due_at": due.isoformat(timespec="seconds"),
                                        "channel": "whatsapp", "reason": disp.replace("_", " "),
                                        "context": "Address the open objection and offer the free survey",
                                        "status": "scheduled", "decided_by": r.choice(["llm+policy", "policy"]),
                                        "created_at": oat})
                db.update_lead(lid, {"next_best_action": f"whatsapp follow-up: {disp.replace('_', ' ')}"})
        obj_names = ", ".join(o["type"].replace("_", " ") for o in objections) or "none"
        summary = (f"{first} ({city}, {prof['property_type'].replace('_', ' ')}, bill Rs {bill:,}) was quoted "
                   f"{q['kw']:g} kW {sku.replace('ARKA-', '').title()} at {q['display']['net_after_subsidy']} net. "
                   f"Objections: {obj_names}. Outcome: {disp.replace('_', ' ')}.")
        db.update_lead(lid, {"disposition": disp, "intent": intent, "sentiment": sentiment, "summary": summary,
                             "objections": objections, "competitors": competitors, "interested_products": products,
                             "lost_reason": lost, "last_contact_at": oat})
        db.update("conversations", "id", conv, {"summary": summary, "disposition": disp, "analyzed": 1})
        self.llm_rows(lid, conv, oat, turns)
        if r.random() < 0.06:
            db.insert("quality_flags", {"lead_id": lid, "conversation_id": conv, "flag_type": r.choice(
                ["ungrounded_amount", "analyst_review"]), "severity": "medium",
                "detail": "Seeded example: reply quoted an EMI not returned by a tool (auto-rewritten).",
                "auto_fixed": 1, "created_at": oat})
        self._finish(lid, persona)

    def _finish(self, lid, persona):
        db.log_event(lid, "seed_persona", {"persona": persona})
        scoring.score_lead(lid)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--leads", type=int, default=90)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    db.reset_all()
    s = Seeder(random.Random(a.seed))
    for i in range(a.leads):
        s.run_lead(i)
    print(f"Seeded {a.leads} synthetic leads. Status mix:",
          {r['status']: r['n'] for r in db.query("SELECT status, COUNT(*) n FROM leads GROUP BY status")})


if __name__ == "__main__":
    main()
