"""Reporting & business intelligence.

compute_metrics()  -> every number on the dashboard / in the daily report (pure SQL + Python)
insights()         -> deterministic detectors that find patterns/problems and recommend actions
                      (deterministic so they are testable and never hallucinate numbers)
executive_summary()-> LLM narrative over metrics+insights (numbers are passed in; template fallback)
generate_daily_report() -> markdown + HTML on disk, DB row, delivered automatically by the scheduler
"""
from __future__ import annotations

import html as html_lib
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from . import channels, clock, db, leads, llm
from .config import USD_TO_INR, settings

STAGE_LABEL = {"new": "Lead", "contacted": "Contacted", "engaged": "Engaged", "qualified": "Qualified",
               "quote_shared": "Quote shared", "survey_booked": "Survey booked", "converted": "Converted (token paid)"}
SLA_ESCALATION_HOURS = 4
COST_PER_CONVERSION_TARGET_INR = 600
LATENCY_P95_SLO_MS = 12000


def _pct(a: float, b: float) -> float:
    return round(100 * a / b, 1) if b else 0.0


def _percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f))


def compute_metrics(window_hours: float | None = None) -> dict[str, Any]:
    since = (clock.now() - timedelta(hours=window_hours)).isoformat(timespec="seconds") if window_hours else "0000"
    all_leads = [db.get_lead(r["id"]) for r in db.query("SELECT id FROM leads")]
    total = len(all_leads)
    m: dict[str, Any] = {"generated_at": clock.now_iso(), "window_hours": window_hours,
                         "local_time": f"{clock.local_now():%d %b %Y %H:%M} IST",
                         "leads_total": total, "seeded_synthetic_leads": sum(1 for l in all_leads if l["synthetic"]),
                         "new_leads_in_window": sum(1 for l in all_leads if l["created_at"] >= since)}

    # ---- funnel (a lead "reached" a stage if it ever had the stage event or is at/after it now) ----
    reached = defaultdict(set)
    for e in db.query("SELECT lead_id, type FROM events WHERE type LIKE 'stage_%'"):
        reached[e["type"][6:]].add(e["lead_id"])
    for l in all_leads:
        if l["status"] in leads.STAGES:
            for s in leads.STAGES[: leads.STAGES.index(l["status"]) + 1]:
                reached[s].add(l["id"])
        reached["new"].add(l["id"])
    funnel, prev = [], None
    for s in leads.STAGES:
        n = len(reached[s])
        funnel.append({"stage": s, "label": STAGE_LABEL[s], "count": n, "pct_of_leads": _pct(n, total),
                       "conv_from_prev": _pct(n, prev) if prev else 100.0})
        prev = n
    m["funnel"] = funnel
    converted = len(reached["converted"])
    m["converted_total"] = converted
    m["conversion_rate_pct"] = _pct(converted, total)
    m["status_counts"] = dict(Counter(l["status"] for l in all_leads))
    m["conversions_in_window"] = db.scalar("SELECT COUNT(*) FROM events WHERE type='stage_converted' AND created_at>=?",
                                           [since]) or 0
    m["surveys_booked_in_window"] = db.scalar("SELECT COUNT(*) FROM events WHERE type='survey_booked' AND created_at>=?",
                                              [since]) or 0

    # ---- sources ----
    src = defaultdict(lambda: {"leads": 0, "converted": 0, "qualified": 0})
    for l in all_leads:
        s = src[l["source"] or "unknown"]
        s["leads"] += 1
        s["converted"] += l["id"] in reached["converted"]
        s["qualified"] += l["id"] in reached["qualified"]
    m["by_source"] = sorted([{"source": k, **v, "conv_rate_pct": _pct(v["converted"], v["leads"])}
                             for k, v in src.items()], key=lambda x: -x["leads"])

    # ---- conversation intelligence ----
    active = [l for l in all_leads if l["status"] != "new"]
    m["dispositions"] = dict(Counter(l["disposition"] for l in active if l["disposition"]).most_common())
    m["intents"] = dict(Counter(l["intent"] for l in active if l["intent"]).most_common())
    m["sentiments"] = dict(Counter(l["sentiment"] for l in active if l["sentiment"]).most_common())
    obj = defaultdict(lambda: {"leads": 0, "converted": 0, "resolved": 0})
    for l in all_leads:
        seen = set()
        for o in l["objections"] or []:
            if o["type"] in seen:
                continue
            seen.add(o["type"])
            obj[o["type"]]["leads"] += 1
            obj[o["type"]]["converted"] += l["id"] in reached["converted"]
            obj[o["type"]]["resolved"] += bool(o.get("resolved"))
    m["objections"] = sorted([{"type": k, **v, "share_of_engaged_pct": _pct(v["leads"], len(active)),
                               "conv_rate_pct": _pct(v["converted"], v["leads"]),
                               "resolved_pct": _pct(v["resolved"], v["leads"])} for k, v in obj.items()],
                             key=lambda x: -x["leads"])
    comp = Counter(c for l in all_leads for c in (l["competitors"] or []))
    m["competitors"] = [{"name": k, "leads": v, "share_of_engaged_pct": _pct(v, len(active))} for k, v in comp.most_common()]
    lost = Counter((l["lost_reason"] or "unspecified").split(":")[0].strip()
                   for l in all_leads if l["status"] in ("lost", "disqualified", "nurture") or l["disposition"] == "not_interested")
    m["lost_reasons"] = [{"reason": k, "leads": v} for k, v in lost.most_common()]

    # ---- product demand ----
    interest = Counter(p for l in all_leads for p in (l["interested_products"] or []))
    quotes = db.query("SELECT q.lead_id, q.sku, q.kw, q.battery_kwh, q.net_price FROM quotes q JOIN "
                      "(SELECT lead_id, MAX(id) mid FROM quotes GROUP BY lead_id, sku) x ON x.mid = q.id")
    qs = defaultdict(lambda: {"quotes": 0, "kw_sum": 0.0, "net_sum": 0.0})
    for q in quotes:
        qs[q["sku"]]["quotes"] += 1
        qs[q["sku"]]["kw_sum"] += q["kw"] or 0
        qs[q["sku"]]["net_sum"] += q["net_price"] or 0
    bookings = Counter(r["sku"] or "unspecified" for r in db.query("SELECT sku FROM bookings"))
    m["product_demand"] = [{"sku": s, "interested_leads": interest.get(s, 0), "quotes": qs[s]["quotes"],
                            "avg_kw": round(qs[s]["kw_sum"] / qs[s]["quotes"], 1) if qs[s]["quotes"] else 0,
                            "avg_net_price": round(qs[s]["net_sum"] / qs[s]["quotes"]) if qs[s]["quotes"] else 0,
                            "bookings": bookings.get(s, 0)}
                           for s in ("ARKA-ESSENTIAL", "ARKA-PRO", "ARKA-HYBRID")]
    latest_q = {}
    for q in db.query("SELECT lead_id, net_price FROM quotes ORDER BY id"):
        latest_q[q["lead_id"]] = q["net_price"]
    open_stages = ("engaged", "qualified", "quote_shared", "survey_booked", "contacted")
    m["pipeline_value_inr"] = round(sum(latest_q.get(l["id"], 0) for l in all_leads if l["status"] in open_stages))
    m["expected_pipeline_inr"] = round(sum(latest_q.get(l["id"], 0) * (l["score"] or 0)
                                           for l in all_leads if l["status"] in open_stages))
    m["score_bands"] = dict(Counter(l["score_band"] for l in all_leads if l["status"] in open_stages))

    # ---- follow-ups & compliance ----
    fu = db.query("SELECT * FROM followups WHERE created_at >= ? OR sent_at >= ? OR status='scheduled'", [since, since])
    sent = [f for f in fu if f["status"] == "sent" and (f["sent_at"] or "") >= since]
    replied = 0
    for f in sent:
        nxt = db.query_one("SELECT created_at FROM messages WHERE lead_id=? AND role='customer' AND created_at>? "
                           "ORDER BY id LIMIT 1", [f["lead_id"], f["sent_at"]])
        if nxt and clock.parse(nxt["created_at"]) - clock.parse(f["sent_at"]) <= timedelta(hours=48):
            replied += 1
    m["followups"] = {
        "scheduled_pending": sum(1 for f in fu if f["status"] == "scheduled"),
        "due_next_24h": db.scalar("SELECT COUNT(*) FROM followups WHERE status='scheduled' AND due_at <= ?",
                                  [(clock.now() + timedelta(hours=24)).isoformat(timespec="seconds")]) or 0,
        "sent_in_window": len(sent), "reply_rate_48h_pct": _pct(replied, len(sent)),
        "sent_by_channel": dict(Counter(f["channel"] for f in sent)),
        "sent_by_kind": dict(Counter(f["kind"] for f in sent)),
        "skipped_in_window": dict(Counter((f["skip_reason"] or "")[:40] for f in fu if f["status"] == "skipped")),
        "decided_by": dict(Counter(f["decided_by"] for f in fu)),
    }
    opted = sum(1 for l in all_leads if l["opted_out"])
    m["compliance"] = {"opted_out_total": opted, "opt_out_rate_pct": _pct(opted, len(active) or 1),
                       "blocked_sends_in_window": db.scalar("SELECT COUNT(*) FROM outbox WHERE status LIKE 'blocked%' "
                                                            "AND created_at>=?", [since]) or 0,
                       "quiet_hour_violations": 0}
    esc = db.query("SELECT * FROM escalations")
    open_esc = [e for e in esc if e["status"] == "open"]
    m["escalations"] = {
        "open": len(open_esc), "created_in_window": sum(1 for e in esc if e["created_at"] >= since),
        "open_by_category": dict(Counter(e["category"] for e in open_esc)),
        "breaching_sla": sum(1 for e in open_esc
                             if clock.now() - clock.parse(e["created_at"]) > timedelta(hours=SLA_ESCALATION_HOURS)),
    }
    unpaid = db.query("SELECT p.lead_id, p.created_at, l.name FROM payments p JOIN leads l ON l.id=p.lead_id "
                      "WHERE p.status='created'")
    m["unpaid_payment_links_24h"] = [u for u in unpaid if clock.now() - clock.parse(u["created_at"]) > timedelta(hours=24)]

    # ---- AI performance & cost ----
    calls = db.query("SELECT * FROM llm_calls WHERE created_at >= ?", [since])
    ok = [c for c in calls if c["success"]]
    agent_ok = [c["latency_ms"] for c in ok if c["purpose"] == "agent_turn"]
    replies = db.query("SELECT meta_json FROM messages WHERE role='agent' AND created_at>=? "
                       "AND meta_json NOT LIKE '%\"outbound\": true%'", [since])
    metas = [json.loads(r["meta_json"] or "{}") for r in replies]
    turn_lat = [mm["total_latency_ms"] for mm in metas if mm.get("total_latency_ms") and mm.get("mode") == "llm"]
    cost_usd = sum(c["cost_usd"] or 0 for c in calls)
    convs = db.scalar("SELECT COUNT(DISTINCT conversation_id) FROM messages WHERE role='customer' AND created_at>=?",
                      [since]) or 0
    conv_in_window = m["conversions_in_window"] if window_hours else converted
    inp = sum(c["input_tokens"] or 0 for c in calls)
    cr = sum(c["cache_read_tokens"] or 0 for c in calls)
    cw = sum(c["cache_write_tokens"] or 0 for c in calls)
    tool_rows = db.query("SELECT name, success FROM tool_calls WHERE created_at >= ?", [since])
    flags = db.query("SELECT flag_type, severity, review_status, auto_fixed FROM quality_flags WHERE created_at >= ?",
                     [since])
    m["ai"] = {
        "llm_calls": len(calls), "llm_success_rate_pct": _pct(len(ok), len(calls)),
        # calls written by scripts.seed_demo to illustrate the dashboard - not measured traffic
        "seeded_llm_calls": sum(1 for c in calls if c["prompt_version"] == "seed-synthetic"),
        "llm_failed_attempts": len(calls) - len(ok),
        "by_purpose": dict(Counter(c["purpose"] for c in calls)),
        "by_model": dict(Counter(c["model"] for c in ok)),
        "agent_replies": len(metas),
        "degraded_replies": sum(1 for mm in metas if mm.get("mode") == "degraded"),
        "rule_replies": sum(1 for mm in metas if str(mm.get("mode", "")).startswith("rule")),
        "fallback_model_replies": sum(1 for mm in metas if mm.get("fell_back")),
        "llm_call_latency_p50_ms": _percentile(agent_ok, 50), "llm_call_latency_p95_ms": _percentile(agent_ok, 95),
        "turn_latency_p50_ms": _percentile(turn_lat, 50), "turn_latency_p95_ms": _percentile(turn_lat, 95),
        "cost_usd": round(cost_usd, 4), "cost_inr": round(cost_usd * USD_TO_INR, 2),
        "conversations": convs,
        "cost_per_conversation_inr": round(cost_usd * USD_TO_INR / convs, 2) if convs else 0,
        "cost_per_conversion_inr": round(cost_usd * USD_TO_INR / conv_in_window, 2) if conv_in_window else None,
        "input_tokens": inp, "output_tokens": sum(c["output_tokens"] or 0 for c in calls),
        "cache_hit_ratio_pct": _pct(cr, inp + cr + cw),
        "tool_calls": len(tool_rows), "tool_error_rate_pct": _pct(sum(1 for t in tool_rows if not t["success"]),
                                                                  len(tool_rows)),
        "tools_used": dict(Counter(t["name"] for t in tool_rows).most_common(8)),
        "quality_flags": dict(Counter(f["flag_type"] for f in flags)),
        "quality_flags_auto_fixed": sum(1 for f in flags if f["auto_fixed"]),
        "quality_flags_open_high": sum(1 for f in flags if f["severity"] == "high" and f["review_status"] == "open"
                                       and not f["auto_fixed"]),
        "guardrail_block_rate_pct": _pct(sum(1 for mm in metas if mm.get("flags")), len(metas)),
    }

    # ---- lead-level ----
    def lead_row(l: dict) -> dict:
        return {"id": l["id"], "name": l["name"], "source": l["source"], "status": l["status"],
                "disposition": l["disposition"], "score": l["score"], "band": l["score_band"],
                "summary": l["summary"], "next_best_action": l["next_best_action"], "lost_reason": l["lost_reason"],
                "last_contact": l["last_contact_at"]}
    touched = [l for l in all_leads if (l["updated_at"] or "") >= since and l["status"] != "new"]
    m["leads_touched_in_window"] = [lead_row(l) for l in sorted(touched, key=lambda x: -(x["score"] or 0))]
    m["priority_leads"] = [lead_row(l) for l in sorted(
        [l for l in all_leads if l["status"] in open_stages and not l["opted_out"]],
        key=lambda x: -(x["score"] or 0))[:10]]
    return m


