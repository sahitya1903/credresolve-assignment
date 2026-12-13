"""FastAPI application: customer chat API, lead ingestion, dashboard API, human console, admin controls."""
from __future__ import annotations

import csv
import io
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (agent, analysis, catalog, clock, db, failures, feedback, followup, leads, llm, reporting,
               scheduler, scoring)
from .config import settings

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    scheduler.start()
    yield


app = FastAPI(title="Arka Solar Homes - AI Sales Agent", version="1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _admin(token: str | None) -> None:
    if token != settings.admin_token:
        raise HTTPException(401, "Admin token required (header X-Admin-Token).")


# ---------------- pages ----------------

@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def index() -> Any:
    return FileResponse(STATIC / "index.html")


@app.api_route("/chat", methods=["GET", "HEAD"], response_class=HTMLResponse)
def chat_page() -> Any:
    return FileResponse(STATIC / "chat.html")


@app.api_route("/dashboard", methods=["GET", "HEAD"], response_class=HTMLResponse)
def dashboard_page() -> Any:
    return FileResponse(STATIC / "dashboard.html")


@app.get("/pay/{token}", response_class=HTMLResponse)
def pay_page(token: str) -> Any:
    p = db.query_one("SELECT p.*, l.name FROM payments p JOIN leads l ON l.id=p.lead_id WHERE token=?", [token])
    if not p:
        raise HTTPException(404, "Payment link not found")
    page = (STATIC / "pay.html").read_text(encoding="utf-8")
    return page.replace("{{TOKEN}}", token).replace("{{AMOUNT}}", f"{p['amount']:.0f}") \
               .replace("{{NAME}}", p["name"] or "").replace("{{STATUS}}", p["status"])


@app.get("/reports/{name}")
def report_file(name: str) -> Any:
    path = (settings.reports_dir / name).resolve()
    if settings.reports_dir.resolve() not in path.parents or not path.exists():
        raise HTTPException(404)
    return FileResponse(path)


# ---------------- health ----------------

# HEAD too: uptime monitors (used to keep the free Render instance awake) often probe with HEAD
@app.api_route("/api/health", methods=["GET", "HEAD"])
def health() -> dict:
    return {"ok": True, "llm_enabled": settings.llm_enabled,
            "provider": settings.llm_provider,
            "mode": "llm" if settings.llm_enabled else f"degraded (no {settings.api_key_name})",
            "llm_budget": llm.budget_status(),
            "models": {"agent": settings.agent_model, "fallback": settings.agent_fallback_model,
                       "fast": settings.fast_model, "judge": settings.judge_model, "effort": settings.agent_effort},
            "catalog_version": catalog.catalog()["version"], "failures": failures.all_(),
            "clock": {"now_local": f"{clock.local_now():%Y-%m-%d %H:%M}", "offset_hours": clock.offset_hours()},
            "scheduler": scheduler.status()}


# ---------------- leads ----------------

class LeadIn(BaseModel):
    name: str
    phone: str | None = None
    email: str | None = None
    city: str | None = None
    source: str = "website"
    campaign: str | None = None
    preferred_channel: str = "whatsapp"
    consent_whatsapp: bool = True
    consent_sms: bool = True
    consent_email: bool = True
    consent_call: bool = True
    monthly_bill_inr: float | None = None
    message: str | None = Field(None, description="Optional first message from the web form")


@app.post("/api/leads")
def create_lead(body: LeadIn) -> dict:
    """Lead ingestion (website form, ad-platform webhook, partner API)."""
    prof = {"monthly_bill_inr": body.monthly_bill_inr} if body.monthly_bill_inr else {}
    lead = leads.create_lead(body.name, body.phone, body.email, body.city, body.source, body.campaign,
                             body.preferred_channel,
                             {"whatsapp": body.consent_whatsapp, "sms": body.consent_sms, "email": body.consent_email,
                              "call": body.consent_call}, prof)
    out: dict[str, Any] = {"lead": _lead_public(db.get_lead(lead["id"]))}
    if body.message:
        out["reply"] = agent.handle_message(lead["id"], body.message, "web")
    else:
        out["first_touch"] = followup.plan(lead["id"])
    return out


@app.post("/api/leads/import")
async def import_leads(file: UploadFile = File(...)) -> dict:
    text = (await file.read()).decode("utf-8-sig")
    created = []
    for row in csv.DictReader(io.StringIO(text)):
        if not row.get("name"):
            continue
        l = leads.create_lead(row["name"], row.get("phone"), row.get("email"), row.get("city"),
                              row.get("source") or "csv_import", row.get("campaign"),
                              row.get("preferred_channel") or "whatsapp")
        followup.plan(l["id"])
        created.append(l["id"])
    return {"imported": len(created), "lead_ids": created}


def _lead_public(l: dict) -> dict:
    return {k: v for k, v in l.items() if not k.endswith("_json")}


@app.get("/api/leads")
def list_leads(status: str | None = None, q: str | None = None, limit: int = 300) -> list[dict]:
    sql, params = "SELECT id FROM leads WHERE 1=1", []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if q:
        sql += " AND (name LIKE ? OR phone LIKE ? OR id LIKE ?)"
        params += [f"%{q}%"] * 3
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    return [_lead_public(db.get_lead(r["id"])) for r in db.query(sql, params)]


@app.get("/api/leads/{lead_id}")
def lead_detail(lead_id: str) -> dict:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404)
    factors = scoring.predict(scoring.features_for(lead))[1][:5] if lead["status"] not in (
        "converted", "lost", "do_not_contact") else []
    return {
        "lead": _lead_public(lead), "score_factors": factors,
        "qualification": leads.qualification(lead["profile"] or {}),
        "messages": db.query("SELECT * FROM messages WHERE lead_id=? ORDER BY id", [lead_id]),
        "conversations": db.query("SELECT * FROM conversations WHERE lead_id=? ORDER BY id", [lead_id]),
        "followups": db.query("SELECT * FROM followups WHERE lead_id=? ORDER BY id DESC", [lead_id]),
        "events": db.query("SELECT * FROM events WHERE lead_id=? ORDER BY id DESC LIMIT 80", [lead_id]),
        "quotes": db.query("SELECT id, sku, kw, battery_kwh, net_price, created_at FROM quotes WHERE lead_id=? "
                           "ORDER BY id DESC", [lead_id]),
        "bookings": db.query("SELECT * FROM bookings WHERE lead_id=?", [lead_id]),
        "payments": db.query("SELECT * FROM payments WHERE lead_id=?", [lead_id]),
        "escalations": db.query("SELECT * FROM escalations WHERE lead_id=? ORDER BY id DESC", [lead_id]),
        "tool_calls": db.query("SELECT name, input_json, output_json, success, latency_ms, created_at FROM tool_calls "
                               "WHERE lead_id=? ORDER BY id DESC LIMIT 30", [lead_id]),
    }


