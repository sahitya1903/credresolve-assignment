"""Live check of the configured AI provider - run this once after adding a key.

    python -m scripts.check_llm

Checks, using a throwaway database (nothing touches the demo data):
  1. the key works and (Groq) the configured model IDs are available to it;
  2. a tool call round trip on the agent model (the model asks for a tool, gets the result, answers);
  3. a structured JSON answer on the fast model (used for analysis and follow-up copy).
Costs a few cents on Anthropic; free on Groq's free tier.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DB_PATH"] = str(ROOT / "scripts" / ".llm_check.db")
os.environ["SCHEDULER_ENABLED"] = "0"
sys.path.insert(0, str(ROOT))

from app import db, groq_adapter, llm  # noqa: E402
from app.config import settings  # noqa: E402

TOOL = {"name": "get_subsidy", "description": "Returns the PM Surya Ghar subsidy in rupees for a system size.",
        "input_schema": {"type": "object", "properties": {"kw": {"type": "number"}}, "required": ["kw"]}}


def main() -> int:
    print(f"Provider: {settings.llm_provider} | agent {settings.agent_model} | fallback "
          f"{settings.agent_fallback_model} | fast {settings.fast_model} | judge {settings.judge_model}")
    if not settings.llm_enabled:
        print(f"FAIL  {settings.api_key_name} is not set (put it in .env or the host's environment).")
        return 1
    db.init_db()
    ok = True
    if settings.llm_provider == "groq":
        try:
            available = set(groq_adapter.list_models())
        except Exception as e:  # noqa: BLE001
            print(f"FAIL  could not list models - is the key valid? {e}")
            return 1
        for m in sorted({settings.agent_model, settings.agent_fallback_model, settings.fast_model, settings.judge_model}):
            found = m in available
            ok &= found
            print(f"{'ok  ' if found else 'FAIL'}  model {m} {'available' if found else 'NOT available to this key'}")
        if not ok:
            print("      Available:", ", ".join(sorted(available)))
            print("      Set GROQ_AGENT_MODEL / GROQ_FALLBACK_MODEL / GROQ_FAST_MODEL / GROQ_JUDGE_MODEL to IDs from that list.")

    try:   # 2. tool round trip
        msgs = [{"role": "user", "content": "How much subsidy for a 3 kW system? Use the tool."}]
        first = llm.call(purpose="check", models=[settings.agent_model], system="You are a helpful assistant.",
                         messages=msgs, tools=[TOOL], max_tokens=2000, effort=settings.agent_effort)
        uses = [b for b in first.response.content if getattr(b, "type", "") == "tool_use"]
        if not uses:
            raise RuntimeError(f"model answered without calling the tool: {first.text[:120]!r}")
        msgs += [{"role": "assistant", "content": first.response.content},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": uses[0].id,
                                               "content": "{\"subsidy_inr\": 78000}"}]}]
        second = llm.call(purpose="check", models=[settings.agent_model], system="You are a helpful assistant.",
                          messages=msgs, tools=[TOOL], max_tokens=2000, effort=settings.agent_effort)
        good = "78" in second.text
        ok &= good
        print(f"{'ok  ' if good else 'FAIL'}  tool round trip on {first.model} ({first.latency_ms + second.latency_ms} ms): "
              f"{second.text.strip()[:100]!r}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"FAIL  tool round trip: {e}")

    try:   # 3. structured JSON
        data, res = llm.call_json(purpose="check", models=[settings.fast_model], system="Classify the message.",
                                  prompt="Customer: 'Too expensive, QuickSun quoted less.'",
                                  schema={"type": "object", "properties": {"intent": {"type": "string"},
                                                                           "objection": {"type": "string"}},
                                          "required": ["intent", "objection"]}, max_tokens=1000)
        good = isinstance(data, dict) and "objection" in data
        ok &= good
        print(f"{'ok  ' if good else 'FAIL'}  JSON output on {res.model} ({res.latency_ms} ms): {data}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"FAIL  JSON output: {e}")

    print("\nAll checks passed - the agent will use this provider." if ok else "\nSome checks failed - see above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