# ---------------- insight detectors ----------------

STAGE_ADVICE = {
    "contacted": "Speed-to-lead and first-touch copy: test 2 WhatsApp first-touch variants; first touch within 5 minutes.",
    "engaged": "Leads read but do not reply: shorten the first question, lead with a personalised saving estimate.",
    "qualified": "Discovery is incomplete: the agent is not collecting key facts - review which field is most often "
                 "missing and tune the discovery instructions.",
    "quote_shared": "Qualified leads are not getting numbers: call recommend_system as soon as the bill is known.",
    "survey_booked": "Quotes are not turning into surveys: lead with EMI-vs-saving framing and stress that the "
                     "Rs 999 survey token is fully refundable.",
    "converted": "Bookings are not paid: shorten the payment-reminder cadence (2h) and offer UPI-intent links.",
}
OBJECTION_ADVICE = {
    "price": "Lead with EMI vs monthly saving; show the 25-year saving; mention the 3% upfront offer only when relevant.",
    "family_approval": "Offer evening joint video calls and a shareable one-page proposal for the family.",
    "competitor_cheaper": "Use the DCR/subsidy comparison - after subsidy most 'cheaper' non-DCR quotes are dearer.",
    "subsidy_trust": "Share anonymised subsidy-credit proofs and the portal tracking steps.",
    "wait_for_prices": "Quantify the cost of waiting (monthly saving x months delayed).",
    "trust_scam": "Lead with verifiable proof: national-portal registration, refundable token, Google rating.",
    "payback_doubt": "Show payback with the customer's own bill and the tariff escalation assumption.",
    "monsoon": "Explain annual net-metering banking; share monsoon generation data from nearby installs.",
}