@app.get("/api/leads/{lead_id}/messages")
def lead_messages(lead_id: str, after_id: int = 0) -> list[dict]:
    return db.query("SELECT id, role, channel, content, created_at, meta_json FROM messages WHERE lead_id=? AND id>? "
                    "ORDER BY id", [lead_id, after_id])


# ---------------- conversation ----------------

class ChatIn(BaseModel):
    lead_id: str
    message: str
    channel: str = "web"


@app.post("/api/chat")
def chat(body: ChatIn) -> dict:
    if not body.message.strip():
        raise HTTPException(400, "empty message")
    try:
        return agent.handle_message(body.lead_id, body.message.strip(), body.channel)
    except KeyError:
        raise HTTPException(404, "lead not found")


@app.post("/api/payments/{token}/pay")
def pay(token: str) -> dict:
    """Simulated payment-gateway webhook (success)."""
    p = db.query_one("SELECT * FROM payments WHERE token=?", [token])
    if not p:
        raise HTTPException(404)
    if p["status"] == "paid":
        return {"status": "already_paid"}
    if failures.get("payment_api") == "on":
        db.log_event(p["lead_id"], "payment_failed", {"token": token})
        raise HTTPException(502, "Payment gateway unavailable (simulated failure). Please retry.")
    db.update("payments", "id", p["id"], {"status": "paid", "paid_at": clock.now_iso()})
    leads.advance_stage(p["lead_id"], "converted", "booking token paid")
    db.update_lead(p["lead_id"], {"disposition": "converted"})
    db.log_event(p["lead_id"], "payment_received", {"amount": p["amount"]})
    booking = db.query_one("SELECT * FROM bookings WHERE id=?", [p["booking_id"]])
    lead = db.get_lead(p["lead_id"])
    from . import channels
    ch = lead["preferred_channel"] if lead["preferred_channel"] in ("whatsapp", "sms", "email") else "whatsapp"
    channels.send_to_lead(p["lead_id"], ch,
                          f"Payment received - thank you, {(lead['name'] or '').split(' ')[0]}! Your site survey is "
                          f"confirmed for {clock.to_local(booking['slot_start']):%a %d %b, %H:%M}. Our surveyor will "
                          "call 30 minutes before arriving.", kind="confirmation")
    scoring.score_lead(p["lead_id"])
    followup.plan(p["lead_id"])
    return {"status": "paid", "lead_id": p["lead_id"]}


