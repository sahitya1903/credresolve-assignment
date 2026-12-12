"""Autonomous follow-up engine - "the LLM proposes, the policy disposes".

Decisions per lead (re-made after every interaction and on every scheduler tick):
  WHO    needs a follow-up   - every open lead not stopped by the rules below
  WHEN   next touch          - disposition-based default cadence, adjusted by the analysis model's proposal
                               (clamped to policy bounds), exponential back-off when unanswered,
                               shifted out of quiet hours (21:00-09:00 IST) and towards the customer's best time
  WHERE  channel             - model proposal -> preferred channel -> consented fallbacks; rotate after 2
                               unanswered touches on the same channel; 'call' becomes a task for a human
  WHAT   context to carry    - last summary, latest quote, open objections, the 'angle' from analysis
  STOP   pursuing            - opt-out, lost/disqualified, human owns the lead, 5 unanswered attempts (-> nurture),
                               model's explicit stop reason
  HUMAN  intervention        - analysis says needs_human, or a hot lead has gone 3 touches without reply,
                               or negative sentiment
Consent and quiet hours are re-checked at send time, not only at planning time.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from . import channels, clock, db, guardrails, leads, llm, prompts
from .config import settings

DEFAULT_HOURS = {
    "new_lead": 0, "in_conversation": 24, "interested_undecided": 24, "needs_family_approval": 48,
    "price_objection": 48, "comparing_competitors": 24, "quote_shared": 24, "no_response": 24,
}
BACKOFF_HOURS = [24, 48, 96, 168]
CHANNEL_ORDER = ["whatsapp", "sms", "email"]
FOLLOWUP_KINDS = ("followup",)


def respect_quiet_hours(dt: datetime, best_time: str | None = None) -> tuple[datetime, str | None]:
    local = clock.to_local(dt)
    start, end = settings.quiet_hours_end, settings.quiet_hours_start   # allowed window [09:00, 21:00)
    note = None
    if local.hour >= end:
        local = (local + timedelta(days=1)).replace(hour=start, minute=30, second=0, microsecond=0)
        note = "moved to next morning (quiet hours)"
    elif local.hour < start:
        local = local.replace(hour=start, minute=30, second=0, microsecond=0)
        note = "moved to 09:30 (quiet hours)"
    if best_time and "even" in best_time.lower() and local.hour < 18:
        local = local.replace(hour=18, minute=30, second=0, microsecond=0)
        note = "aligned to customer's preferred evening time"
    elif best_time and "morning" in best_time.lower() and local.hour >= 12:
        local = (local + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        note = "aligned to customer's preferred morning time"
    return local.astimezone(clock.now().tzinfo), note


def choose_channel(lead: dict, proposed: str | None = None) -> str | None:
    attempts = lead.get("followup_attempts") or 0
    order = [c for c in [proposed, lead.get("preferred_channel"), *CHANNEL_ORDER] if c]
    order = list(dict.fromkeys(order))
    allowed = [c for c in order if leads.channel_allowed(lead, c)[0]]
    if not allowed:
        return None
    if attempts >= 2 and len(allowed) > 1:
        # rotate channel after two unanswered touches on the first choice
        last = db.query_one("SELECT channel FROM followups WHERE lead_id=? AND status='sent' ORDER BY id DESC LIMIT 1",
                            [lead["id"]])
        if last and last["channel"] == allowed[0]:
            return allowed[1]
    return allowed[0]


def should_stop(lead: dict) -> tuple[bool, str]:
    if lead.get("opted_out"):
        return True, "opted out"
    if lead["status"] in ("lost", "disqualified", "do_not_contact"):
        return True, f"lead {lead['status']}"
    if lead.get("human_handling"):
        return True, "a human advisor owns this lead"
    if (lead.get("followup_attempts") or 0) >= settings.max_followup_attempts:
        return True, f"{settings.max_followup_attempts} unanswered attempts"
    return False, ""


def schedule(lead_id: str, kind: str, hours: float, reason: str, decided_by: str, channel: str | None = None,
             context: str = "") -> dict:
    lead = db.get_lead(lead_id)
    ch = channel if channel == "call" and lead.get("consent_call") else choose_channel(lead, channel)
    if not ch:
        db.log_event(lead_id, "followup_not_scheduled", {"reason": "no consented channel", "kind": kind})
        return {"scheduled": False, "reason": "no consented channel"}
    due, note = respect_quiet_hours(clock.now() + timedelta(hours=hours), lead.get("best_time_to_contact"))
    if kind in FOLLOWUP_KINDS:
        db.execute("UPDATE followups SET status='cancelled', skip_reason='replaced by newer plan' "
                   "WHERE lead_id=? AND status='scheduled' AND kind=?", [lead_id, kind])
    fid = db.insert("followups", {"lead_id": lead_id, "kind": kind, "due_at": due.isoformat(timespec="seconds"), "channel": ch,
                                  "reason": reason, "context": context, "status": "scheduled",
                                  "decided_by": decided_by, "created_at": clock.now_iso()})
    db.log_event(lead_id, "followup_scheduled", {"id": fid, "kind": kind, "due": due.isoformat(timespec="seconds"), "channel": ch,
                                                 "reason": reason, "decided_by": decided_by, "note": note})
    return {"scheduled": True, "id": fid, "due_at": due.isoformat(timespec="seconds"), "channel": ch, "note": note}


def _escalate_once(lead: dict, category: str, reason: str, priority: str = "normal", pause_ai: bool = False) -> None:
    if db.query_one("SELECT 1 FROM escalations WHERE lead_id=? AND category=? AND status='open'", [lead["id"], category]):
        return
    db.insert("escalations", {"lead_id": lead["id"], "category": category, "reason": reason, "priority": priority,
                              "status": "open", "summary": lead.get("summary") or "", "created_at": clock.now_iso()})
    if pause_ai:
        db.update_lead(lead["id"], {"human_handling": 1})
    db.log_event(lead["id"], "escalated", {"category": category, "reason": reason})


def plan(lead_id: str, rec: dict | None = None) -> dict:
    """Decide the next proactive touch for one lead. Returns the decision (also logged as an event)."""
    lead = db.get_lead(lead_id)
    stop, why = should_stop(lead)
    pending = db.query("SELECT * FROM followups WHERE lead_id=? AND status='scheduled'", [lead_id])
    decision: dict[str, Any] = {"lead_id": lead_id}
    if stop:
        if (lead.get("followup_attempts") or 0) >= settings.max_followup_attempts and lead["status"] not in (
                "nurture", "lost", "do_not_contact", "converted"):
            leads.advance_stage(lead_id, "nurture", why)
            if leads.channel_allowed(lead, "email")[0]:
                schedule(lead_id, "nurture", 30 * 24, "30-day nurture check-in (no reply to 5 touches)", "policy",
                         channel="email")
        db.execute("UPDATE followups SET status='cancelled', skip_reason=? WHERE lead_id=? AND status='scheduled' "
                   "AND kind='followup'", [why, lead_id])
        decision.update(action="stop", reason=why)
        db.log_event(lead_id, "followup_decision", decision)
        return decision

    # Human-intervention triggers
    if rec and rec.get("needs_human"):
        _escalate_once(lead, "followup_review", f"Analysis suggests human attention: {rec.get('angle', '')}")
    if lead.get("score_band") == "hot" and (lead.get("followup_attempts") or 0) >= 3:
        _escalate_once(lead, "hot_lead_stalled", "Hot lead has not replied to 3 follow-ups - call personally",
                       priority="high")
    if lead.get("sentiment") == "negative" and lead["status"] not in ("converted",):
        _escalate_once(lead, "negative_sentiment", "Negative sentiment detected in the last conversation")

    # Conversion-stage automations
    if lead["status"] in ("survey_booked", "converted"):
        unpaid = db.query_one("SELECT p.*, b.slot_start FROM payments p JOIN bookings b ON b.id=p.booking_id "
                              "WHERE p.lead_id=? AND p.status='created' ORDER BY p.id DESC LIMIT 1", [lead_id])
        if unpaid and not any(p["kind"] == "payment_reminder" for p in pending):
            schedule(lead_id, "payment_reminder", 4, "Booking token unpaid", "policy")
        booking = db.query_one("SELECT * FROM bookings WHERE lead_id=? AND status='booked' ORDER BY id DESC LIMIT 1",
                               [lead_id])
        if booking and lead["status"] == "converted" and not any(p["kind"] == "survey_reminder" for p in pending):
            slot = clock.parse(booking["slot_start"])
            remind_at = clock.to_local(slot - timedelta(days=1)).replace(hour=18, minute=0)
            hours = (remind_at - clock.local_now()).total_seconds() / 3600
            if hours > 0:
                schedule(lead_id, "survey_reminder", hours, f"Survey on {clock.to_local(slot):%a %d %b %H:%M}", "policy")
        db.execute("UPDATE followups SET status='cancelled', skip_reason='lead in booking stage' WHERE lead_id=? AND "
                   "status='scheduled' AND kind='followup'", [lead_id])
        decision.update(action="booking_stage_automation")
        db.log_event(lead_id, "followup_decision", decision)
        return decision

    if any(p["kind"] == "callback" for p in pending):
        decision.update(action="wait_for_callback", reason="customer-requested callback already scheduled")
        db.log_event(lead_id, "followup_decision", decision)
        return decision

    disposition = lead.get("disposition") or ("new_lead" if lead["status"] == "new" else "in_conversation")
    if lead["status"] == "new":
        disposition = "new_lead"
    attempts = lead.get("followup_attempts") or 0
    hours = BACKOFF_HOURS[min(attempts - 1, len(BACKOFF_HOURS) - 1)] if attempts else DEFAULT_HOURS.get(disposition, 24)
    decided_by, channel, angle = "policy", None, ""
    if rec and disposition != "new_lead":
        if not rec.get("needed") and (rec.get("stop_reason") or disposition in ("not_interested", "not_eligible")):
            decision.update(action="stop", reason=f"analysis: {rec.get('stop_reason') or disposition}")
            db.execute("UPDATE followups SET status='cancelled', skip_reason=? WHERE lead_id=? AND "
                       "status='scheduled' AND kind='followup'", [decision["reason"], lead_id])
            db.log_event(lead_id, "followup_decision", decision)
            return decision
        if rec.get("needed") and rec.get("in_hours"):
            # clamp the model's proposal into [4h, 3x policy default]
            hours = max(4.0, min(float(rec["in_hours"]), 3 * max(hours, 24)))
            decided_by = "llm+policy"
        channel, angle = rec.get("channel"), rec.get("angle") or ""
    if disposition in ("not_interested", "not_eligible"):
        decision.update(action="stop", reason=disposition)
        db.log_event(lead_id, "followup_decision", decision)
        return decision
    reason = {"new_lead": "New lead - first touch (speed to lead)"}.get(disposition, f"{disposition.replace('_', ' ')}")
    res = schedule(lead_id, "followup", hours, reason, decided_by, channel=channel, context=angle)
    decision.update(action="schedule", hours=hours, **res, angle=angle, decided_by=decided_by)
    db.update_lead(lead_id, {"next_best_action": f"{res.get('channel')} follow-up at "
                                                 f"{clock.to_local(res['due_at']):%a %d %b %H:%M}: {angle or reason}"
                             if res.get("scheduled") else "No consented channel"})
    db.log_event(lead_id, "followup_decision", decision)
    return decision


# ---------------- execution ----------------

def _template(lead: dict, f: dict) -> str:
    first = (lead.get("name") or "there").split(" ")[0]
    q = db.query_one("SELECT * FROM quotes WHERE lead_id=? ORDER BY id DESC LIMIT 1", [lead["id"]])
    stop_note = " (Reply STOP to opt out.)" if f["channel"] in ("whatsapp", "sms") else ""
    if f["kind"] == "payment_reminder":
        pay = db.query_one("SELECT token, amount FROM payments WHERE lead_id=? AND status='created' ORDER BY id DESC",
                           [lead["id"]])
        return (f"Hi {first}, your site-survey slot is held for you - it's confirmed once the Rs {int(pay['amount'])} "
                f"refundable booking token is paid: /pay/{pay['token']}. Any questions, just reply here.")
    if f["kind"] == "survey_reminder":
        return (f"Hi {first}, reminder: our surveyor visits you tomorrow ({f['reason'].replace('Survey on ', '')}). "
                "Please keep your latest electricity bill handy and make sure the roof is accessible. Reply here to "
                "reschedule.")
    if f["kind"] == "callback":
        return (f"Hi {first}, as promised, following up: {f['reason']}. {f.get('context') or ''} "
                f"Is now a good time to continue?{stop_note}").replace("  ", " ")
    if lead["status"] == "new":
        src = {"meta_ads": " via our Facebook ad", "google_ads": " via Google", "website": " on our website",
               "referral": " through a referral"}.get(lead.get("source") or "", "")
        return (f"Hi {first}, this is Aria from Arka Solar Homes. Thanks for your interest in rooftop solar{src}! "
                "To estimate your savings and subsidy, could you tell me roughly how much your monthly electricity "
                f"bill is?{stop_note}")
    qpart = (f" - the {q['kw']:g} kW {q['sku'].replace('ARKA-', '').title()} option we discussed comes to "
             f"Rs {q['net_price']:,.0f} after subsidy") if q else ""
    return (f"Hi {first}, following up on our chat about solar for your home{qpart}. Happy to answer any questions, "
            f"or book a site survey (Rs 999 refundable token) whenever you're ready.{stop_note}")


def compose(lead: dict, f: dict) -> tuple[str, str]:
    """Return (message, source). LLM personalisation for general follow-ups; templates for transactional ones."""
    base = _template(lead, f)
    if f["kind"] in ("payment_reminder", "survey_reminder") or not settings.llm_enabled:
        return base, "template"
    q = db.query_one("SELECT sku, kw, net_price, quote_json FROM quotes WHERE lead_id=? ORDER BY id DESC LIMIT 1",
                     [lead["id"]])
    recent = db.query("SELECT role, content FROM messages WHERE lead_id=? ORDER BY id DESC LIMIT 6", [lead["id"]])[::-1]
    ctx = {"customer_first_name": (lead.get("name") or "").split(" ")[0], "channel": f["channel"],
           "followup_kind": f["kind"], "reason": f["reason"], "angle": f.get("context"),
           "summary": lead.get("summary"), "open_objections": [o for o in (lead.get("objections") or [])
                                                              if not o.get("resolved")],
           "latest_quote": {"sku": q["sku"], "kw": q["kw"], "net_price_after_subsidy": q["net_price"]} if q else None,
           "recent_messages": recent, "attempt_number": (lead.get("followup_attempts") or 0) + 1,
           "is_first_contact": lead["status"] == "new", "fallback_template": base}
    try:
        res = llm.call(purpose="followup_compose", models=[settings.fast_model, settings.agent_fallback_model],
                       system=prompts.FOLLOWUP_SYSTEM, max_tokens=4000, lead_id=lead["id"],
                       messages=[{"role": "user", "content": json.dumps(ctx, default=str)}])
        text = res.text.strip()
        grounded = guardrails.extract_numbers(json.dumps(ctx, default=str))
        if not text or guardrails.check_reply(text, grounded):
            return base, "template(guardrail)"
        return text, "llm"
    except llm.LLMUnavailable:
        return base, "template(llm_down)"


def execute(f: dict) -> dict:
    lead = db.get_lead(f["lead_id"])
    now = clock.now()

    def skip(why: str, cancel: bool = True) -> dict:
        if cancel:
            db.update("followups", "id", f["id"], {"status": "skipped", "skip_reason": why})
        db.log_event(lead["id"], "followup_skipped", {"id": f["id"], "reason": why})
        return {"id": f["id"], "result": "skipped", "reason": why}

    if lead.get("opted_out"):
        return skip("opted out")
    if lead.get("human_handling") and f["kind"] != "callback":
        return skip("human owns lead")
    local = clock.to_local(now)
    if not (settings.quiet_hours_end <= local.hour < settings.quiet_hours_start):
        due, _ = respect_quiet_hours(now)
        db.update("followups", "id", f["id"], {"due_at": due.isoformat(timespec="seconds")})
        return {"id": f["id"], "result": "deferred", "reason": "quiet hours", "new_due": due.isoformat(timespec="seconds")}
    if f["kind"] == "followup" and lead.get("last_inbound_at") and lead["last_inbound_at"] > f["created_at"]:
        return skip("customer replied after this was planned")
    if f["kind"] == "payment_reminder" and not db.query_one(
            "SELECT 1 FROM payments WHERE lead_id=? AND status='created'", [lead["id"]]):
        return skip("payment already completed")
    if f["channel"] == "call":
        _escalate_once(lead, "callback_call", f"Customer asked for a call: {f['reason']} {f.get('context') or ''}",
                       priority="high")
        db.update("followups", "id", f["id"], {"status": "sent", "sent_at": clock.now_iso(),
                                               "message": "[Phone call task created for human advisor]"})
        return {"id": f["id"], "result": "human_call_task"}
    ok, why = leads.channel_allowed(lead, f["channel"])
    if not ok:
        alt = choose_channel(lead)
        if not alt:
            return skip(f"no consented channel ({why})")
        f = {**f, "channel": alt}
    text, source = compose(lead, f)
    sent = channels.send_to_lead(lead["id"], f["channel"], text, kind=f["kind"], meta={"followup_id": f["id"],
                                                                                     "composed_by": source})
    if not sent["sent"]:
        return skip(sent["reason"])
    db.update("followups", "id", f["id"], {"status": "sent", "sent_at": clock.now_iso(), "message": text,
                                           "channel": f["channel"]})
    if f["kind"] in ("followup", "payment_reminder", "nurture"):
        db.update_lead(lead["id"], {"followup_attempts": (lead.get("followup_attempts") or 0) + 1})
    db.log_event(lead["id"], "followup_sent", {"id": f["id"], "kind": f["kind"], "channel": f["channel"],
                                               "composed_by": source})
    if f["kind"] == "followup":
        lead = db.get_lead(lead["id"])
        if lead.get("disposition") not in ("not_interested",):
            db.update_lead(lead["id"], {"disposition": "no_response"} if (lead.get("followup_attempts") or 0) >= 2 else {})
        plan(lead["id"])
    return {"id": f["id"], "result": "sent", "channel": f["channel"], "composed_by": source}


def run_due(limit: int = 50) -> list[dict]:
    """Called by the scheduler: execute every follow-up whose time has come; plan first touch for new leads."""
    out = []
    for lead in db.query("SELECT id FROM leads WHERE status='new' AND opted_out=0 AND id NOT IN "
                         "(SELECT lead_id FROM followups) LIMIT 50"):
        out.append({"planned_first_touch": plan(lead["id"])})
    due = db.query("SELECT * FROM followups WHERE status='scheduled' AND due_at <= ? ORDER BY due_at LIMIT ?",
                   [clock.now_iso(), limit])
    for f in due:
        try:
            out.append(execute(f))
        except Exception as e:
            db.log_event(f["lead_id"], "followup_error", {"id": f["id"], "error": f"{type(e).__name__}: {e}"})
            out.append({"id": f["id"], "result": "error", "error": str(e)})
    return out
