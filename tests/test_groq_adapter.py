"""Groq provider path (LLM_PROVIDER=groq) against a fake Groq HTTP server - no network, no API key needed.

Verifies the request/response translation, a full agent turn with tool use, fallback to the second model on a
rate limit, waiting out free-tier per-minute limits, retrying a malformed tool call, JSON-mode structured output,
and degraded mode on an invalid key.
"""
import json
from types import SimpleNamespace as NS

import httpx
import pytest

from app import agent, clock, db, groq_adapter, leads, llm, prompts
from app.config import settings

ANALYSIS = {"intent": "evaluating", "sentiment": "positive", "disposition": "interested_undecided",
            "summary": "Owner in Pune, bill Rs 4,500; considering Arka Pro.",
            "objections": [], "competitors_mentioned": [], "interested_products": ["ARKA-PRO"], "lost_reason": "",
            "next_best_action": "Offer a survey slot", "ai_quality_issues": [],
            "followup": {"needed": True, "in_hours": 30, "channel": "whatsapp", "angle": "survey",
                         "stop_reason": "", "needs_human": False}}


def chat_response(model, content=None, tool_calls=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                              "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(tool_calls)]
        finish = "tool_calls"
    return {"model": model, "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 150}}


class FakeGroq:
    """Scripted agent replies; JSON-mode requests (analysis, follow-up copy) get the analysis JSON."""

    def __init__(self, script):
        self.script, self.requests = list(script), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if "response_format" in body:
            return httpx.Response(200, json=chat_response(body["model"], json.dumps(ANALYSIS)))
        item = self.script.pop(0)
        if isinstance(item, httpx.Response):
            return item
        return httpx.Response(200, json=item(body) if callable(item) else item)

    def agent_requests(self):
        return [r for r in self.requests if "response_format" not in r]


@pytest.fixture()
def groq(monkeypatch):
    db.reset_all()
    clock.reset()
    for k, v in {"llm_provider": "groq", "groq_api_key": "gsk-test", "agent_model": "openai/gpt-oss-120b",
                 "agent_fallback_model": "qwen/qwen3.8-27b", "fast_model": "openai/gpt-oss-20b"}.items():
        monkeypatch.setattr(settings, k, v)

    def install(script):
        fake = FakeGroq(script)
        monkeypatch.setattr(groq_adapter, "_http", httpx.Client(transport=httpx.MockTransport(fake),
                                                                  base_url=settings.groq_base_url))
        return fake
    lead = leads.create_lead("Groq Customer", "+919000000002", "g@x.com", "Pune")
    return lead["id"], install


def test_translation_round_trip():
    system = [{"type": "text", "text": "STATIC", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "MEMORY"}]
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "system", "content": "operator hint"},
        {"role": "assistant", "content": [NS(type="thinking", thinking=""), NS(type="text", text="Let me check."),
                                          NS(type="tool_use", id="call_0", name="get_quote", input={"kw": 3})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_0", "content": "{\"net\": 1}",
                                      "is_error": False}]},
    ]
    out = groq_adapter.to_openai_messages(system, messages)
    assert out[0] == {"role": "system", "content": "STATIC\n\nMEMORY"}
    assert out[2] == {"role": "system", "content": "operator hint"}
    assert out[3]["tool_calls"][0]["function"] == {"name": "get_quote", "arguments": "{\"kw\": 3}"}
    assert out[3]["content"] == "Let me check."
    assert out[4] == {"role": "tool", "tool_call_id": "call_0", "content": "{\"net\": 1}"}
    resp = groq_adapter.to_anthropic_shape(
        chat_response("qwen/qwen3.8-27b", "<think>hidden</think>Hello!"), "qwen/qwen3.8-27b")
    assert [b.type for b in resp.content] == ["text"] and resp.content[0].text == "Hello!"
    assert resp.stop_reason == "end_turn" and resp.usage.input_tokens == 1200
    # qwen's chain-of-thought is kept out of customer-facing text
    assert groq_adapter.build_body("qwen/qwen3.8-27b", "s", [], None, 100, "low", None)["reasoning_format"] == "hidden"