# ---------------- dashboard & BI ----------------

@app.get("/api/dashboard")
def dashboard(window_hours: float | None = None) -> dict:
    m = reporting.compute_metrics(window_hours)
    return {"metrics": m, "insights": reporting.insights(m)}


@app.get("/api/followups")
def followups(status: str = "scheduled", limit: int = 200) -> list[dict]:
    return db.query("SELECT f.*, l.name, l.score_band FROM followups f JOIN leads l ON l.id=f.lead_id "
                    "WHERE f.status=? ORDER BY CASE WHEN f.status='scheduled' THEN f.due_at END ASC, f.id DESC LIMIT ?",
                    [status, limit])


@app.get("/api/outbox")
def outbox(limit: int = 100) -> list[dict]:
    return db.query("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", [limit])


@app.get("/api/events")
def events(limit: int = 100) -> list[dict]:
    return db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", [limit])


# ---------------- human console ----------------

@app.get("/api/escalations")
def escalations(status: str = "open") -> list[dict]:
    return db.query("SELECT e.*, l.name, l.phone, l.score_band, l.status AS lead_status FROM escalations e "
                    "JOIN leads l ON l.id=e.lead_id WHERE e.status=? ORDER BY CASE e.priority WHEN 'urgent' THEN 0 "
                    "WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, e.id", [status])


class HumanReply(BaseModel):
    message: str
    advisor: str = "Rahul (Sales Advisor)"


@app.post("/api/escalations/{eid}/reply")
def human_reply(eid: int, body: HumanReply) -> dict:
    e = db.query_one("SELECT * FROM escalations WHERE id=?", [eid])
    if not e:
        raise HTTPException(404)
    conv_id, _ = agent.get_or_open_conversation(e["lead_id"], "web")
    mid = db.insert("messages", {"conversation_id": conv_id, "lead_id": e["lead_id"], "role": "human_agent",
                                 "channel": "web", "content": body.message, "created_at": clock.now_iso(),
                                 "meta_json": json.dumps({"advisor": body.advisor, "escalation_id": eid})})
    db.log_event(e["lead_id"], "human_reply", {"escalation_id": eid})
    return {"message_id": mid}


class Resolve(BaseModel):
    resolution: str = ""
    hand_back_to_ai: bool = True
    discount_decision: str | None = None   # approved / rejected (for discount escalations)


@app.post("/api/escalations/{eid}/resolve")
def resolve(eid: int, body: Resolve) -> dict:
    e = db.query_one("SELECT * FROM escalations WHERE id=?", [eid])
    if not e:
        raise HTTPException(404)
    db.update("escalations", "id", eid, {"status": "resolved", "resolved_at": clock.now_iso(),
                                         "resolution": (body.discount_decision or "") + " " + body.resolution})
    if body.hand_back_to_ai:
        db.update_lead(e["lead_id"], {"human_handling": 0})
    db.log_event(e["lead_id"], "escalation_resolved", {"id": eid, "hand_back": body.hand_back_to_ai,
                                                       "discount_decision": body.discount_decision})
    followup.plan(e["lead_id"])
    return {"resolved": True}


@app.get("/api/quality_flags")
def quality_flags(status: str = "open") -> list[dict]:
    return db.query("SELECT q.*, m.content AS reply, l.name FROM quality_flags q LEFT JOIN messages m ON "
                    "m.id=q.message_id LEFT JOIN leads l ON l.id=q.lead_id WHERE q.review_status=? ORDER BY q.id DESC "
                    "LIMIT 200", [status])


class Review(BaseModel):
    status: str  # confirmed | false_positive
    note: str = ""


