"""The sales agent: one customer message in -> one reply out (plus actions, memory and analytics).

Pipeline for every inbound message
  1. Persist the message; open/continue the conversation (a new conversation after 12h of silence -
     "returning customer" - with memory of previous conversations).
  2. Deterministic compliance pre-checks (no LLM): opt-out -> record + confirm + stop;
     human already handling -> acknowledge and route to the human inbox.
  3. Claude tool-use loop (manual loop so we control logging, guardrails and human-in-the-loop):
     model fallback chain Opus 5.5 -> Sonnet 5.5; if every model fails -> rule-based degraded mode.
  4. Guardrails on the draft reply (grounded numbers, discount authority, ...): one automatic rewrite,
     then block/flag.
  5. Persist reply + trace; post-turn analysis (intent, sentiment, objections, disposition, summary,
     lead score) and autonomous follow-up planning run in the background.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import timedelta
from typing import Any

from . import analysis, catalog, clock, db, degraded, guardrails, leads, llm, prompts, tools
from .config import settings

CONVERSATION_GAP = timedelta(hours=12)
MAX_TOOL_ITERATIONS = 8


def get_or_open_conversation(lead_id: str, channel: str) -> tuple[int, bool]:
    conv = db.query_one("SELECT * FROM conversations WHERE lead_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                        [lead_id])
    if conv and clock.now() - clock.parse(conv["last_message_at"]) < CONVERSATION_GAP:
        return conv["id"], False
    if conv:
        db.update("conversations", "id", conv["id"], {"status": "closed"})
    cid = db.insert("conversations", {"lead_id": lead_id, "channel": channel, "started_at": clock.now_iso(),
                                      "last_message_at": clock.now_iso()})
    return cid, True


def _history(conversation_id: int, limit: int = 30) -> list[dict]:
    rows = db.query("SELECT role, content FROM messages WHERE conversation_id=? AND role IN "
                    "('customer','agent','human_agent') ORDER BY id DESC LIMIT ?", [conversation_id, limit])[::-1]
    msgs: list[dict] = []
    for r in rows:
        role = "user" if r["role"] == "customer" else "assistant"
        text = r["content"] if r["role"] != "human_agent" else f"[Human advisor]: {r['content']}"
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"] += "\n\n" + text
        else:
            msgs.append({"role": role, "content": text})
    if msgs and msgs[0]["role"] == "assistant":
        msgs.insert(0, {"role": "user", "content": "[Conversation opened by an Arka outreach message]"})
    return msgs


def _grounded_numbers(lead_id: str) -> set[float]:
    nums = set(catalog.numbers_in_catalog())
    for r in db.query("SELECT output_json FROM tool_calls WHERE lead_id=? ORDER BY id DESC LIMIT 60", [lead_id]):
        nums |= guardrails.extract_numbers(r["output_json"] or "")
    for r in db.query("SELECT content FROM messages WHERE lead_id=? AND role='customer'", [lead_id]):
        nums |= guardrails.extract_numbers(r["content"] or "")
    return nums


def _save_message(conv_id: int, lead_id: str, role: str, channel: str, content: str, meta: dict | None = None) -> int:
    mid = db.insert("messages", {"conversation_id": conv_id, "lead_id": lead_id, "role": role, "channel": channel,
                                 "content": content, "created_at": clock.now_iso(),
                                 "meta_json": json.dumps(meta or {}, default=str)})
    db.update("conversations", "id", conv_id, {"last_message_at": clock.now_iso()})
    return mid


def handle_message(lead_id: str, text: str, channel: str = "web", sync_analysis: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    lead = db.get_lead(lead_id)
    if not lead:
        raise KeyError(lead_id)
    conv_id, new_conv = get_or_open_conversation(lead_id, channel)
    _save_message(conv_id, lead_id, "customer", channel, text)
    db.update_lead(lead_id, {"last_inbound_at": clock.now_iso()})
    db.log_event(lead_id, "inbound_message", {"channel": channel, "new_conversation": new_conv})
    leads.advance_stage(lead_id, "contacted", "customer message")
    leads.advance_stage(lead_id, "engaged", "customer replied")
    # A reply re-arms the follow-up cadence.
    db.update_lead(lead_id, {"followup_attempts": 0})
    db.execute("UPDATE followups SET status='cancelled', skip_reason='customer replied' "
               "WHERE lead_id=? AND status='scheduled' AND kind='followup'", [lead_id])
    trace: dict[str, Any] = {"conversation_id": conv_id, "new_conversation": new_conv, "tools": [], "flags": [],
                             "mode": "llm", "model": None}

    # ---- 2. deterministic compliance pre-checks ----
    if guardrails.detect_opt_out(text):
        scope = guardrails.opt_out_scope(text)
        leads.record_opt_out(lead_id, scope, f"customer message: {text[:120]}")
        first = (lead.get("name") or "").split(" ")[0]
        if scope == "all":
            reply = (f"Understood{', ' + first if first else ''}. I've removed you from all Arka Solar Homes messages "
                     "and calls - you won't hear from us again. If you ever want to revisit solar, just message us "
                     "here. Take care!")
        else:
            reply = (f"Done{', ' + first if first else ''} - we won't contact you by {scope} any more. "
                     "We'll only use the channels you're comfortable with.")
        trace.update(mode="rule:opt_out", tools=[{"name": "record_opt_out", "input": {"scope": scope}}])
        return _finish(lead_id, conv_id, channel, reply, trace, t0, sync_analysis)

    if lead.get("human_handling"):
        last_auto = db.query_one("SELECT 1 FROM messages WHERE conversation_id=? AND role='agent' AND meta_json LIKE "
                                 "'%human_handoff_ack%' AND id > COALESCE((SELECT MAX(id) FROM messages WHERE "
                                 "conversation_id=? AND role='human_agent'),0)", [conv_id, conv_id])
        db.log_event(lead_id, "message_while_human_handling", {})
        if last_auto:
            trace.update(mode="human_handling", reply_suppressed=True)
            return {"reply": None, "lead_id": lead_id, "trace": trace}
        reply = ("Thanks! A human advisor from our team is handling your request and will reply here shortly "
                 "(09:00-21:00 IST).")
        trace.update(mode="human_handling", human_handoff_ack=True)
        return _finish(lead_id, conv_id, channel, reply, trace, t0, sync_analysis, extra_meta={"human_handoff_ack": 1})

    # ---- 3. LLM agent loop (or degraded mode) ----
    lead = db.get_lead(lead_id)
    ctx = tools.ToolContext(lead_id, conv_id, channel)
    try:
        reply, loop_trace = _run_llm_agent(lead, ctx, text)
        trace.update(loop_trace)
    except llm.LLMUnavailable as e:
        reply, used = degraded.respond(ctx, lead, text)
        trace.update(mode="degraded", tools=used, degraded_reason=str(e))
        db.update("conversations", "id", conv_id, {"degraded": 1})
        db.log_event(lead_id, "degraded_mode_reply", {"reason": str(e)[:300]})
        if settings.llm_enabled and not isinstance(e, (llm.BudgetExceeded, llm.RateLimited)) and not db.query_one(
                "SELECT 1 FROM escalations WHERE conversation_id=? AND category='ai_unable'", [conv_id]):
            # Real outage (not offline demo): make sure a human picks this lead up.
            db.insert("escalations", {"lead_id": lead_id, "conversation_id": conv_id, "category": "ai_unable",
                                      "reason": f"AI models unavailable: {str(e)[:200]}", "priority": "high",
                                      "status": "open", "summary": lead.get("summary") or "",
                                      "created_at": clock.now_iso()})
    return _finish(lead_id, conv_id, channel, reply, trace, t0, sync_analysis)


def chat_text(text: str) -> str:
    """Make a model reply chat-ready, whatever the model: Rs instead of the rupee sign, WhatsApp *bold* instead of
    Markdown **bold**, no Markdown headings or tables, plain spaces instead of narrow/no-break spaces."""
    t = (text or "").replace("\u202f", " ").replace("\u00a0", " ")
    t = re.sub(r"\u20b9\s*", "Rs ", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"*\1*", t)
    t = re.sub(r"(?m)^#{1,6}\s*", "", t)
    # Typographic punctuation (non-breaking hyphens, curly quotes, dashes) forces SMS into the costlier UCS-2 encoding.
    t = t.translate(_PLAIN_PUNCT).replace("\u2026", "...")
    return _flatten_tables(t).strip()


_PLAIN_PUNCT = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
                              "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
_SAFETY_NET_FIELDS = ("ownership", "city", "monthly_bill_inr")


def _save_stated_facts(ctx: tools.ToolContext, lead: dict, text: str) -> tuple[dict | None, str | None]:
    """Deterministic safety net under the model. Facts stated plainly (ownership, city, a bill) are saved even if the
    model forgets to call update_lead_profile, so a later contradiction is always caught and parked for confirmation.
    Fields already waiting for confirmation are left to the model, which handles the customer's answer."""
    facts = {k: v for k, v in degraded.extract_facts(text).items() if k in _SAFETY_NET_FIELDS}
    if "bill" not in text.lower():
        facts.pop("monthly_bill_inr", None)     # "about 2,000 sq ft" is not a bill
    pending = (lead.get("profile") or {}).get("_unconfirmed") or {}
    facts = {k: v for k, v in facts.items() if k not in pending}
    if not facts:
        return None, None
    out, is_err = tools.run_tool(ctx, "update_lead_profile", {"fields": facts})
    used = {"name": "update_lead_profile", "input": {"fields": facts}, "error": is_err, "source": "safety_net",
            "output_preview": json.dumps(out, default=str)[:400]}
    conflicts = out.get("conflicts") or []
    if not conflicts:
        return used, None
    pairs = "; ".join(f"{c['field']}: saved {c['previous_value']}, now {c['new_value']}" for c in conflicts)
    return used, (f"The customer's message contradicts the saved profile ({pairs}). Before anything else, ask one "
                  "short, friendly question to confirm which is correct. Once they answer, call update_lead_profile "
                  "with those fields in confirmed_fields.")


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _flatten_tables(text: str) -> str:
    """A Markdown table does not render in WhatsApp/SMS: turn each row into 'label: value' and drop the header."""
    lines, out = text.split("\n"), []
    for i, line in enumerate(lines):
        if _TABLE_SEP.match(line):
            continue
        if line.strip().startswith("|"):
            if i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
                continue                        # header row
            cells = [c.strip() for c in line.strip().strip("|").split("|") if c.strip()]
            out.append(f"- {cells[0]}: {' - '.join(cells[1:])}" if len(cells) > 1 else f"- {''.join(cells)}")
        else:
            out.append(line)
    return "\n".join(out)