def test_agent_turn_with_tools_on_groq(groq):
    lead_id, install = groq
    fake = install([
        chat_response("openai/gpt-oss-120b", tool_calls=[("update_lead_profile", {"fields": {
            "city": "Pune", "monthly_bill_inr": 4500, "ownership": "owner", "property_type": "independent_house"}})]),
        chat_response("openai/gpt-oss-120b", "Thanks! An independent house in Pune suits rooftop solar well. "
                                             "Shall I suggest a system size next?"),
    ])
    r = agent.handle_message(lead_id, "Bill is 4500, own house in Pune.", "whatsapp", sync_analysis=True)
    t = r["trace"]
    assert t["mode"] == "llm" and t["model"] == "openai/gpt-oss-120b"
    assert [x["name"] for x in t["tools"]] == ["update_lead_profile"] * 2     # safety net, then the model's call
    assert t["tools"][0]["source"] == "safety_net"
    first, second = fake.agent_requests()
    assert first["tool_choice"] == "auto" and first["reasoning_effort"] == settings.agent_effort
    assert any(tl["function"]["name"] == "get_quote" for tl in first["tools"])
    assert first["messages"][0]["role"] == "system" and "CRM memory" in first["messages"][0]["content"]
    assert prompts.OPEN_MODEL_REMINDERS in first["messages"][0]["content"]
    # the tool call and its result were sent back in OpenAI format
    assert second["messages"][-2]["tool_calls"][0]["function"]["name"] == "update_lead_profile"
    assert second["messages"][-1]["role"] == "tool" and second["messages"][-1]["tool_call_id"] == "call_0"
    lead = db.get_lead(lead_id)
    assert lead["profile"]["monthly_bill_inr"] == 4500
    assert lead["disposition"] == "interested_undecided"          # analysis ran through JSON mode on Groq
    analysis_req = [x for x in fake.requests if "response_format" in x][0]
    assert analysis_req["model"] == "openai/gpt-oss-20b" and "JSON schema" in analysis_req["messages"][0]["content"]
    assert db.scalar("SELECT SUM(cost_usd) FROM llm_calls") == 0     # free tier is logged at $0
    assert db.scalar("SELECT COUNT(*) FROM llm_calls WHERE success=1") >= 3


def test_rate_limit_falls_back_to_second_model(groq):
    lead_id, install = groq
    fake = install([httpx.Response(429, json={"error": {"code": "rate_limit_exceeded", "message": "slow down"}}),
                    chat_response("openai/gpt-oss-20b", "Arka Pro panels carry a 30-year performance warranty.")])
    r = agent.handle_message(lead_id, "Warranty on Pro?", "whatsapp", sync_analysis=True)
    assert r["trace"]["fell_back"] is True and r["trace"]["model"] == "openai/gpt-oss-20b"
    assert fake.agent_requests()[1]["model"] == "openai/gpt-oss-20b"
    assert db.query_one("SELECT 1 FROM llm_calls WHERE success=0 AND error LIKE '%rate_limit_exceeded%'")


def test_invalid_key_goes_degraded(groq):
    lead_id, install = groq
    install([httpx.Response(401, json={"error": {"message": "Invalid API Key"}})] * 4)
    r = agent.handle_message(lead_id, "What subsidy for 3 kW?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "degraded" and "78,000" in r["reply"]
    assert "GROQ_API_KEY" in r["trace"]["degraded_reason"]


def test_replies_are_made_chat_ready():
    raw = "## Your system\nA **3 kW** system costs ₹1,46,000 after subsidy."
    assert agent.chat_text(raw) == "Your system\nA *3 kW* system costs Rs 1,46,000 after subsidy."


def test_groq_agent_chain_has_three_models(groq):
    # gpt-oss-20b goes second: the free tier rejects qwen requests over 7,000 tokens
    assert settings.agent_models == ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]