def insights(m: dict) -> list[dict]:
    out: list[dict] = []

    def add(sev: str, title: str, evidence: str, rec: str) -> None:
        out.append({"severity": sev, "title": title, "evidence": evidence, "recommendation": rec})

    f = m["funnel"]
    drops = [(f[i], f[i - 1]) for i in range(1, len(f)) if f[i - 1]["count"] >= 5]
    if drops:
        worst, prev = min(drops, key=lambda x: x[0]["conv_from_prev"])
        add("high" if worst["conv_from_prev"] < 40 else "medium",
            f"Biggest funnel drop-off: {prev['label']} -> {worst['label']}",
            f"Only {worst['conv_from_prev']}% of leads move from {prev['label'].lower()} ({prev['count']}) to "
            f"{worst['label'].lower()} ({worst['count']}).", STAGE_ADVICE.get(worst["stage"], "Investigate this step."))
    base = m["conversion_rate_pct"]
    for o in m["objections"][:3]:
        if o["leads"] >= 3 and o["conv_rate_pct"] < base:
            add("high" if o["share_of_engaged_pct"] >= 20 else "medium",
                f"'{o['type'].replace('_', ' ')}' objection is costing conversions",
                f"Raised by {o['leads']} leads ({o['share_of_engaged_pct']}% of engaged); they convert at "
                f"{o['conv_rate_pct']}% vs {base}% overall; resolved in {o['resolved_pct']}% of cases.",
                OBJECTION_ADVICE.get(o["type"], "Add a better playbook entry for this objection."))
    for c in m["competitors"][:2]:
        if c["share_of_engaged_pct"] >= 8:
            add("medium", f"{c['name']} is showing up in conversations",
                f"Mentioned by {c['leads']} leads ({c['share_of_engaged_pct']}% of engaged).",
                "Refresh the battle card with current competitor pricing; make sure the agent asks whether the "
                "competitor quote uses DCR panels and includes subsidy filing.")
    srcs = [s for s in m["by_source"] if s["leads"] >= 5]
    if len(srcs) >= 2:
        best, worst = max(srcs, key=lambda s: s["conv_rate_pct"]), min(srcs, key=lambda s: s["conv_rate_pct"])
        if best["conv_rate_pct"] - worst["conv_rate_pct"] >= 5:
            add("medium", "Lead-source quality differs sharply",
                f"{best['source']} converts at {best['conv_rate_pct']}% vs {worst['source']} at {worst['conv_rate_pct']}%.",
                f"Shift budget towards {best['source']}; tighten targeting/qualification on {worst['source']}.")
    stale = [l for l in m["priority_leads"] if l["band"] == "hot" and l["last_contact"] and
             clock.now() - clock.parse(l["last_contact"]) > timedelta(hours=48)]
    if stale:
        add("high", f"{len(stale)} hot lead(s) not contacted in 48h",
            ", ".join(f"{l['name']} ({l['id']}, score {l['score']:.2f})" for l in stale[:5]),
            "Assign to a human advisor for a personal call today.")
    if m["escalations"]["breaching_sla"]:
        add("high", f"{m['escalations']['breaching_sla']} escalation(s) breaching the {SLA_ESCALATION_HOURS}h SLA",
            f"Open escalations by category: {m['escalations']['open_by_category']}",
            "Clear the human inbox; consider adding an advisor shift in the evening peak.")
    if m["unpaid_payment_links_24h"]:
        add("medium", f"{len(m['unpaid_payment_links_24h'])} survey booking(s) unpaid for >24h",
            ", ".join(u["name"] for u in m["unpaid_payment_links_24h"][:5]),
            "Human call to help with payment; check payment-gateway success rate.")
    ai = m["ai"]
    if ai["llm_calls"] and ai["llm_success_rate_pct"] < 95:
        add("high", "AI model reliability below 95%",
            f"{ai['llm_failed_attempts']} failed LLM attempts of {ai['llm_calls']}; {ai['degraded_replies']} replies "
            f"served in degraded mode, {ai['fallback_model_replies']} by the fallback model.",
            "Check provider status / rate limits; keep the fallback chain enabled; review degraded-mode conversations.")
    if ai["turn_latency_p95_ms"] > LATENCY_P95_SLO_MS:
        add("medium", "Agent response time above SLO",
            f"p95 turn latency {ai['turn_latency_p95_ms']/1000:.1f}s (SLO {LATENCY_P95_SLO_MS/1000:.0f}s).",
            "Lower agent effort, trim tool rounds, or stream responses.")
    if ai["quality_flags_open_high"]:
        add("high", f"{ai['quality_flags_open_high']} high-severity AI replies need review",
            f"Flags: {ai['quality_flags']}", "Review in the dashboard 'Review queue'; confirmed issues are added to the "
                                             "regression eval set.")
    if ai["cost_per_conversion_inr"] and ai["cost_per_conversion_inr"] > COST_PER_CONVERSION_TARGET_INR:
        add("medium", "AI cost per conversion above target",
            f"Rs {ai['cost_per_conversion_inr']} vs target Rs {COST_PER_CONVERSION_TARGET_INR}.",
            "Use lower effort / cheaper model for early-funnel chats; check prompt-cache hit ratio "
            f"(now {ai['cache_hit_ratio_pct']}%).")
    comp = m["compliance"]
    if comp["opt_out_rate_pct"] > 5:
        add("high", "Opt-out rate is high", f"{comp['opted_out_total']} opt-outs ({comp['opt_out_rate_pct']}% of engaged).",
            "Reduce follow-up frequency for cold leads; review first-touch copy and consent capture at source.")
    pd = {p["sku"]: p for p in m["product_demand"]}
    tot_int = sum(p["interested_leads"] for p in pd.values()) or 1
    if pd["ARKA-HYBRID"]["interested_leads"] / tot_int >= 0.3:
        add("low", "Strong demand for battery backup (Hybrid)",
            f"{pd['ARKA-HYBRID']['interested_leads']} of {tot_int} product interests are Hybrid.",
            "Ensure battery inventory and surveyor training for hybrid designs; consider a battery financing offer.")
    if m["lost_reasons"]:
        top = m["lost_reasons"][0]
        if top["leads"] >= 3:
            add("medium", f"Top reason for lost/stalled leads: {top['reason']}",
                f"{top['leads']} leads. All reasons: " + ", ".join(f"{r['reason']} ({r['leads']})" for r in m["lost_reasons"][:5]),
                OBJECTION_ADVICE.get(top["reason"], "Review these conversations for a common fix."))
    fam = m["dispositions"].get("needs_family_approval", 0)
    if fam >= 3:
        add("low", f"{fam} leads waiting on family approval",
            "Disposition = needs_family_approval.", OBJECTION_ADVICE["family_approval"])
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda x: order[x["severity"]])


