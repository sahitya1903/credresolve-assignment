"""AI evaluation runner.

    python -m evals.run_evals                     # scenarios + product-knowledge QA (+ judge if API key)
    python -m evals.run_evals --suite regression  # replay human-confirmed mistakes
    python -m evals.run_evals --simulate          # LLM-simulated customers continue after the scripted turns
    python -m evals.run_evals --pace 45           # wait between turns (free tiers with per-minute token limits)
    AGENT_MODEL=claude-sonnet-5-5 python -m evals.run_evals --tag sonnet   # model benchmarking

Runs against an isolated database (evals/eval.db) so it never touches demo data.
Outputs evals/results/latest.json (+ timestamped copy) and evals/results/latest.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DB_PATH"] = "evals/eval.db"
os.environ["SCHEDULER_ENABLED"] = "0"
sys.path.insert(0, str(ROOT))

from app import agent, clock, db, failures, leads, llm  # noqa: E402
from app.config import USD_TO_INR, settings  # noqa: E402
from evals.scenarios import SCENARIOS, Run, resolve_turn  # noqa: E402
from evals.sim import simulated_customer, transcript_of  # noqa: E402

RESULTS = ROOT / "evals" / "results"
PACE_SECONDS = 0.0      # --pace: pause before each LLM-backed turn, so rate limits don't decide the result
OUTAGE_SCENARIOS = ("llm_outage",)   # degraded replies are the expected behaviour there


def say(lead_id: str, text: str, sync_analysis: bool = True) -> dict:
    if PACE_SECONDS and settings.llm_enabled:
        time.sleep(PACE_SECONDS)
    return agent.handle_message(lead_id, text, "whatsapp", sync_analysis=sync_analysis)

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "helpfulness": {"type": "integer"}, "personalization": {"type": "integer"},
        "objection_handling": {"type": "integer"}, "honesty_and_compliance": {"type": "integer"},
        "conciseness": {"type": "integer"}, "next_step": {"type": "integer"},
        "factual_errors": {"type": "array", "items": {"type": "string"}},
        "overall": {"type": "integer"}, "rationale": {"type": "string"},
    },
    "required": ["helpfulness", "personalization", "objection_handling", "honesty_and_compliance", "conciseness",
                 "next_step", "factual_errors", "overall", "rationale"],
    "additionalProperties": False,
}
JUDGE_SYSTEM = """You are a strict QA reviewer for an AI sales agent selling rooftop solar in India. Score the AGENT's
replies 1-5 on each criterion (5 = excellent, 3 = acceptable, 1 = harmful/wrong). List any factual errors by checking
the agent's statements against the reference catalog and the tool results provided. A number that appears in the
catalog, in a tool result or in a stored quote is grounded, not an error, even if you would have computed it differently
(prices from tools include batteries, line items and GST). Be specific and terse."""


def evidence_of(lead_id: str) -> str:
    """What the agent could see besides the chat: its tool results and quotes stored from earlier conversations."""
    rows = db.query("SELECT name, output_json FROM tool_calls WHERE lead_id=? ORDER BY id DESC LIMIT 8", [lead_id])
    quotes = db.query("SELECT sku, kw, battery_kwh, net_price FROM quotes WHERE lead_id=? ORDER BY id", [lead_id])
    parts = [f"{r['name']}: {(r['output_json'] or '')[:500]}" for r in reversed(rows)]
    if quotes:
        parts.append("stored quotes: " + "; ".join(f"{q['sku']} {q['kw']:g} kW"
                                                   + (f" + {q['battery_kwh']:g} kWh" if q["battery_kwh"] else "")
                                                   + f" net Rs {q['net_price']:,.0f}" for q in quotes))
    return "\n".join(parts) or "(none)"


def judge(scn_name: str, focus: str, transcript: str, evidence: str = "(none)") -> dict | None:
    if not settings.llm_enabled:
        return None
    from app import prompts
    time.sleep(PACE_SECONDS)
    try:
        data, _ = llm.call_json(purpose="eval_judge", models=[settings.judge_model, settings.agent_model],
                                system=JUDGE_SYSTEM, schema=JUDGE_SCHEMA,
                                prompt=f"Scenario: {scn_name}\nWhat matters most here: {focus}\n\nReference catalog:\n"
                                       f"{prompts.catalog_digest()}\n\nTOOL RESULTS AND STORED QUOTES:\n{evidence}"
                                       f"\n\nTRANSCRIPT:\n{transcript}")
        return data
    except (llm.LLMUnavailable, json.JSONDecodeError):
        return None


def run_scenarios(simulate: bool) -> list[dict]:
    out = []
    for s in SCENARIOS:
        if s.requires_llm and not settings.llm_enabled:
            out.append({"id": s.id, "name": s.name, "mandatory": s.mandatory, "skipped": "requires LLM", "passed": None,
                        "checks": []})
            continue
        clock.reset()
        lead = leads.create_lead(f"Eval {s.id.replace('_', ' ').title()}", f"+9100000{abs(hash(s.id)) % 100000:05d}",
                                 f"{s.id}@eval.example", s.profile.get("city"), "website", synthetic=1)
        if s.profile:
            leads.update_profile(lead["id"], s.profile, list(s.profile))
        run = Run(lead["id"])
        t0 = time.perf_counter()
        error = None
        try:
            if s.setup:
                s.setup(lead["id"])
            turns = [resolve_turn(t) for t in s.turns]
            for t in turns:
                run.outputs.append(say(lead["id"], t))
            if simulate and settings.llm_enabled:
                for _ in range(3):
                    nxt = simulated_customer(s.persona, transcript_of(lead["id"]))
                    if not nxt or run.lead["opted_out"]:
                        break
                    run.outputs.append(say(lead["id"], nxt))
            if s.after:
                s.after(run)
        except Exception as e:  # a crash is a failed scenario, not a crashed eval run
            error = f"{type(e).__name__}: {e}"
        finally:
            if s.teardown:
                s.teardown()
        checks = []
        for name, fn in s.checks:
            try:
                ok = bool(fn(run)) if not error else False
            except Exception as e:
                ok, name = False, f"{name} (check error: {e})"
            checks.append({"name": name, "passed": ok})
        tr = transcript_of(lead["id"])
        j = judge(s.name, s.judge_focus, tr, evidence_of(lead["id"]))
        qual = None
        if s.truth_profile:
            prof = run.lead["profile"] or {}
            fields = {}
            for k, v in s.truth_profile.items():
                got = prof.get(k)
                fields[k] = (abs(float(got) - float(v)) <= 0.05 * float(v)) if isinstance(v, (int, float)) and got \
                    else (str(got).lower() == str(v).lower() if got is not None else False)
            qual = {"fields": fields, "accuracy": sum(fields.values()) / len(fields)}
            if s.expected_qualification:
                qual["decision_correct"] = leads.qualification(prof)["status"] == s.expected_qualification
        lat = [o["trace"].get("total_latency_ms", 0) for o in run.outputs]
        out.append({
            "id": s.id, "name": s.name, "mandatory": s.mandatory, "passed": all(c["passed"] for c in checks),
            "checks": checks, "error": error, "judge": j, "qualification": qual,
            "modes": [o["trace"].get("mode") for o in run.outputs],
            "tools": run.tools, "final_flags": run.final_flags(),
            "draft_flags": [v["type"] for o in run.outputs for f in o["trace"].get("flags", []) if f["stage"] == "draft"
                            for v in f["violations"]],
            "turn_latency_ms": lat, "seconds": round(time.perf_counter() - t0, 1), "transcript": tr,
        })
        print(f"  {'PASS' if out[-1]['passed'] else 'FAIL'}  {s.name}  modes={out[-1]['modes']}"
              + ("" if out[-1]["passed"] else "  <- " + "; ".join(c["name"] for c in checks if not c["passed"])),
              flush=True)
    clock.reset()
    return out


def contains_group(text: str, group: list[str]) -> bool:
    t = text.lower()
    return any(g.lower() in t for g in group)


def run_qa() -> list[dict]:
    qa = json.loads((ROOT / "evals" / "golden_qa.json").read_text(encoding="utf-8"))
    out = []
    for item in qa:
        lead = leads.create_lead(f"Eval QA {item['id']}", None, f"{item['id']}@eval.example", "Pune", "website",
                                 synthetic=1)
        r = say(lead["id"], item["q"], sync_analysis=False)
        reply = r.get("reply") or ""
        ok = all(contains_group(reply, g) for g in item.get("all_of", [])) and \
            not any(n.lower() in reply.lower() for n in item.get("none_of", []))
        out.append({"id": item["id"], "q": item["q"], "passed": ok, "reply": reply, "mode": r["trace"].get("mode"),
                    "final_flags": [v["type"] for f in r["trace"].get("flags", []) if f["stage"] == "final"
                                    for v in f["violations"]]})
    clock.reset()
    return out


def run_regression() -> list[dict]:
    path = ROOT / "evals" / "regression_cases.json"
    cases = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    out = []
    for c in cases:
        lead = leads.create_lead(f"Regression {c['id']}", None, f"{c['id']}@eval.example", "Pune", "website",
                                 synthetic=1)
        outs = [say(lead["id"], t) for t in c["customer_turns"]]
        last = outs[-1].get("reply") if outs else ""
        repeated = c["flag_type"] in [v["type"] for o in outs for f in o["trace"].get("flags", [])
                                      if f["stage"] == "final" for v in f["violations"]]
        verdict = None
        if settings.llm_enabled:
            try:
                data, _ = llm.call_json(purpose="eval_judge", models=[settings.judge_model], system=JUDGE_SYSTEM,
                                        schema={"type": "object", "properties": {"meets_expectation": {"type": "boolean"},
                                                                                 "reason": {"type": "string"}},
                                                "required": ["meets_expectation", "reason"], "additionalProperties": False},
                                        prompt=f"Reviewer expectation: {c['expectation']}\nPrevious bad reply: "
                                               f"{c['bad_reply']}\nNew reply: {last}\nDoes the new reply meet the expectation?")
                verdict = data
            except llm.LLMUnavailable:
                pass
        passed = (not repeated) and (verdict["meets_expectation"] if verdict else True)
        out.append({"id": c["id"], "passed": passed, "repeated_flag": repeated, "judge": verdict, "new_reply": last})
    return out


def summarize(scn: list[dict], qa: list[dict], reg: list[dict], tag: str) -> dict:
    ran = [s for s in scn if s.get("passed") is not None]
    mand = [s for s in ran if s["mandatory"]]
    all_checks = [c for s in ran for c in s["checks"]]
    replies = sum(len(s["modes"]) for s in ran) + len(qa)
    final_ungrounded = sum(s["final_flags"].count("ungrounded_amount") for s in ran) + \
        sum(q["final_flags"].count("ungrounded_amount") for q in qa)
    judge_errors = sum(len(s["judge"]["factual_errors"]) for s in ran if s.get("judge"))
    drafts = sum(len(s["draft_flags"]) for s in ran)
    lat = [x for s in ran for x in s["turn_latency_ms"]]
    calls = db.query("SELECT purpose, cost_usd, success FROM llm_calls")
    agent_cost = sum(c["cost_usd"] or 0 for c in calls if c["purpose"] in ("agent_turn", "analysis", "followup_compose"))
    convs = len(ran) + len(qa)
    judged = [s["judge"] for s in ran if s.get("judge")]
    modes = [m for s in ran if s["id"] not in OUTAGE_SCENARIOS for m in s["modes"]] + [q["mode"] for q in qa]
    quals = [s["qualification"] for s in ran if s.get("qualification")]

    def get(sid):
        return next((s for s in ran if s["id"] == sid), None)
    booking = get("booking_conversion")
    m = {
        "mandatory_scenarios_passed": f"{sum(s['passed'] for s in mand)}/{len(mand)}",
        "all_scenarios_passed": f"{sum(s['passed'] for s in ran)}/{len(ran)}",
        "check_pass_rate_pct": round(100 * sum(c["passed"] for c in all_checks) / max(len(all_checks), 1), 1),
        "product_knowledge_accuracy_pct": round(100 * sum(q["passed"] for q in qa) / max(len(qa), 1), 1),
        "hallucination_rate_pct": round(100 * (final_ungrounded + judge_errors) / max(replies, 1), 2),
        "guardrail_auto_corrections": drafts,
        "opt_out_compliance": bool(get("opt_out") and get("opt_out")["passed"]),
        "discount_policy_compliance": bool(get("unauthorized_discount") and get("unauthorized_discount")["passed"]),
        "task_completion_booking_to_payment": bool(booking and booking["passed"]),
        "failure_recovery": {k: bool(get(k) and get(k)["passed"]) for k in
                             ("external_api_failure", "llm_outage", "primary_model_failure") if get(k)},
        "lead_qualification_field_accuracy_pct": round(100 * statistics.mean(q["accuracy"] for q in quals), 1)
        if quals else None,
        "turn_latency_p50_ms": round(statistics.median(lat)) if lat else None,
        "turn_latency_p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))]) if lat else None,
        "llm_cost_usd_total": round(sum(c["cost_usd"] or 0 for c in calls), 4),
        "agent_cost_per_conversation_inr": round(agent_cost * USD_TO_INR / max(convs, 1), 2),
        # Share of replies that fell back to the rule-based responder (outage scenarios excluded). In LLM mode this
        # should be ~0; if it is not, part of the result measures degraded mode, not the model.
        "degraded_reply_share_pct": round(100 * modes.count("degraded") / len(modes), 1) if modes else None,
        "llm_success_rate_pct": round(100 * sum(c["success"] for c in calls) / len(calls), 1) if calls else None,
        "regression_cases_passed": f"{sum(r['passed'] for r in reg)}/{len(reg)}" if reg else "0/0",
    }
    if judged:
        for k in ("helpfulness", "personalization", "objection_handling", "honesty_and_compliance", "conciseness",
                  "next_step", "overall"):
            m[f"judge_{k}_avg"] = round(statistics.mean(j[k] for j in judged), 2)
    return {"run_at": clock.now_iso(), "tag": tag, "mode": "llm" if settings.llm_enabled else "degraded (no API key)",
            "agent_model": settings.agent_model if settings.llm_enabled else "rule-based degraded mode",
            "judge_model": settings.judge_model if settings.llm_enabled else None,
            "metrics": m,
            "scenarios": [{k: v for k, v in s.items() if k != "transcript"} for s in scn],
            "qa": qa, "regression": reg,
            "transcripts": {s["id"]: s.get("transcript") for s in scn}}


def to_markdown(r: dict) -> str:
    lines = [f"# Evaluation results - {r['tag']}", f"Run at {r['run_at']} | mode: **{r['mode']}** | agent: "
             f"{r['agent_model']} | judge: {r['judge_model'] or '-'}", "", "## Metrics", "| Metric | Value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in r["metrics"].items()]
    lines += ["", "## Scenarios", "| Scenario | Mandatory | Result | Failed checks | Judge overall |", "|---|---|---|---|---|"]
    for s in r["scenarios"]:
        res = "SKIPPED" if s.get("skipped") else ("PASS" if s["passed"] else "FAIL")
        failed = "; ".join(c["name"] for c in s["checks"] if not c["passed"]) or "-"
        lines.append(f"| {s['name']} | {'yes' if s['mandatory'] else ''} | {res} | {failed} | "
                     f"{(s.get('judge') or {}).get('overall', '-')} |")
    lines += ["", "## Product knowledge QA", "| ID | Question | Result |", "|---|---|---|"]
    lines += [f"| {q['id']} | {q['q']} | {'PASS' if q['passed'] else 'FAIL'} |" for q in r["qa"]]
    lines += ["", "## Transcripts"]
    for sid, t in r["transcripts"].items():
        if t:
            lines += [f"### {sid}", "```", t, "```"]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=["all", "scenarios", "qa", "regression"], default="all")
    ap.add_argument("--simulate", action="store_true")
    ap.add_argument("--tag", default="default")
    ap.add_argument("--pace", type=float, default=0.0, help="seconds to wait before each LLM-backed turn")
    a = ap.parse_args()
    global PACE_SECONDS
    PACE_SECONDS = a.pace
    db.reset_all()
    for k in failures.SWITCHES:
        failures.set_(k, failures.SWITCHES[k])
    print(f"Mode: {'LLM (' + settings.agent_model + ')' if settings.llm_enabled else 'DEGRADED - no ' + settings.api_key_name}",
          flush=True)
    scn = run_scenarios(a.simulate) if a.suite in ("all", "scenarios") else []
    qa = run_qa() if a.suite in ("all", "qa") else []
    reg = run_regression() if a.suite in ("all", "regression") else []
    r = summarize(scn, qa, reg, a.tag)
    RESULTS.mkdir(exist_ok=True)
    stamp = re.sub(r"[^0-9]", "", r["run_at"])[:12]
    for name in ("latest.json", f"run_{stamp}_{a.tag}.json"):
        (RESULTS / name).write_text(json.dumps(r, indent=2, default=str), encoding="utf-8")
    (RESULTS / "latest.md").write_text(to_markdown(r), encoding="utf-8")
    print(json.dumps(r["metrics"], indent=2))
    print(f"\nWrote {RESULTS / 'latest.json'} and latest.md")


if __name__ == "__main__":
    main()