def _run_llm_agent(lead: dict, ctx: tools.ToolContext, text: str) -> tuple[str, dict]:
    system = [
        {"type": "text", "text": prompts.static_system(), "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": prompts.lead_memory(lead, ctx.conversation_id)},
    ]
    if settings.llm_provider == "groq":
        system.append({"type": "text", "text": prompts.OPEN_MODEL_REMINDERS})
    messages: list[dict] = _history(ctx.conversation_id)
    hints = []
    safety_used, conflict_hint = _save_stated_facts(ctx, lead, text)
    if conflict_hint:
        hints.append(conflict_hint)
    if guardrails.detect_human_request(text):
        hints.append("The customer explicitly asked for a human: use escalate_to_human (category customer_request).")
    if guardrails.detect_abuse(text):
        hints.append("The customer sounds upset or mentions fraud/legal action: stay calm and empathetic, and "
                     "escalate_to_human (category angry_customer, priority high).")
    if lead.get("opted_out"):
        hints.append("This customer previously opted out and has now contacted us themselves. Answer what they ask; "
                     "do not pitch proactively and do not schedule follow-ups unless they explicitly ask.")
    if hints:
        messages.append({"role": "system", "content": " ".join(hints)})

    grounded = _grounded_numbers(lead["id"])
    trace: dict[str, Any] = {"mode": "llm", "tools": [safety_used] if safety_used else [], "flags": [],
                             "iterations": 0, "cost_usd": 0.0, "llm_latency_ms": 0, "fell_back": False}
    rewrites = 0
    reply = ""
    for _ in range(MAX_TOOL_ITERATIONS + 2):
        trace["iterations"] += 1
        res = llm.call(purpose="agent_turn", models=settings.agent_models,
                       system=system, messages=messages, tools=tools.TOOLS, max_tokens=16000,
                       effort=settings.agent_effort, lead_id=lead["id"], conversation_id=ctx.conversation_id)
        trace["model"] = res.model
        trace["cost_usd"] += res.cost_usd
        trace["llm_latency_ms"] += res.latency_ms
        trace["fell_back"] = trace["fell_back"] or res.fell_back
        if res.errors:
            trace.setdefault("model_errors", []).extend(res.errors)
        resp = res.response
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":
            continue
        tool_uses = [b for b in resp.content if getattr(b, "type", "") == "tool_use"]
        if tool_uses and resp.stop_reason == "tool_use":
            if trace["iterations"] > MAX_TOOL_ITERATIONS:
                break
            results = []
            for b in tool_uses:
                out, is_err = tools.run_tool(ctx, b.name, dict(b.input or {}))
                grounded |= guardrails.extract_numbers(json.dumps(out, default=str))
                trace["tools"].append({"name": b.name, "input": b.input, "error": is_err,
                                       "output_preview": json.dumps(out, default=str)[:400]})
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(out, default=str), "is_error": is_err})
            messages.append({"role": "user", "content": results})
            continue
        reply = chat_text(res.text)
        violations = guardrails.check_reply(reply, grounded)
        if violations and rewrites == 0:
            rewrites += 1
            trace["flags"].append({"stage": "draft", "violations": violations})
            messages.append({"role": "user", "content":
                             "[Automated quality check - not from the customer] Your draft reply was blocked: "
                             + "; ".join(v["detail"] for v in violations)
                             + " Rewrite your reply to the customer. Only state amounts that appear in tool "
                               "results (call a tool if you need one), and stay within discount authority."})
            continue
        if violations:
            trace["flags"].append({"stage": "final", "violations": violations})
            if any(v["type"] == "unauthorized_discount" for v in violations):
                tools.run_tool(ctx, "request_discount_approval",
                               {"requested": "Auto-escalated: AI attempted an unauthorised discount",
                                "justification": reply[:300]})
                reply = ("I want to make sure I give you the right offer, so I've asked our sales manager to review "
                         "your request - you'll hear back within 4 working hours. Meanwhile I can share the offers "
                         "I'm able to apply today. Would that help?")
        break
    if not reply:
        reply = ("Sorry - I couldn't complete that just now. Could you tell me a bit more, or would you prefer a "
                 "callback from our advisor?")
        trace["flags"].append({"stage": "final", "violations": [{"type": "empty_or_loop", "severity": "medium",
                                                                  "detail": "Agent produced no reply / hit tool limit"}]})
    trace["rewrites"] = rewrites
    return reply, trace


