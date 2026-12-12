"""Leads, funnel stages, qualification profile and consent.

Funnel (forward-only, except the side exits):
    new -> contacted -> engaged -> qualified -> quote_shared -> survey_booked -> converted
    side exits: nurture | lost | disqualified | do_not_contact

Conversion definition: site survey booked AND Rs 999 refundable booking token paid. This is the
point where the business commits a surveyor's time and the customer has put money down - the
strongest leading indicator of an installation order (historically ~65% survey->order).
"""
from __future__ import annotations

import json
import random
import re
import string
from typing import Any

from . import catalog, clock, db

STAGES = ["new", "contacted", "engaged", "qualified", "quote_shared", "survey_booked", "converted"]
SIDE_EXITS = ["nurture", "lost", "disqualified", "do_not_contact"]

PROFILE_FIELDS: dict[str, dict[str, Any]] = {
    "city": {"type": "string"},
    "property_type": {"type": "string", "enum": ["independent_house", "row_house", "villa", "apartment", "commercial", "farmhouse"]},
    "ownership": {"type": "string", "enum": ["owner", "family_owned", "tenant", "tenant_with_owner_consent"]},
    "roof_type": {"type": "string", "enum": ["rcc_flat", "sloped_tile", "metal_sheet", "other"]},
    "roof_area_sqft": {"type": "number"},
    "monthly_bill_inr": {"type": "number"},
    "monthly_units_kwh": {"type": "number"},
    "sanctioned_load_kw": {"type": "number"},
    "power_cuts_hours_per_day": {"type": "number"},
    "decision_maker": {"type": "string", "enum": ["self", "self_and_spouse", "family", "landlord", "other"]},
    "budget_inr": {"type": "number"},
    "financing_interest": {"type": "boolean"},
    "timeline": {"type": "string", "enum": ["immediate", "within_1_month", "1_3_months", "3_6_months", "6_plus_months", "just_exploring"]},
    "primary_motivation": {"type": "string", "enum": ["bill_savings", "power_backup", "environment", "property_value", "other"]},
    "interested_sku": {"type": "string", "enum": ["ARKA-ESSENTIAL", "ARKA-PRO", "ARKA-HYBRID", "undecided"]},
    "desired_kw": {"type": "number"},
    "address_area": {"type": "string"},
    "existing_solar": {"type": "boolean"},
    "referrer_phone": {"type": "string"},
}
REQUIRED_FOR_QUALIFICATION = ["city", "property_type", "ownership", "monthly_bill_inr", "timeline"]


def new_lead_id() -> str:
    return "L-" + "".join(random.choices(string.digits, k=5))


def create_lead(name: str, phone: str | None = None, email: str | None = None, city: str | None = None,
                source: str = "website", campaign: str | None = None, preferred_channel: str = "whatsapp",
                consent: dict | None = None, profile: dict | None = None, synthetic: int = 0,
                created_at: str | None = None) -> dict:
    # Dedupe on phone/email - a returning prospect must map onto the same lead (memory continuity).
    if phone or email:
        existing = db.query_one("SELECT id FROM leads WHERE (phone = ? AND ? != '') OR (email = ? AND ? != '')",
                                [phone or "", phone or "", email or "", email or ""])
        if existing:
            db.log_event(existing["id"], "lead_duplicate_merged", {"source": source})
            return db.get_lead(existing["id"])
    lead_id = new_lead_id()
    while db.query_one("SELECT 1 FROM leads WHERE id = ?", [lead_id]):
        lead_id = new_lead_id()
    consent = consent or {}
    now = created_at or clock.now_iso()
    prof = dict(profile or {})
    if city:
        prof.setdefault("city", city)
    db.insert("leads", {
        "id": lead_id, "name": name, "phone": phone, "email": email, "city": city,
        "source": source, "campaign": campaign, "created_at": now, "updated_at": now, "status": "new",
        "profile_json": json.dumps(prof), "preferred_channel": preferred_channel,
        "consent_whatsapp": int(consent.get("whatsapp", True)), "consent_sms": int(consent.get("sms", True)),
        "consent_email": int(consent.get("email", True)), "consent_call": int(consent.get("call", True)),
        "synthetic": synthetic,
    })
    db.log_event(lead_id, "lead_created", {"source": source, "campaign": campaign}, at=now)
    return db.get_lead(lead_id)


