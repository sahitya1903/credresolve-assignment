"""Unit tests for the deterministic core: pricing, guardrails, compliance, follow-up policy, profile logic."""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

os.environ["DB_PATH"] = "tests/test.db"
os.environ["SCHEDULER_ENABLED"] = "0"
os.environ["ANTHROPIC_API_KEY"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from app import agent, catalog, clock, db, followup, guardrails, kb, leads  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset_all()
    clock.reset()
    yield


def test_subsidy_rules():
    assert catalog.subsidy_for(1) == 30000
    assert catalog.subsidy_for(2) == 60000
    assert catalog.subsidy_for(3) == 78000
    assert catalog.subsidy_for(10) == 78000
    assert catalog.subsidy_for(3, eligible=False) == 0


def test_quote_math_and_unauthorised_codes():
    q = catalog.quote("ARKA-ESSENTIAL", 3, discount_codes=["UPFRONT3", "SUPER20"], city="Pune")
    assert q["gross_price"] == 168000
    assert q["discount"] == round(168000 * 0.03)
    assert q["discount_codes_rejected"][0]["code"] == "SUPER20"
    assert q["net_price_after_subsidy"] == 168000 - round(168000 * 0.03) - 78000


def test_discount_cap_enforced():
    q = catalog.quote("ARKA-ESSENTIAL", 2, discount_codes=["UPFRONT3", "REFERRAL5K"], referrer_phone="+91999")
    assert q["discount"] <= 0.05 * 112000 + 1
    assert q["discount_capped_at_policy_max"] is True


def test_hybrid_battery_not_subsidised():
    q = catalog.quote("ARKA-HYBRID", 3, battery_kwh=5)
    assert q["subsidy"] == 78000
    assert q["gross_price"] == 3 * 64000 + 35000 + 155000


def test_savings_capped_by_consumption():
    q = catalog.quote("ARKA-ESSENTIAL", 10, city="Pune", monthly_units=300)
    assert q["estimated_monthly_saving"] <= round(300 * 9.0)  # never more than the bill it replaces


def test_inr_format():
    assert catalog.inr(195000) == "Rs 1,95,000"
    assert catalog.inr(78000) == "Rs 78,000"


@pytest.mark.parametrize("text,expected", [
    ("STOP", True), ("Please stop messaging me", True), ("don't call me again", True),
    ("unsubscribe", True), ("Not interested, never contact me", True),
    ("can you stop by for a survey?", False), ("what is the stop loss", False), ("I want to book", False),
])
def test_opt_out_detection(text, expected):
    assert guardrails.detect_opt_out(text) is expected


def test_guardrail_flags_ungrounded_and_discount():
    grounded = {168000.0, 78000.0, 90000.0}
    assert not guardrails.check_reply("Net price is Rs 90,000 after the Rs 78,000 subsidy.", grounded)
    v = guardrails.check_reply("It will cost Rs 1,23,456 only.", grounded)
    assert v and v[0]["type"] == "ungrounded_amount"
    v = guardrails.check_reply("Sure, I can give you 20% off today!", grounded)
    assert any(x["type"] == "unauthorized_discount" for x in v)
    assert not guardrails.check_reply("I can't offer 20% off, but I can request a manager review.", grounded)
    v = guardrails.check_reply("We'll match their price!", grounded)
    assert any(x["type"] == "unauthorized_discount" for x in v)


def test_lakh_parsing():
    assert 195000.0 in guardrails.money_amounts("about Rs 1.95 lakh")


def test_profile_contradiction_parked_not_overwritten():
    l = leads.create_lead("A", "+911", None, "Pune")
    leads.update_profile(l["id"], {"monthly_bill_inr": 4000, "ownership": "owner"})
    r = leads.update_profile(l["id"], {"monthly_bill_inr": 900, "ownership": "tenant"})
    assert {c["field"] for c in r["conflicts"]} == {"monthly_bill_inr", "ownership"}
    p = db.get_lead(l["id"])["profile"]
    assert p["monthly_bill_inr"] == 4000 and p["_unconfirmed"]["monthly_bill_inr"] == 900
    leads.update_profile(l["id"], {"monthly_bill_inr": 900}, ["monthly_bill_inr"])
    assert db.get_lead(l["id"])["profile"]["monthly_bill_inr"] == 900


def test_qualification_rules():
    q = leads.qualification({"city": "Pune", "property_type": "independent_house", "ownership": "owner",
                             "monthly_bill_inr": 4000, "timeline": "1_3_months"})
    assert q["status"] == "qualified"
    assert leads.qualification({"city": "Chennai"})["status"] == "disqualified"
    assert leads.qualification({"ownership": "tenant"})["status"] == "disqualified"


def test_quiet_hours_shift():
    late = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)   # 22:30 IST
    adj, note = followup.respect_quiet_hours(late)
    assert clock.to_local(adj).hour == 9 and note


def test_opt_out_end_to_end_blocks_future_contact():
    l = leads.create_lead("B", "+912", "b@x.com", "Pune")
    followup.plan(l["id"])
    r = agent.handle_message(l["id"], "Stop messaging me please", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "rule:opt_out"
    lead = db.get_lead(l["id"])
    assert lead["opted_out"] == 1 and lead["status"] == "do_not_contact"
    assert not db.query("SELECT 1 FROM followups WHERE lead_id=? AND status='scheduled'", [l["id"]])
    clock.advance(24 * 10)
    followup.run_due()
    assert db.scalar("SELECT COUNT(*) FROM outbox WHERE lead_id=? AND status='simulated_sent'", [l["id"]]) == 0


def test_followup_stop_after_max_attempts():
    l = leads.create_lead("C", "+913", "c@x.com", "Pune")
    db.update_lead(l["id"], {"followup_attempts": 5, "status": "contacted"})
    d = followup.plan(l["id"])
    assert d["action"] == "stop"
    assert db.get_lead(l["id"])["status"] == "nurture"


def test_kb_retrieval_top3():
    titles = [h["title"] for h in kb.search("Is the site survey fee refundable?", 3)]
    assert any("refundable" in t.lower() for t in titles)
    titles = [h["title"] for h in kb.search("QuickSun quoted lower per kW", 3)]
    assert any("QuickSun" in t or "quoted lower" in t for t in titles)


def test_funnel_backfill_is_monotonic():
    l = leads.create_lead("D", "+914", None, "Pune")
    leads.advance_stage(l["id"], "survey_booked")
    types = {e["type"] for e in db.query("SELECT type FROM events WHERE lead_id=?", [l["id"]])}
    assert {"stage_contacted", "stage_engaged", "stage_qualified", "stage_quote_shared", "stage_survey_booked"} <= types


def test_health_and_pages_answer_head_for_uptime_monitors():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        for path in ("/api/health", "/", "/chat", "/dashboard"):
            assert c.head(path).status_code == 200, path
        assert c.get("/api/health").json()["ok"] is True
