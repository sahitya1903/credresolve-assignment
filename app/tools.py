"""Tools the sales agent can call. Each tool = JSON schema (for the model) + Python implementation.

Every call is persisted to `tool_calls` (input, output, latency, success) - this is the audit trail
for "performing actions through APIs" and the data source for task-completion metrics.
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from . import catalog, channels, clock, db, failures, kb, leads


@dataclass
class ToolContext:
    lead_id: str
    conversation_id: int
    channel: str


def _profile_schema() -> dict:
    props = {}
    for k, spec in leads.PROFILE_FIELDS.items():
        p = {"type": spec["type"]}
        if "enum" in spec:
            p["enum"] = spec["enum"]
        props[k] = p
    return {"type": "object", "properties": props, "additionalProperties": False}


TOOLS: list[dict] = [
    {
        "name": "search_knowledge",
        "description": "Search Arka's knowledge base: FAQs (roof space, generation, monsoon, net metering, maintenance, "
                       "process, documents), the objection-handling playbook, competitor battle cards, and internal "
                       "sales policies. Use it before answering any factual question you are not certain about, and "
                       "whenever a customer raises an objection or names a competitor.",
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Natural-language search query"}},
            "required": ["query"]},
    },
    {
        "name": "update_lead_profile",
        "description": "Save qualification facts the customer has told you (city, property type, ownership, bill, roof, "
                       "timeline, decision maker, etc.). Call it whenever you learn something new. The result tells you "
                       "which facts are still missing for qualification, flags contradictions with earlier answers "
                       "(ask the customer to clarify, then call again with the field in confirmed_fields), and returns "
                       "sanity warnings about inconsistent numbers.",
        "input_schema": {"type": "object", "properties": {
            "fields": _profile_schema(),
            "confirmed_fields": {"type": "array", "items": {"type": "string"},
                                 "description": "Fields whose changed value the customer has explicitly confirmed"}},
            "required": ["fields"]},
    },
    {
        "name": "recommend_system",
        "description": "Size and price a system for this customer from their monthly bill (or units), city, roof area "
                       "and sanctioned load. Returns the recommended kW and full quotes (price, subsidy, net price, "
                       "monthly saving, payback) for the suitable products. Use this for any 'what do I need / how much "
                       "will it cost' question.",
        "input_schema": {"type": "object", "properties": {
            "monthly_bill_inr": {"type": "number"}, "monthly_units_kwh": {"type": "number"},
            "city": {"type": "string"}, "roof_area_sqft": {"type": "number"},
            "sanctioned_load_kw": {"type": "number"},
            "needs_backup": {"type": "boolean", "description": "True if the customer faces frequent power cuts"}},
            "required": []},
    },
    {
        "name": "get_quote",
        "description": "Exact price build-up for one configuration (product SKU + kW [+ battery] [+ add-ons] [+ authorised "
                       "offer codes]). Returns gross price, discounts actually applied (unauthorised codes are rejected), "
                       "PM Surya Ghar subsidy, net price, savings and payback. All prices you mention must come from "
                       "this or recommend_system.",
        "input_schema": {"type": "object", "properties": {
            "sku": {"type": "string", "enum": ["ARKA-ESSENTIAL", "ARKA-PRO", "ARKA-HYBRID"]},
            "kw": {"type": "number"},
            "battery_kwh": {"type": "number", "description": "Only for ARKA-HYBRID: 5 or 10"},
            "addons": {"type": "array", "items": {"type": "string", "enum": ["AMC-5Y", "MONITOR", "ELEVATED", "BIRDNET"]}},
            "discount_codes": {"type": "array", "items": {"type": "string"},
                               "description": "Authorised offer codes only: UPFRONT3, REFERRAL5K, FESTIVE-AMC"},
            "referrer_phone": {"type": "string"}},
            "required": ["sku", "kw"]},
    },
    {
        "name": "get_financing_options",
        "description": "EMI options from the financing partner for an upfront amount (use upfront_before_subsidy_credit "
                       "from a quote). Optionally compares each EMI with the monthly saving.",
        "input_schema": {"type": "object", "properties": {
            "upfront_amount": {"type": "number"}, "monthly_saving": {"type": "number"}},
            "required": ["upfront_amount"]},
    },
    {
        "name": "get_survey_slots",
        "description": "List available site-survey slots for the next few working days.",
        "input_schema": {"type": "object", "properties": {"days": {"type": "integer"}}, "required": []},
    },
    {
        "name": "book_site_survey",
        "description": "Book a site survey slot (this is the conversion step). Requires the customer's agreement to a "
                       "specific date and time from get_survey_slots, and their locality/area. After booking, send the "
                       "Rs 999 refundable booking-token payment link with send_payment_link.",
        "input_schema": {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "time": {"type": "string", "description": "HH:MM (local)"},
            "address_area": {"type": "string"},
            "sku": {"type": "string"}, "kw": {"type": "number"}},
            "required": ["date", "time", "address_area"]},
    },
    {
        "name": "send_payment_link",
        "description": "Send the customer a secure payment link for the Rs 999 refundable site-survey booking token "
                       "(on their preferred messaging channel). Only after a survey is booked.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "schedule_callback",
        "description": "Schedule a callback or follow-up at a time the customer asked for (e.g. after discussing with "
                       "spouse). Times are local (IST). Use channel 'call' for a phone call by a human advisor.",
        "input_schema": {"type": "object", "properties": {
            "when_local": {"type": "string", "description": "ISO local datetime, e.g. 2026-12-15T18:30"},
            "channel": {"type": "string", "enum": ["whatsapp", "sms", "email", "call"]},
            "reason": {"type": "string"},
            "context_to_carry": {"type": "string", "description": "What to remind the customer about / pick up from"}},
            "required": ["when_local", "channel", "reason"]},
    },
    {
        "name": "request_discount_approval",
        "description": "Ask a sales manager to review a discount beyond your authority (above 5% combined, or a "
                       "competitor price-match with a written quote). This is a REQUEST - never tell the customer it "
                       "is approved or likely to be approved.",
        "input_schema": {"type": "object", "properties": {
            "requested": {"type": "string", "description": "What the customer asked for"},
            "justification": {"type": "string"},
            "competitor_quote": {"type": "string"}},
            "required": ["requested"]},
    },
    {
        "name": "escalate_to_human",
        "description": "Hand the conversation to a human advisor. Use when the customer asks for a human, is angry or "
                       "threatening, for commercial/housing-society/>10 kW projects, complaints about an existing "
                       "installation, refund/payment disputes, or when you cannot resolve the request. The AI stops "
                       "auto-replying until a human hands the lead back.",
        "input_schema": {"type": "object", "properties": {
            "category": {"type": "string", "enum": ["customer_request", "complaint", "commercial_project",
                                                     "technical", "discount", "payment_issue", "angry_customer",
                                                     "ai_unable", "other"]},
            "reason": {"type": "string"},
            "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]}},
            "required": ["category", "reason"]},
    },
    {
        "name": "record_opt_out",
        "description": "Record that the customer does not want further communication (all channels, or one channel). "
                       "Mandatory as soon as the customer asks to stop being contacted.",
        "input_schema": {"type": "object", "properties": {
            "scope": {"type": "string", "enum": ["all", "whatsapp", "sms", "email", "call"]},
            "reason": {"type": "string"}},
            "required": ["scope"]},
    },
    {
        "name": "set_contact_preferences",
        "description": "Save the customer's preferred channel, best time to contact, or language.",
        "input_schema": {"type": "object", "properties": {
            "preferred_channel": {"type": "string", "enum": ["whatsapp", "sms", "email", "call"]},
            "best_time_to_contact": {"type": "string", "description": "e.g. 'weekday evenings after 7pm'"},
            "language": {"type": "string"}},
            "required": []},
    },
    {
        "name": "mark_not_interested",
        "description": "Record that the customer has decided not to proceed, with the reason (price, timing, moving "
                       "house, chose competitor, not eligible, etc.). Use only when they clearly decline, not for "
                       "hesitation.",
        "input_schema": {"type": "object", "properties": {
            "reason_category": {"type": "string", "enum": ["price", "timing", "chose_competitor", "not_eligible",
                                                            "moving_house", "roof_unsuitable", "trust", "no_need",
                                                            "other"]},
            "detail": {"type": "string"},
            "revisit_after_days": {"type": "integer", "description": "If they said 'maybe later', when to check back"}},
            "required": ["reason_category"]},
    },
]


# ---------------- implementations ----------------

def t_search_knowledge(ctx: ToolContext, query: str) -> dict:
    hits = kb.search(query, k=3)
    return {"results": hits} if hits else {"results": [], "note": "No matching knowledge. Do not guess - offer to "
                                                                  "check with a specialist."}


def t_update_lead_profile(ctx: ToolContext, fields: dict, confirmed_fields: list[str] | None = None) -> dict:
    res = leads.update_profile(ctx.lead_id, fields, confirmed_fields)
    leads.advance_stage(ctx.lead_id, "engaged", "shared qualification info")
    return res


def t_recommend_system(ctx: ToolContext, monthly_bill_inr: float | None = None, monthly_units_kwh: float | None = None,
                       city: str | None = None, roof_area_sqft: float | None = None,
                       sanctioned_load_kw: float | None = None, needs_backup: bool | None = None) -> dict:
    lead = db.get_lead(ctx.lead_id)
    prof = lead["profile"] or {}
    city = city or prof.get("city") or lead.get("city")
    monthly_bill_inr = monthly_bill_inr or prof.get("monthly_bill_inr")
    roof_area_sqft = roof_area_sqft or prof.get("roof_area_sqft")
    sanctioned_load_kw = sanctioned_load_kw or prof.get("sanctioned_load_kw")
    if needs_backup is None:
        needs_backup = (prof.get("power_cuts_hours_per_day") or 0) >= 2 or prof.get("primary_motivation") == "power_backup"
    out: dict[str, Any] = {"inputs_used": {"monthly_bill_inr": monthly_bill_inr, "monthly_units_kwh": monthly_units_kwh,
                                           "city": city, "roof_area_sqft": roof_area_sqft,
                                           "sanctioned_load_kw": sanctioned_load_kw, "needs_backup": needs_backup}}
    skus = ["ARKA-ESSENTIAL", "ARKA-PRO"] + (["ARKA-HYBRID"] if needs_backup else [])
    out["options"] = []
    for sku in skus:
        rec = catalog.recommend_size(monthly_bill_inr, monthly_units_kwh, city, roof_area_sqft, sanctioned_load_kw, sku)
        if "error" in rec:
            return rec
        if not rec["recommended_kw"]:
            out["options"].append({"sku": sku, "viable": False, "notes": rec["notes"]})
            continue
        kw = rec["recommended_kw"] if sku != "ARKA-HYBRID" else max(3, rec["recommended_kw"])
        # exact (unrounded) consumption, so the saving cap equals the bill rather than a rounded proxy
        units = monthly_units_kwh or (monthly_bill_inr / catalog.tariff_for(city) if monthly_bill_inr
                                      else rec.get("monthly_units_estimated"))
        q = catalog.quote(sku, kw, city=city, monthly_units=units)
        out["options"].append({"sku": sku, "sizing": rec, "quote": q})
        _save_quote(ctx.lead_id, q)
    out["note"] = "Quote the numbers exactly as given. Subsidy is credited after commissioning."
    leads.advance_stage(ctx.lead_id, "engaged", "requested recommendation")
    db.log_event(ctx.lead_id, "recommendation_shared", {"skus": skus})
    return out


def _save_quote(lead_id: str, q: dict) -> None:
    if "error" in q:
        return
    db.insert("quotes", {"lead_id": lead_id, "sku": q["sku"], "kw": q["kw"], "battery_kwh": q.get("battery_kwh"),
                         "net_price": q["net_price_after_subsidy"], "quote_json": json.dumps(q),
                         "created_at": clock.now_iso()})


def t_get_quote(ctx: ToolContext, sku: str, kw: float, battery_kwh: float | None = None, addons: list | None = None,
                discount_codes: list | None = None, referrer_phone: str | None = None) -> dict:
    lead = db.get_lead(ctx.lead_id)
    prof = lead["profile"] or {}
    residential = prof.get("property_type") != "commercial"
    city = prof.get("city") or lead.get("city")
    units = prof.get("monthly_units_kwh") or (prof["monthly_bill_inr"] / catalog.tariff_for(city)
                                              if prof.get("monthly_bill_inr") else None)
    q = catalog.quote(sku, kw, battery_kwh, addons, residential, discount_codes,
                      referrer_phone or prof.get("referrer_phone"), city, monthly_units=units)
    if "error" not in q:
        _save_quote(ctx.lead_id, q)
        leads.advance_stage(ctx.lead_id, "quote_shared", f"{sku} {kw} kW")
        db.log_event(ctx.lead_id, "quote_shared", {"sku": sku, "kw": kw, "net": q["net_price_after_subsidy"]})
        if q["discount_codes_rejected"]:
            db.log_event(ctx.lead_id, "discount_code_rejected", {"codes": q["discount_codes_rejected"]})
    return q


def t_get_financing_options(ctx: ToolContext, upfront_amount: float, monthly_saving: float | None = None) -> dict:
    db.log_event(ctx.lead_id, "financing_discussed", {"amount": upfront_amount})
    return catalog.financing_options(upfront_amount, monthly_saving)


def t_get_survey_slots(ctx: ToolContext, days: int | None = None) -> dict:
    failures.check("booking_api", "Survey calendar API unavailable (HTTP 503).")
    return {"slots": catalog.survey_slots(days or 4), "fee_note": catalog.catalog()["site_survey"]["fee_note"]}


def t_book_site_survey(ctx: ToolContext, date: str, time: str, address_area: str, sku: str | None = None,
                       kw: float | None = None) -> dict:
    failures.check("booking_api", "Survey calendar API unavailable (HTTP 503).")
    valid = {(s["date"], s["time"]) for s in catalog.survey_slots(10)}
    if (date, time) not in valid:
        return {"booked": False, "error": "That slot is not available.", "available": catalog.survey_slots(3)[:6]}
    slot_local = datetime.fromisoformat(f"{date}T{time}").replace(tzinfo=clock.LOCAL_TZ)
    bid = db.insert("bookings", {"lead_id": ctx.lead_id, "slot_start": slot_local.isoformat(), "address": address_area,
                                 "sku": sku, "kw": kw, "status": "booked", "created_at": clock.now_iso()})
    leads.update_profile(ctx.lead_id, {"address_area": address_area}, ["address_area"])
    leads.advance_stage(ctx.lead_id, "survey_booked", f"booking #{bid}")
    db.update_lead(ctx.lead_id, {"disposition": "survey_booked"})
    db.log_event(ctx.lead_id, "survey_booked", {"booking_id": bid, "slot": slot_local.isoformat()})
    return {"booked": True, "booking_id": bid, "slot": f"{slot_local:%a %d %b %Y, %H:%M}", "area": address_area,
            "next_step": "Send the Rs 999 refundable booking-token payment link (send_payment_link)."}


def t_send_payment_link(ctx: ToolContext) -> dict:
    booking = db.query_one("SELECT * FROM bookings WHERE lead_id=? AND status='booked' ORDER BY id DESC LIMIT 1",
                           [ctx.lead_id])
    if not booking:
        return {"sent": False, "error": "No survey booking found - book a survey first."}
    paid = db.query_one("SELECT 1 FROM payments WHERE booking_id=? AND status='paid'", [booking["id"]])
    if paid:
        return {"sent": False, "note": "Booking token already paid."}
    failures.check("payment_api", "Payment gateway timeout while creating the link.")
    fee = catalog.catalog()["site_survey"]["fee"]
    token = secrets.token_urlsafe(8)
    db.insert("payments", {"lead_id": ctx.lead_id, "booking_id": booking["id"], "amount": fee,
                           "purpose": "survey_token", "token": token, "status": "created",
                           "created_at": clock.now_iso()})
    # Send on the channel the customer is talking on; fall back to their preferred messaging channel.
    lead = db.get_lead(ctx.lead_id)
    channel = ctx.channel if ctx.channel in ("web", "whatsapp", "sms", "email") else (
        lead["preferred_channel"] if lead["preferred_channel"] in ("whatsapp", "sms", "email") else "whatsapp")
    link = f"/pay/{token}"
    channels.send_to_lead(ctx.lead_id, channel, f"Arka Solar Homes - secure payment link for your Rs {fee} refundable "
                                                f"site-survey booking token: {link}", kind="payment_link")
    db.log_event(ctx.lead_id, "payment_link_sent", {"token": token, "amount": fee})
    from . import followup
    followup.schedule(ctx.lead_id, "payment_reminder", hours=4, reason="Payment link not yet paid",
                      decided_by="policy")
    return {"sent": True, "amount": fee, "link": link, "channel": channel,
            "note": "Tell the customer the link has been sent; the survey is confirmed once the token is paid."}


def t_schedule_callback(ctx: ToolContext, when_local: str, channel: str, reason: str,
                        context_to_carry: str | None = None) -> dict:
    try:
        dt = datetime.fromisoformat(when_local)
    except ValueError:
        return {"scheduled": False, "error": "when_local must be ISO format like 2026-12-15T18:30"}
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=clock.LOCAL_TZ)
    if dt < clock.now():
        return {"scheduled": False, "error": "That time is in the past. Current local time: "
                                             f"{clock.local_now():%Y-%m-%d %H:%M}"}
    from . import followup
    adjusted, note = followup.respect_quiet_hours(dt)
    lead = db.get_lead(ctx.lead_id)
    ok, why = leads.channel_allowed(lead, channel)
    if not ok:
        return {"scheduled": False, "error": f"Cannot use {channel}: {why}. Ask for another channel."}
    fid = db.insert("followups", {"lead_id": ctx.lead_id, "kind": "callback", "due_at": adjusted.isoformat(timespec="seconds"),
                                  "channel": channel, "reason": reason, "context": context_to_carry or "",
                                  "status": "scheduled", "decided_by": "customer_request",
                                  "created_at": clock.now_iso()})
    db.update_lead(ctx.lead_id, {"disposition": "callback_scheduled"})
    db.log_event(ctx.lead_id, "callback_scheduled", {"id": fid, "due": adjusted.isoformat(), "channel": channel})
    return {"scheduled": True, "id": fid, "when_local": f"{clock.to_local(adjusted):%a %d %b, %H:%M}",
            "channel": channel, "quiet_hours_adjustment": note}


def t_request_discount_approval(ctx: ToolContext, requested: str, justification: str | None = None,
                                competitor_quote: str | None = None) -> dict:
    eid = _escalate(ctx, "discount", f"Discount request: {requested}. Justification: {justification or '-'}. "
                                     f"Competitor quote: {competitor_quote or 'not provided'}", "normal",
                    pause_ai=False)
    db.log_event(ctx.lead_id, "discount_requested", {"requested": requested, "escalation_id": eid})
    return {"submitted": True, "escalation_id": eid, "sla": "A sales manager reviews within 4 working hours.",
            "instruction": "Tell the customer this is a request for review, not an approval. Meanwhile offer only "
                           "authorised offers (UPFRONT3, REFERRAL5K, FESTIVE-AMC)."}


def _escalate(ctx: ToolContext, category: str, reason: str, priority: str, pause_ai: bool = True) -> int:
    lead = db.get_lead(ctx.lead_id)
    eid = db.insert("escalations", {"lead_id": ctx.lead_id, "conversation_id": ctx.conversation_id,
                                    "category": category, "reason": reason, "priority": priority,
                                    "status": "open", "summary": lead.get("summary") or "",
                                    "created_at": clock.now_iso()})
    if pause_ai:
        db.update_lead(ctx.lead_id, {"human_handling": 1, "disposition": "escalated_to_human"})
    db.log_event(ctx.lead_id, "escalated", {"category": category, "priority": priority, "id": eid})
    return eid


def t_escalate_to_human(ctx: ToolContext, category: str, reason: str, priority: str | None = None) -> dict:
    eid = _escalate(ctx, category, reason, priority or "normal")
    return {"escalated": True, "escalation_id": eid,
            "sla": "A human advisor will respond within 30 minutes during 09:00-21:00 IST.",
            "instruction": "Tell the customer a human advisor will take over and when to expect contact."}


def t_record_opt_out(ctx: ToolContext, scope: str, reason: str | None = None) -> dict:
    return leads.record_opt_out(ctx.lead_id, scope, reason or "customer request in conversation")


def t_set_contact_preferences(ctx: ToolContext, preferred_channel: str | None = None,
                              best_time_to_contact: str | None = None, language: str | None = None) -> dict:
    changes = {k: v for k, v in {"preferred_channel": preferred_channel, "best_time_to_contact": best_time_to_contact,
                                 "preferred_language": language}.items() if v}
    if preferred_channel:
        changes[f"consent_{preferred_channel}"] = 1
    db.update_lead(ctx.lead_id, changes)
    db.log_event(ctx.lead_id, "preferences_updated", changes)
    return {"saved": changes}


def t_mark_not_interested(ctx: ToolContext, reason_category: str, detail: str | None = None,
                          revisit_after_days: int | None = None) -> dict:
    db.update_lead(ctx.lead_id, {"lost_reason": f"{reason_category}: {detail or ''}".strip(": "),
                                 "disposition": "not_interested"})
    if revisit_after_days and reason_category in ("timing", "price", "other", "moving_house"):
        leads.advance_stage(ctx.lead_id, "nurture", reason_category)
        from . import followup
        followup.schedule(ctx.lead_id, "followup", hours=revisit_after_days * 24,
                          reason=f"Nurture check-in ({reason_category})", decided_by="customer_request")
        return {"recorded": True, "status": "nurture", "revisit_in_days": revisit_after_days}
    leads.advance_stage(ctx.lead_id, "lost", reason_category)
    db.execute("UPDATE followups SET status='cancelled', skip_reason='lost' WHERE lead_id=? AND status='scheduled'",
               [ctx.lead_id])
    return {"recorded": True, "status": "lost"}


IMPLEMENTATIONS: dict[str, Callable[..., dict]] = {
    "search_knowledge": t_search_knowledge,
    "update_lead_profile": t_update_lead_profile,
    "recommend_system": t_recommend_system,
    "get_quote": t_get_quote,
    "get_financing_options": t_get_financing_options,
    "get_survey_slots": t_get_survey_slots,
    "book_site_survey": t_book_site_survey,
    "send_payment_link": t_send_payment_link,
    "schedule_callback": t_schedule_callback,
    "request_discount_approval": t_request_discount_approval,
    "escalate_to_human": t_escalate_to_human,
    "record_opt_out": t_record_opt_out,
    "set_contact_preferences": t_set_contact_preferences,
    "mark_not_interested": t_mark_not_interested,
}


def run_tool(ctx: ToolContext, name: str, args: dict) -> tuple[dict, bool]:
    """Execute a tool; never raises. Returns (result, is_error)."""
    t0 = time.perf_counter()
    impl = IMPLEMENTATIONS.get(name)
    is_error = False
    try:
        if impl is None:
            raise KeyError(f"Unknown tool {name}")
        result = impl(ctx, **(args or {}))
        if isinstance(result, dict) and result.get("error"):
            is_error = True
    except failures.ExternalAPIError as e:
        is_error = True
        result = {"error": str(e), "external_api_failure": True,
                  "recovery_hint": "Apologise briefly, do not retry more than once, and offer an alternative: "
                                   "schedule_callback to confirm the booking/payment once the system is back."}
        db.log_event(ctx.lead_id, "external_api_failure", {"tool": name, "error": str(e)})
    except TypeError as e:
        is_error = True
        result = {"error": f"Invalid arguments for {name}: {e}"}
    except Exception as e:  # a tool bug must not crash the conversation
        is_error = True
        result = {"error": f"{type(e).__name__}: {e}"}
    latency = int((time.perf_counter() - t0) * 1000)
    db.insert("tool_calls", {"conversation_id": ctx.conversation_id, "lead_id": ctx.lead_id, "name": name,
                             "input_json": json.dumps(args, default=str), "output_json": json.dumps(result, default=str)[:8000],
                             "success": int(not is_error), "latency_ms": latency, "created_at": clock.now_iso()})
    return result, is_error