def advance_stage(lead_id: str, stage: str, reason: str = "", at: str | None = None) -> bool:
    """Move a lead forward in the funnel (never backwards). Side exits always apply."""
    lead = db.get_lead(lead_id)
    if not lead:
        return False
    cur = lead["status"]
    if cur == "do_not_contact" and stage != "do_not_contact":
        return False
    if stage in SIDE_EXITS:
        if cur == "converted" and stage != "do_not_contact":
            return False
        if cur == stage:
            return False
    elif cur in STAGES and STAGES.index(stage) <= STAGES.index(cur):
        return False
    db.update_lead(lead_id, {"status": stage})
    if stage in STAGES:
        # A lead that jumps ahead (e.g. books a survey straight after a quote) implicitly passed the
        # intermediate stages - record them (flagged implied) so funnel counts stay monotonic.
        start = STAGES.index(cur) + 1 if cur in STAGES else 1
        done = {e["type"][6:] for e in db.query("SELECT type FROM events WHERE lead_id=? AND type LIKE 'stage_%'",
                                                 [lead_id])}
        for s in STAGES[start:STAGES.index(stage)]:
            if s not in done:
                db.log_event(lead_id, f"stage_{s}", {"from": cur, "implied": True}, at=at)
    db.log_event(lead_id, f"stage_{stage}", {"from": cur, "reason": reason}, at=at)
    return True


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"[\d.,]+", str(v))
    return float(m.group(0).replace(",", "")) if m else None


def update_profile(lead_id: str, fields: dict, confirmed_fields: list[str] | None = None,
                   source: str = "conversation") -> dict:
    """Merge facts into the profile. Detects contradictions instead of silently overwriting.

    A changed value is accepted only if the field is listed in `confirmed_fields` (the agent asked
    the customer and they confirmed); otherwise the new value is parked in `_unconfirmed` and the
    conflict is returned so the agent asks a clarifying question.
    """
    lead = db.get_lead(lead_id)
    profile: dict = lead["profile"] or {}
    history: list = lead["profile_history"] or []
    confirmed = set(confirmed_fields or [])
    unconfirmed: dict = profile.get("_unconfirmed", {})
    conflicts, accepted, ignored = [], {}, {}
    for key, value in (fields or {}).items():
        if key not in PROFILE_FIELDS or value in (None, ""):
            ignored[key] = value
            continue
        spec = PROFILE_FIELDS[key]
        if spec["type"] == "number":
            value = _num(value)
            if value is None:
                ignored[key] = fields[key]
                continue
        if "enum" in spec and value not in spec["enum"]:
            ignored[key] = value
            continue
        old = profile.get(key)
        differs = old is not None and (
            abs(float(old) - float(value)) > 0.25 * max(abs(float(old)), 1) if spec["type"] == "number"
            else str(old).lower() != str(value).lower())
        if differs and key not in confirmed:
            conflicts.append({"field": key, "previous_value": old, "new_value": value,
                              "action": "Ask the customer which is correct, then call update_lead_profile "
                                        "again with the field in confirmed_fields."})
            unconfirmed[key] = value
            continue
        profile[key] = value
        unconfirmed.pop(key, None)
        accepted[key] = value
        history.append({"field": key, "value": value, "previous": old, "at": clock.now_iso(), "source": source})
    profile["_unconfirmed"] = unconfirmed
    sanity = sanity_checks(profile)
    db.update_lead(lead_id, {"profile": profile, "profile_history": history[-200:],
                             **({"city": profile["city"]} if "city" in accepted else {})})
    qual = qualification(profile)
    if qual["status"] == "qualified":
        advance_stage(lead_id, "qualified", "qualification criteria met")
    elif qual["status"] == "disqualified":
        db.log_event(lead_id, "disqualification_signal", {"reasons": qual["reasons"]})
    return {"accepted": accepted, "ignored_invalid": ignored, "conflicts": conflicts,
            "sanity_warnings": sanity, "qualification": qual,
            "profile": {k: v for k, v in profile.items() if not k.startswith("_")}}


