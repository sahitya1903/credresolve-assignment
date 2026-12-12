"""Post-turn conversation analysis -> CRM fields, lead score, follow-up plan.

Runs after every agent turn (in a background thread, so the customer never waits for it).
Primary: a cheap/fast model (Haiku 5.5) with a strict JSON schema (structured outputs).
Fallback: keyword heuristics, so dashboards never go blank during an AI outage.
"""
from __future__ import annotations

import json
import re
import threading

from . import clock, db, llm, prompts, scoring
from .config import settings

_locks: dict[str, threading.Lock] = {}
HARD_DISPOSITIONS = {"converted", "survey_booked", "opted_out", "escalated_to_human"}


def _transcript(conv_id: int, limit: int = 40) -> str:
    rows = db.query("SELECT role, content, created_at FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?",
                    [conv_id, limit])[::-1]
    names = {"customer": "CUSTOMER", "agent": "ARIA (AI)", "human_agent": "HUMAN ADVISOR", "system": "SYSTEM"}
    return "\n".join(f"{names.get(r['role'], r['role'])}: {r['content']}" for r in rows)


def heuristic(transcript: str, lead: dict) -> dict:
    cust = "\n".join(l[10:] for l in transcript.splitlines() if l.startswith("CUSTOMER:")).lower()
    objections = []
    rules = [("price", r"expensive|costly|too much|budget|afford|discount|cheaper"),
             ("family_approval", r"wife|husband|spouse|family|parents|discuss"),
             ("subsidy_trust", r"subsidy.*(delay|really|trust|sure)"), ("competitor_cheaper", r"brightvolt|quicksun|other installer|another quote|quoted"),
             ("wait_for_prices", r"wait|prices drop|later"), ("roof_damage", r"leak|damage"),
             ("monsoon", r"monsoon|cloud|rain"), ("trust_scam", r"scam|fraud|trust"),
             ("moving_house", r"moving|shift|relocat")]
    for typ, pat in rules:
        if re.search(pat, cust):
            objections.append({"type": typ, "detail": f"keyword match: {typ}", "resolved": False})
    comps = [c for c in ("BrightVolt", "QuickSun") if c.lower() in cust]
    neg = len(re.findall(r"not interested|no thanks|stop|angry|worst|bad|scam|fraud|expensive", cust))
    pos = len(re.findall(r"great|good|thanks|thank you|interested|yes|sure|book|perfect|ok", cust))
    sentiment = "negative" if neg > pos else "positive" if pos > neg + 1 else "neutral"
    if re.search(r"\b(book|survey|slot|pay)\b", cust):
        intent = "purchase_ready"
    elif comps:
        intent = "comparing_competitors"
    elif re.search(r"price|cost|how much|emi", cust):
        intent = "price_inquiry"
    elif re.search(r"not interested", cust):
        intent = "not_interested"
    else:
        intent = "information_seeking" if "?" in cust else "evaluating"
    disp = {"purchase_ready": "interested_undecided", "comparing_competitors": "comparing_competitors",
            "price_inquiry": "price_objection" if objections else "in_conversation",
            "not_interested": "not_interested"}.get(intent, "in_conversation")
    if any(o["type"] == "family_approval" for o in objections):
        disp = "needs_family_approval"
    prods = [s for s, k in (("ARKA-HYBRID", "hybrid|battery|backup"), ("ARKA-PRO", r"\bpro\b|topcon"),
                            ("ARKA-ESSENTIAL", "essential")) if re.search(k, transcript.lower())]
    last = [l for l in transcript.splitlines() if l.startswith("CUSTOMER:")][-1:] or [""]
    return {
        "intent": intent, "sentiment": sentiment, "disposition": disp,
        "summary": f"(heuristic) {lead.get('name')} - {intent.replace('_', ' ')}, sentiment {sentiment}. "
                   f"Last customer message: {last[0][10:120]}",
        "objections": objections, "competitors_mentioned": comps, "interested_products": prods,
        "lost_reason": "", "next_best_action": "Follow up per policy cadence",
        "followup": {"needed": disp not in ("not_interested",), "in_hours": 48, "channel": lead.get("preferred_channel") or "whatsapp",
                     "angle": "Answer open questions and offer a free refundable site survey", "stop_reason": "",
                     "needs_human": sentiment == "negative"},
        "ai_quality_issues": [], "_source": "heuristic",
    }