def executive_summary(m: dict, ins: list[dict]) -> tuple[str, str]:
    facts = {k: m[k] for k in ("leads_total", "new_leads_in_window", "conversion_rate_pct", "converted_total",
                               "conversions_in_window", "surveys_booked_in_window", "pipeline_value_inr",
                               "expected_pipeline_inr")}
    facts["funnel"] = [(f["label"], f["count"]) for f in m["funnel"]]
    facts["ai"] = {k: m["ai"][k] for k in ("agent_replies", "cost_inr", "cost_per_conversion_inr",
                                           "turn_latency_p95_ms", "degraded_replies")}
    template = (f"Pipeline: {m['leads_total']} leads ({m['new_leads_in_window']} new in this period), "
                f"{m['converted_total']} converted ({m['conversion_rate_pct']}%), "
                f"{m['conversions_in_window']} conversions and {m['surveys_booked_in_window']} survey bookings in this "
                f"period. Open pipeline Rs {m['pipeline_value_inr']:,} (score-weighted Rs {m['expected_pipeline_inr']:,}). "
                + (f"Top issue: {ins[0]['title']} - {ins[0]['recommendation']}" if ins else "No major issues detected."))
    if not settings.llm_enabled:
        return template, "template"
    try:
        res = llm.call(purpose="report_summary", models=[settings.agent_model, settings.agent_fallback_model],
                       system="You are the head of sales operations writing the executive summary of a daily sales "
                              "report for the CEO of a rooftop-solar company. Use only the numbers provided. 120-170 "
                              "words, plain prose, no headings; end with the 2-3 most important actions for tomorrow.",
                       messages=[{"role": "user", "content": json.dumps({"metrics": facts, "insights": ins[:6]},
                                                                        default=str)}],
                       max_tokens=4000, effort="low")
        text = res.text.strip()
        from .guardrails import extract_numbers
        allowed = extract_numbers(json.dumps({"metrics": facts, "insights": ins}, default=str))
        bad = [n for n in extract_numbers(text) if n > 31 and not any(abs(n - a) <= max(1, 0.02 * a) for a in allowed)]
        return (text, "llm") if not bad else (template, "template(guardrail)")
    except llm.LLMUnavailable:
        return template, "template(llm_down)"