def sanity_checks(p: dict) -> list[str]:
    """Cross-field consistency checks - catches incomplete or contradictory information."""
    w = []
    bill, units, roof = _num(p.get("monthly_bill_inr")), _num(p.get("monthly_units_kwh")), _num(p.get("roof_area_sqft"))
    kw = _num(p.get("desired_kw"))
    if bill and units:
        implied = bill / units
        if implied < 3 or implied > 18:
            w.append(f"Bill Rs {bill:,.0f} and {units:,.0f} units imply Rs {implied:.1f}/unit, which is unusual "
                     "(typical Rs 6-12). Confirm one of them, ideally from the latest bill.")
    if kw and roof and roof < kw * 100 * 0.9:
        w.append(f"{kw:g} kW needs about {kw * 100:,.0f} sq ft of shadow-free roof but the roof is ~{roof:,.0f} sq ft.")
    if kw and bill and bill < kw * 500:
        w.append(f"A {kw:g} kW system is oversized for a Rs {bill:,.0f} monthly bill; net-metering credits for "
                 "surplus are paid at a low rate, so a smaller system has better payback.")
    if p.get("property_type") == "apartment" and p.get("ownership") in ("owner", "family_owned") and roof and roof > 0:
        w.append("Apartment owners rarely have exclusive roof rights - confirm whether the roof belongs to the "
                 "society (if so, this is a housing-society project -> human specialist).")
    if bill is not None and bill < 800:
        w.append("Bill below Rs 800/month - payback will be long; be honest about it.")
    if p.get("ownership") == "tenant":
        w.append("Tenant without owner consent - not eligible for subsidy in own name; needs owner NOC.")
    return w


def qualification(p: dict) -> dict:
    missing = [f for f in REQUIRED_FOR_QUALIFICATION if p.get(f) in (None, "")]
    reasons = []
    cities = [c.lower() for c in catalog.catalog()["company"]["service_cities"]]
    if p.get("city") and str(p["city"]).lower() not in cities:
        reasons.append(f"City '{p['city']}' is outside the service area.")
    if p.get("ownership") == "tenant":
        reasons.append("Tenant without owner consent.")
    if p.get("property_type") in ("commercial",):
        reasons.append("Commercial property - route to commercial team (human).")
    if p.get("existing_solar") is True:
        reasons.append("Already has rooftop solar (subsidy already used).")
    bill = _num(p.get("monthly_bill_inr"))
    if bill is not None and bill < 800:
        reasons.append("Monthly bill below Rs 800 - weak economics.")
    if reasons:
        return {"status": "disqualified", "reasons": reasons, "missing": missing}
    if missing:
        return {"status": "in_progress", "missing": missing,
                "hint": "Ask for missing facts naturally, one or two at a time."}
    if p.get("timeline") in ("6_plus_months", "just_exploring"):
        return {"status": "nurture", "reasons": ["Long buying timeline."], "missing": []}
    return {"status": "qualified", "missing": [], "reasons": []}


def channel_allowed(lead: dict, channel: str) -> tuple[bool, str]:
    if lead.get("opted_out"):
        return False, "lead opted out of all communication"
    col = {"whatsapp": "consent_whatsapp", "sms": "consent_sms", "email": "consent_email",
           "call": "consent_call", "web": None}.get(channel)
    if col is None:
        return True, "web chat is customer-initiated"
    if not lead.get(col):
        return False, f"no consent for {channel}"
    if channel == "email" and not lead.get("email"):
        return False, "no email address"
    if channel in ("whatsapp", "sms", "call") and not lead.get("phone"):
        return False, "no phone number"
    return True, "ok"


def record_opt_out(lead_id: str, scope: str = "all", reason: str = "customer request") -> dict:
    now = clock.now_iso()
    if scope == "all":
        db.update_lead(lead_id, {"opted_out": 1, "opted_out_at": now, "opt_out_reason": reason,
                                 "consent_whatsapp": 0, "consent_sms": 0, "consent_email": 0, "consent_call": 0,
                                 "disposition": "opted_out"})
        advance_stage(lead_id, "do_not_contact", reason)
        db.execute("UPDATE followups SET status='cancelled', skip_reason='opt-out' "
                   "WHERE lead_id=? AND status='scheduled'", [lead_id])
    else:
        col = f"consent_{scope}"
        if col in ("consent_whatsapp", "consent_sms", "consent_email", "consent_call"):
            db.update_lead(lead_id, {col: 0})
            db.execute("UPDATE followups SET status='cancelled', skip_reason='channel opt-out' "
                       "WHERE lead_id=? AND status='scheduled' AND channel=?", [lead_id, scope])
    db.log_event(lead_id, "opted_out", {"scope": scope, "reason": reason})
    return {"opted_out": True, "scope": scope}