def rate_limited(retry_after):
    return httpx.Response(429, headers={"retry-after": str(retry_after)},
                          json={"error": {"code": "rate_limit_exceeded", "message": "tokens per minute"}})


def test_all_models_rate_limited_waits_once_and_retries(groq, monkeypatch):
    lead_id, install = groq
    slept = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    fake = install([rate_limited(19), rate_limited(12), rate_limited(30),
                    chat_response("openai/gpt-oss-20b", "The Pro panels carry a 30-year performance warranty.")])
    r = agent.handle_message(lead_id, "Warranty on Pro?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "llm" and r["trace"]["model"] == "openai/gpt-oss-20b"
    assert slept == [12.5]                                # waited for the model that frees up first, once
    assert fake.agent_requests()[-1]["model"] == "openai/gpt-oss-20b"


def test_long_rate_limit_goes_degraded_without_escalation(groq, monkeypatch):
    lead_id, install = groq
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    install([rate_limited(50)] * 3)
    r = agent.handle_message(lead_id, "What subsidy for 3 kW?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "degraded" and "78,000" in r["reply"]
    # a per-minute burst is not an outage: no high-priority "AI unable" escalation for the sales team
    assert not db.query_one("SELECT 1 FROM escalations WHERE category='ai_unable'")


def test_malformed_tool_call_is_resampled(groq):
    lead_id, install = groq
    bad = httpx.Response(400, json={"error": {"code": "tool_use_failed",
                                              "message": "attempted to call tool 'search_k' which was not in request.tools"}})
    fake = install([bad, chat_response("openai/gpt-oss-120b", "Net metering lets you export surplus units.")])
    r = agent.handle_message(lead_id, "What is net metering?", "whatsapp", sync_analysis=True)
    assert r["trace"]["mode"] == "llm" and r["trace"]["fell_back"] is False
    assert [x["model"] for x in fake.agent_requests()] == ["openai/gpt-oss-120b"] * 2


def test_markdown_tables_are_flattened():
    raw = "Quote:\n\n| Item | Amount |\n|------|-------:|\n| Gross price | Rs 1,68,000 |\n| Net price | Rs 90,000 |"
    assert agent.chat_text(raw) == "Quote:\n\n- Gross price: Rs 1,68,000\n- Net price: Rs 90,000"


def test_contradiction_is_caught_even_if_the_model_skips_the_tool(groq):
    lead_id, install = groq
    # the model never calls update_lead_profile - the deterministic safety net still saves and compares the facts
    install([chat_response("openai/gpt-oss-120b", "Thanks! How big is your roof?"),
             chat_response("openai/gpt-oss-120b", "Just to be sure - do you own the house, or is it rented?")])
    agent.handle_message(lead_id, "We own an independent house in Pune, the bill is around Rs 4,000.", "whatsapp")
    assert db.get_lead(lead_id)["profile"]["ownership"] == "owner"
    r = agent.handle_message(lead_id, "Actually it's rented and the bill is more like Rs 900.", "whatsapp")
    profile = db.get_lead(lead_id)["profile"]
    assert profile["ownership"] == "owner" and profile["monthly_bill_inr"] == 4000     # not silently overwritten
    assert profile["_unconfirmed"] == {"ownership": "tenant", "monthly_bill_inr": 900}
    # and the model was told to ask which is right
    hint = [m for m in r["trace"].get("tools", [])][0]
    assert hint["source"] == "safety_net" and '"conflicts": [{' in hint["output_preview"]


def test_typographic_punctuation_is_made_sms_safe():
    assert agent.chat_text("A 5\u2011year warranty \u2014 it\u2019s \u201cfull\u201d cover\u2026") == \
        "A 5-year warranty - it's \"full\" cover..."