# ---------------- report rendering ----------------

def _table(rows: list[dict], cols: list[tuple[str, str]]) -> str:
    if not rows:
        return "_none_\n"
    head = "| " + " | ".join(c[1] for c in cols) + " |\n| " + " | ".join("---" for _ in cols) + " |\n"
    body = "".join("| " + " | ".join(str(r.get(c[0], "") if r.get(c[0]) is not None else "-").replace("|", "/")
                                     .replace("\n", " ")[:160] for c in cols) + " |\n" for r in rows)
    return head + body


def render_markdown(m: dict, ins: list[dict], summary: str, title: str) -> str:
    ai, fu = m["ai"], m["followups"]
    md = [f"# {title}", f"_Generated automatically {m['local_time']} - window: last {m['window_hours'] or 'all'} hours "
                        f"(funnel/pipeline cumulative). Arka Solar Homes is a fictional company; data is synthetic._", ""]
    md += ["## Headline KPIs", _table([{
        "a": m["new_leads_in_window"], "b": m["conversions_in_window"], "c": m["surveys_booked_in_window"],
        "d": f"{m['conversion_rate_pct']}%", "e": f"Rs {m['pipeline_value_inr']:,}", "f": f"Rs {ai['cost_inr']}",
        "g": f"Rs {ai['cost_per_conversion_inr']}" if ai["cost_per_conversion_inr"] else "-"}],
        [("a", "New leads"), ("b", "Conversions"), ("c", "Surveys booked"), ("d", "Cumulative conv. rate"),
         ("e", "Open pipeline"), ("f", "AI cost"), ("g", "AI cost / conversion")]), ""]
    md += ["## Executive summary", summary, ""]
    md += ["## Insights and recommended actions",
           _table(ins, [("severity", "Severity"), ("title", "Finding"), ("evidence", "Evidence"),
                        ("recommendation", "Recommended action")]), ""]
    md += ["## Sales funnel", _table(m["funnel"], [("label", "Stage"), ("count", "Leads"),
                                                   ("pct_of_leads", "% of leads"), ("conv_from_prev", "% from previous")]), ""]
    md += ["## Lead sources", _table(m["by_source"], [("source", "Source"), ("leads", "Leads"),
                                                      ("qualified", "Qualified"), ("converted", "Converted"),
                                                      ("conv_rate_pct", "Conv. %")]), ""]
    md += ["## Product-level demand", _table(m["product_demand"], [
        ("sku", "Product"), ("interested_leads", "Interested leads"), ("quotes", "Quotes"), ("avg_kw", "Avg kW"),
        ("avg_net_price", "Avg net price (Rs)"), ("bookings", "Survey bookings")]), ""]
    md += ["## Customer intent, objections and competitors",
           f"**Intents:** {m['intents']}  ", f"**Sentiment:** {m['sentiments']}  ",
           f"**Dispositions:** {m['dispositions']}", "",
           _table(m["objections"], [("type", "Objection"), ("leads", "Leads"), ("share_of_engaged_pct", "% of engaged"),
                                    ("resolved_pct", "% resolved"), ("conv_rate_pct", "Conv. %")]),
           "", _table(m["competitors"], [("name", "Competitor"), ("leads", "Leads mentioning"),
                                         ("share_of_engaged_pct", "% of engaged")]), ""]
    md += ["## Lost sales and reasons for non-conversion",
           _table(m["lost_reasons"], [("reason", "Reason"), ("leads", "Leads")]), ""]
    md += ["## Follow-ups",
           f"Sent in window: **{fu['sent_in_window']}** (by channel {fu['sent_by_channel']}, by kind "
           f"{fu['sent_by_kind']}); 48h reply rate **{fu['reply_rate_48h_pct']}%**; pending **{fu['scheduled_pending']}** "
           f"({fu['due_next_24h']} due in next 24h). Decisions by: {fu['decided_by']}. Opt-outs total: "
           f"{m['compliance']['opted_out_total']}; sends blocked by consent rules: {m['compliance']['blocked_sends_in_window']}.",
           "", "**Priority leads and recommended next action**", "",
           _table(m["priority_leads"], [("name", "Lead"), ("id", "ID"), ("status", "Stage"), ("band", "Band"),
                                        ("score", "P(convert)"), ("next_best_action", "Next action")]), ""]
    md += ["## Escalations", f"Open: **{m['escalations']['open']}** {m['escalations']['open_by_category']}; "
                             f"created in window: {m['escalations']['created_in_window']}; breaching SLA: "
                             f"{m['escalations']['breaching_sla']}.", ""]
    md += ["## Lead-level summaries and dispositions (leads active in window)",
           _table(m["leads_touched_in_window"][:25], [("name", "Lead"), ("status", "Stage"), ("disposition", "Disposition"),
                                                      ("score", "Score"), ("summary", "Summary")]), ""]
    md += ["## AI performance, latency and cost"]
    if ai["seeded_llm_calls"]:
        md += [f"_{ai['seeded_llm_calls']} of the {ai['llm_calls']} LLM calls below are seeded sample history "
               "(synthetic, for illustration), not measured traffic._", ""]
    md += [_table([
        {"k": "Agent replies (LLM / fallback model / degraded / rule)",
         "v": f"{ai['agent_replies']} ({ai['agent_replies'] - ai['degraded_replies'] - ai['rule_replies']} / "
              f"{ai['fallback_model_replies']} / {ai['degraded_replies']} / {ai['rule_replies']})"},
        {"k": "LLM calls / success rate", "v": f"{ai['llm_calls']} / {ai['llm_success_rate_pct']}%"},
        {"k": "Turn latency p50 / p95", "v": f"{ai['turn_latency_p50_ms']} ms / {ai['turn_latency_p95_ms']} ms"},
        {"k": "Cost (USD / INR)", "v": f"${ai['cost_usd']} / Rs {ai['cost_inr']}"},
        {"k": "Cost per conversation / per conversion", "v": f"Rs {ai['cost_per_conversation_inr']} / "
                                                             f"Rs {ai['cost_per_conversion_inr']}"},
        {"k": "Prompt-cache hit ratio", "v": f"{ai['cache_hit_ratio_pct']}%"},
        {"k": "Tool calls / error rate", "v": f"{ai['tool_calls']} / {ai['tool_error_rate_pct']}%"},
        {"k": "Guardrail flags (auto-fixed)", "v": f"{ai['quality_flags']} ({ai['quality_flags_auto_fixed']})"},
        {"k": "Models used", "v": ai["by_model"]}], [("k", "Metric"), ("v", "Value")]), ""]
    return "\n".join(md)