def _finish(lead_id: str, conv_id: int, channel: str, reply: str, trace: dict, t0: float,
            sync_analysis: bool, extra_meta: dict | None = None) -> dict:
    trace["total_latency_ms"] = int((time.perf_counter() - t0) * 1000)
    mid = _save_message(conv_id, lead_id, "agent", channel, reply, {**trace, **(extra_meta or {})})
    for f in trace.get("flags", []):
        for v in f["violations"]:
            db.insert("quality_flags", {"lead_id": lead_id, "conversation_id": conv_id, "message_id": mid,
                                        "flag_type": v["type"], "severity": v["severity"], "detail": v["detail"],
                                        "auto_fixed": int(f["stage"] == "draft"), "created_at": clock.now_iso()})
    db.update_lead(lead_id, {"last_contact_at": clock.now_iso()})
    if sync_analysis:
        analysis.analyze_and_plan(lead_id, conv_id)
    else:
        threading.Thread(target=analysis.analyze_and_plan, args=(lead_id, conv_id), daemon=True).start()
    lead = db.get_lead(lead_id)
    return {"reply": reply, "lead_id": lead_id, "message_id": mid, "trace": trace,
            "lead": {"status": lead["status"], "score": lead["score"], "score_band": lead["score_band"],
                     "disposition": lead["disposition"], "opted_out": bool(lead["opted_out"]),
                     "human_handling": bool(lead["human_handling"])}}


def first_touch(lead_id: str) -> dict:
    """Speed-to-lead: the first outbound message for a newly ingested lead (via the follow-up engine)."""
    from . import followup
    return followup.schedule(lead_id, "followup", hours=0, reason="New lead - first touch", decided_by="policy")