def analyze(lead_id: str, conv_id: int) -> dict:
    lead = db.get_lead(lead_id)
    transcript = _transcript(conv_id)
    context = (f"Lead: {lead.get('name')} | source {lead.get('source')} | stage {lead.get('status')} | "
               f"profile {json.dumps({k: v for k, v in (lead.get('profile') or {}).items() if not k.startswith('_')})}\n"
               f"Previous summary: {lead.get('summary') or '-'}\nCurrent local time: {clock.local_now():%a %d %b %H:%M}\n\n"
               f"TRANSCRIPT:\n{transcript}\n\nExtract the CRM fields. For followup.in_hours, propose when the next "
                "proactive touch should happen (0 if none needed).")
    try:
        data, _ = llm.call_json(purpose="analysis", models=[settings.fast_model, settings.agent_fallback_model],
                                system=prompts.ANALYSIS_SYSTEM, prompt=context, schema=prompts.ANALYSIS_SCHEMA,
                                lead_id=lead_id, conversation_id=conv_id)
        data["_source"] = "llm"
    except Exception as e:  # any model/parse failure -> heuristic, so CRM fields never go stale
        data = heuristic(transcript, lead)
        data["_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return data


def apply(lead_id: str, conv_id: int, data: dict) -> None:
    lead = db.get_lead(lead_id)
    disposition = data.get("disposition")
    status = lead["status"]
    if status == "converted":
        disposition = "converted"
    elif status == "survey_booked":
        disposition = "survey_booked"
    elif lead.get("opted_out"):
        disposition = "opted_out"
    elif lead.get("human_handling"):
        disposition = "escalated_to_human"
    elif lead.get("disposition") == "callback_scheduled" and disposition in ("in_conversation", "interested_undecided"):
        disposition = "callback_scheduled"
    objections = {(o["type"], o.get("detail", "")[:60]): o for o in (lead.get("objections") or [])}
    for o in data.get("objections", []):
        objections[(o["type"], o.get("detail", "")[:60])] = {**o, "at": clock.now_iso()}
    obj_list = list(objections.values())[-12:]
    changes = {
        "intent": data.get("intent"), "sentiment": data.get("sentiment"), "disposition": disposition,
        "summary": data.get("summary"), "objections": obj_list,
        "competitors": sorted(set((lead.get("competitors") or []) + data.get("competitors_mentioned", []))),
        "interested_products": sorted(set((lead.get("interested_products") or []) + data.get("interested_products", []))),
        "next_best_action": data.get("next_best_action"),
    }
    if data.get("lost_reason") and not lead.get("lost_reason") and disposition in ("not_interested", "not_eligible"):
        changes["lost_reason"] = data["lost_reason"]
    db.update_lead(lead_id, changes)
    db.update("conversations", "id", conv_id, {"summary": data.get("summary"), "disposition": disposition,
                                               "analyzed": 1})
    for issue in data.get("ai_quality_issues") or []:
        db.insert("quality_flags", {"lead_id": lead_id, "conversation_id": conv_id, "flag_type": "analyst_review",
                                    "severity": "medium", "detail": issue[:400], "created_at": clock.now_iso()})
    db.log_event(lead_id, "analysis", {"intent": data.get("intent"), "sentiment": data.get("sentiment"),
                                       "disposition": disposition, "source": data.get("_source")})


def analyze_and_plan(lead_id: str, conv_id: int) -> None:
    lock = _locks.setdefault(lead_id, threading.Lock())
    with lock:  # serialise per lead so rapid messages do not race
        try:
            data = analyze(lead_id, conv_id)
            apply(lead_id, conv_id, data)
            scoring.score_lead(lead_id)
            from . import followup
            followup.plan(lead_id, data.get("followup"))
        except Exception as e:  # analytics must never break the conversation
            db.log_event(lead_id, "analysis_failed", {"error": f"{type(e).__name__}: {e}"})