@app.post("/api/quality_flags/{fid}/review")
def review_flag(fid: int, body: Review) -> dict:
    """Human review of a flagged AI reply. Confirmed issues are appended to the regression eval set."""
    flag = db.query_one("SELECT * FROM quality_flags WHERE id=?", [fid])
    if not flag:
        raise HTTPException(404)
    db.update("quality_flags", "id", fid, {"review_status": body.status, "reviewer_note": body.note})
    if body.status == "confirmed" and flag["conversation_id"]:
        feedback.add_regression_case(flag, body.note)
    return {"ok": True}


# ---------------- reports ----------------

@app.get("/api/reports")
def reports() -> list[dict]:
    rows = db.query("SELECT * FROM reports ORDER BY id DESC LIMIT 50")
    for r in rows:
        r["html_url"] = f"/reports/{Path(r['path_html']).name}"
        r["md_url"] = f"/reports/{Path(r['path_md']).name}"
    return rows


@app.post("/api/reports/generate")
def generate_report(window_hours: float = 24) -> dict:
    r = reporting.generate_daily_report(window_hours)
    r["html_url"] = f"/reports/{Path(r['path_html']).name}"
    return r


@app.get("/api/evals")
def evals_latest() -> dict:
    row = db.query_one("SELECT * FROM eval_runs ORDER BY id DESC LIMIT 1")
    if row:
        row["summary"] = json.loads(row["summary_json"])
        return row
    results = settings.data_dir.parent / "evals" / "results"
    # a local run first, then the committed samples: the live agent (Groq) before the rule-based baseline
    for name in ("latest.json", "sample_groq_gpt_oss_120b.json", "sample_degraded_baseline.json"):
        if (results / name).exists():
            return {"summary": json.loads((results / name).read_text(encoding="utf-8")), "file": name}
    return {}


# ---------------- admin / demo controls ----------------

class FailureIn(BaseModel):
    switch: str
    value: str


@app.get("/api/admin/failures")
def get_failures() -> dict:
    return failures.all_()


@app.post("/api/admin/failures")
def set_failure(body: FailureIn, x_admin_token: str | None = Header(None)) -> dict:
    _admin(x_admin_token)
    try:
        failures.set_(body.switch, body.value)
    except KeyError:
        raise HTTPException(400, f"unknown switch; valid: {list(failures.SWITCHES)}")
    return failures.all_()


@app.post("/api/admin/clock/advance")
def advance_clock(hours: float = Query(..., gt=0, le=24 * 30), x_admin_token: str | None = Header(None)) -> dict:
    _admin(x_admin_token)
    clock.advance(hours)
    result = scheduler.tick()
    return {"now_local": f"{clock.local_now():%Y-%m-%d %H:%M}", "offset_hours": clock.offset_hours(),
            "followups_processed": result["followups"], "report": result.get("report")}


@app.post("/api/admin/clock/reset")
def reset_clock(x_admin_token: str | None = Header(None)) -> dict:
    _admin(x_admin_token)
    clock.reset()
    return {"now_local": f"{clock.local_now():%Y-%m-%d %H:%M}"}


@app.post("/api/admin/run_followups")
def run_followups(x_admin_token: str | None = Header(None)) -> dict:
    _admin(x_admin_token)
    return {"processed": followup.run_due()}


@app.get("/api/admin/catalog")
def get_catalog() -> dict:
    return catalog.catalog()


@app.put("/api/admin/catalog")
def put_catalog(body: dict, x_admin_token: str | None = Header(None)) -> dict:
    """Live product/price change - the agent uses the new data on its very next turn (no redeploy)."""
    _admin(x_admin_token)
    if "products" not in body or "discount_policy" not in body:
        raise HTTPException(400, "catalog must contain products and discount_policy")
    settings.catalog_path.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
    db.log_event(None, "catalog_updated", {"version": body.get("version")})
    return {"ok": True, "version": catalog.catalog()["version"]}


@app.post("/api/admin/reanalyze/{lead_id}")
def reanalyze(lead_id: str, x_admin_token: str | None = Header(None)) -> dict:
    _admin(x_admin_token)
    conv = db.query_one("SELECT id FROM conversations WHERE lead_id=? ORDER BY id DESC LIMIT 1", [lead_id])
    if conv:
        analysis.analyze_and_plan(lead_id, conv["id"])
    return lead_detail(lead_id)


@app.get("/favicon.ico")
def favicon() -> Any:
    return RedirectResponse("/static/favicon.svg")
