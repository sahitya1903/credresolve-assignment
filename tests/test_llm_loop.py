"""Tests the LLM code path with a scripted fake Anthropic client (no network, no API key needed).

Verifies: tool-use loop, tool execution + persistence, guardrail-triggered rewrite, model fallback chain,
structured analysis parsing, cost/latency logging.
"""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

os.environ["DB_PATH"] = "tests/test.db"
os.environ["SCHEDULER_ENABLED"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic  # noqa: E402
import httpx2  # noqa: E402
import pytest  # noqa: E402

from app import agent, clock, db, leads, llm  # noqa: E402
from app.config import settings  # noqa: E402


def usage(i=1000, o=200):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=5000, cache_creation_input_tokens=0)


def text_msg(text, model="claude-opus-5-5"):
    return NS(content=[NS(type="thinking", thinking=""), NS(type="text", text=text)], stop_reason="end_turn",
              usage=usage(), model=model)


def tool_msg(name, inp, model="claude-opus-5-5"):
    return NS(content=[NS(type="tool_use", id=f"toolu_{name}", name=name, input=inp)], stop_reason="tool_use",
              usage=usage(), model=model)


class FakeMessages:
    def __init__(self, script):
        self.script, self.calls = script, []

    def create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})   # snapshot - the agent appends later
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(kw)
        return item


class FakeClient:
    def __init__(self, agent_script, analysis_json):
        self.beta = NS(messages=FakeMessages(agent_script))
        self.messages = FakeMessages([text_msg(json.dumps(analysis_json), "claude-haiku-5-5")] * 10)


ANALYSIS = {"intent": "evaluating", "sentiment": "positive", "disposition": "interested_undecided",
            "summary": "Owner in Pune, bill Rs 4,500; got a 4 kW Pro recommendation; considering.",
            "objections": [{"type": "price", "detail": "wants to think about cost", "resolved": False}],
            "competitors_mentioned": [], "interested_products": ["ARKA-PRO"], "lost_reason": "",
            "next_best_action": "Share EMI comparison", "ai_quality_issues": [],
            "followup": {"needed": True, "in_hours": 30, "channel": "whatsapp", "angle": "EMI vs saving",
                         "stop_reason": "", "needs_human": False}}


@pytest.fixture()
def lead(monkeypatch):
    db.reset_all()
    clock.reset()
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    l = leads.create_lead("Mock Customer", "+919000000001", "m@x.com", "Pune")
    return l["id"]


def test_tool_loop_guardrail_rewrite_and_analysis(lead, monkeypatch):
    def check_request(kw):
        # system prompt is cached + lead memory; tools present; effort set
        assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert "CRM memory" in kw["system"][1]["text"]
        assert any(t["name"] == "get_quote" for t in kw["tools"])
        assert kw["output_config"]["effort"] == settings.agent_effort
        assert kw["fallbacks"] == "default"
        return tool_msg("update_lead_profile", {"fields": {"city": "Pune", "monthly_bill_inr": 4500,
                                                           "ownership": "owner", "property_type": "independent_house"}})
    script = [
        check_request,
        tool_msg("recommend_system", {}),
        text_msg("A 4 kW Pro system costs just Rs 1,11,111 after subsidy!"),          # hallucinated -> blocked
        text_msg("For your Rs 4,500 bill I'd suggest Arka Pro. Shall I book a free, refundable survey?"),
    ]
    fake = FakeClient(script, ANALYSIS)
    monkeypatch.setattr(llm, "_client", fake)
    r = agent.handle_message(lead, "Bill is 4500, own house in Pune. What do I need?", "whatsapp", sync_analysis=True)
    t = r["trace"]
    assert t["mode"] == "llm" and t["rewrites"] == 1
    assert [x["name"] for x in t["tools"]] == ["update_lead_profile", "recommend_system"]
    assert t["flags"][0]["violations"][0]["type"] == "ungrounded_amount"
    assert "Rs 1,11,111" not in r["reply"]
    # the correction was appended as a user turn after the blocked draft (append-only history)
    last_req = fake.beta.messages.calls[-1]["messages"]
    assert last_req[-1]["role"] == "user" and "Automated quality check" in last_req[-1]["content"]
    lead_row = db.get_lead(lead)
    assert lead_row["profile"]["monthly_bill_inr"] == 4500
    assert lead_row["disposition"] == "interested_undecided" and lead_row["summary"].startswith("Owner in Pune")
    assert db.query_one("SELECT 1 FROM followups WHERE lead_id=? AND status='scheduled' AND decided_by='llm+policy'", [lead])
    assert db.scalar("SELECT COUNT(*) FROM llm_calls WHERE purpose='agent_turn' AND success=1") == 4
    assert db.scalar("SELECT SUM(cost_usd) FROM llm_calls") > 0
    assert db.query_one("SELECT 1 FROM quality_flags WHERE flag_type='ungrounded_amount' AND auto_fixed=1")


def test_fallback_model_on_primary_failure(lead, monkeypatch):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.InternalServerError("overloaded", response=httpx2.Response(529, request=req), body=None)
    fake = FakeClient([err, text_msg("Arka Pro panels carry a 30-year performance warranty.", "claude-sonnet-5-5")],
                      ANALYSIS)
    monkeypatch.setattr(llm, "_client", fake)
    r = agent.handle_message(lead, "Warranty on Pro?", "whatsapp", sync_analysis=True)
    assert r["trace"]["fell_back"] is True and r["trace"]["model"] == "claude-sonnet-5-5"
    assert db.scalar("SELECT COUNT(*) FROM llm_calls WHERE success=0") == 1


def test_all_models_down_goes_degraded_and_escalates(lead, monkeypatch):
    fake = FakeClient([anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))] * 6, ANALYSIS)
    fake.messages = FakeMessages([anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))] * 4)
    monkeypatch.setattr(llm, "_client", fake)
    r = agent.handle_message(lead, "What subsidy for 3 kW?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "degraded" and "78,000" in r["reply"]
    assert db.query_one("SELECT 1 FROM escalations WHERE lead_id=? AND category='ai_unable'", [lead])
    # analysis also fell back to heuristics rather than failing
    assert db.get_lead(lead)["summary"].startswith("(heuristic)")


def test_daily_budget_cap_switches_to_degraded_without_paging(lead, monkeypatch):
    monkeypatch.setattr(settings, "daily_llm_budget_usd", 0.50)
    # live spend today already at the cap; seeded sample calls must not count towards it
    db.insert("llm_calls", {"purpose": "agent_turn", "model": "claude-opus-5-5", "cost_usd": 0.50, "success": 1,
                            "prompt_version": settings.prompt_version, "created_at": clock.now_iso()})
    db.insert("llm_calls", {"purpose": "agent_turn", "model": "claude-opus-5-5", "cost_usd": 99.0, "success": 1,
                            "prompt_version": "seed-synthetic", "created_at": clock.now_iso()})
    assert llm.budget_status() == {"daily_cap_usd": 0.5, "spent_today_usd": 0.5, "exhausted": True}
    fake = FakeClient([], ANALYSIS)
    monkeypatch.setattr(llm, "_client", fake)
    r = agent.handle_message(lead, "What subsidy for 3 kW?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "degraded" and "78,000" in r["reply"]
    assert fake.beta.messages.calls == [] and fake.messages.calls == []     # no API call was made
    assert not db.query_one("SELECT 1 FROM escalations WHERE category='ai_unable'")   # a planned limit, not an outage