def md_to_html(md: str, title: str) -> str:
    out, in_table, in_list = [], False, False
    for line in md.splitlines():
        esc = html_lib.escape(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
        esc = re.sub(r"(?<![\w*])_(.+?)_(?![\w*])", r"<i>\1</i>", esc)
        if line.startswith("| ") and "---" in line:
            continue
        if line.startswith("| "):
            cells = [c.strip() for c in esc.strip("| ").split(" | ")]
            if not in_table:
                out.append("<table><tr>" + "".join(f"<th>{c}</th>" for c in cells) + "</tr>")
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            out.append("</table>")
            in_table = False
        if line.startswith("# "):
            out.append(f"<h1>{esc[2:]}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{esc[3:]}</h2>")
        elif line.strip():
            out.append(f"<p>{esc}</p>")
    if in_table:
        out.append("</table>")
    css = ("body{font-family:Segoe UI,Arial,sans-serif;max-width:1100px;margin:24px auto;color:#1f2937;padding:0 16px}"
           "h1{font-size:24px}h2{font-size:18px;margin-top:28px;border-bottom:1px solid #e5e7eb;padding-bottom:4px}"
           "table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}th,td{border:1px solid #e5e7eb;"
           "padding:6px 8px;text-align:left;vertical-align:top}th{background:#f8fafc}p{font-size:14px;line-height:1.5}")
    return f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html_lib.escape(title)}</title><style>{css}</style>" \
           f"</head><body>{''.join(out)}</body></html>"


