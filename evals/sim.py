"""Shared helpers: LLM-simulated customer and transcript rendering (no import side effects)."""
from __future__ import annotations

from app import db, llm
from app.config import settings


def simulated_customer(persona: str, transcript: str) -> str | None:
    try:
        res = llm.call(purpose="eval_customer_sim", models=[settings.fast_model], max_tokens=2000,
                       system="You role-play a prospective customer chatting on WhatsApp with a solar company's AI "
                              "advisor. Stay in persona, write 1-2 short sentences, realistic and sometimes vague. "
                              "Reply with exactly DONE if the conversation has naturally ended.",
                       messages=[{"role": "user", "content": f"Your persona: {persona}\n\nConversation so far:\n"
                                                             f"{transcript}\n\nYour next message:"}])
        t = res.text.strip()
        return None if t.upper().startswith("DONE") else t
    except llm.LLMUnavailable:
        return None


def transcript_of(lead_id: str) -> str:
    rows = db.query("SELECT role, content FROM messages WHERE lead_id=? ORDER BY id", [lead_id])
    return "\n".join(f"{'CUSTOMER' if r['role'] == 'customer' else 'AGENT'}: {r['content']}" for r in rows)