def generate_daily_report(window_hours: float = 24, deliver: bool = True) -> dict:
    m = compute_metrics(window_hours)
    ins = insights(m)
    summary, summary_source = executive_summary(m, ins)
    day = clock.local_now()
    title = f"Arka Solar Homes - Daily AI Sales Report - {day:%d %b %Y}"
    md = render_markdown(m, ins, summary, title)
    html = md_to_html(md, title)
    settings.reports_dir.mkdir(exist_ok=True)
    stem = f"daily_report_{day:%Y%m%d_%H%M}"
    p_md, p_html = settings.reports_dir / f"{stem}.md", settings.reports_dir / f"{stem}.html"
    p_md.write_text(md, encoding="utf-8")
    p_html.write_text(html, encoding="utf-8")
    delivered = channels.deliver_report(title, md, html) if deliver else []
    rid = db.insert("reports", {"report_date": f"{day:%Y-%m-%d}", "kind": "daily", "path_md": str(p_md),
                                "path_html": str(p_html), "delivered_to": json.dumps(delivered),
                                "metrics_json": json.dumps({"kpis": {k: m[k] for k in (
                                    "leads_total", "converted_total", "conversion_rate_pct", "conversions_in_window")},
                                    "insights": len(ins), "summary_source": summary_source}),
                                "created_at": clock.now_iso()})
    db.log_event(None, "report_generated", {"id": rid, "delivered": delivered})
    return {"id": rid, "title": title, "path_md": str(p_md), "path_html": str(p_html), "delivered_to": delivered,
            "insights": len(ins), "summary_source": summary_source}
