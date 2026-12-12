"""Generate LIVE (non-seeded) traffic: LLM-simulated customers talk to the real agent end to end.

    python -m scripts.simulate_traffic --n 10

Each simulated customer gets a random persona, is ingested as a lead, and converses with the agent for up to
6 turns; analysis, scoring and follow-up planning run exactly as in production. Requires ANTHROPIC_API_KEY.
Use it to produce measured AI-performance numbers (latency, cost per conversation/conversion) for the dashboard.
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import agent, db, leads  # noqa: E402
from app.config import settings  # noqa: E402
from evals.sim import simulated_customer, transcript_of  # noqa: E402

PERSONAS = [
    "Pune homeowner, Rs 4,800 bill, keen but worried about payback; decides to book if the numbers make sense",
    "Mumbai row-house owner, Rs 7,000 bill, comparing with BrightVolt, wants the best warranty",
    "Bengaluru villa owner with daily 3-hour power cuts, Rs 6,000 bill, wants backup; asks about battery life",
    "Hyderabad homeowner, Rs 2,500 bill, very price sensitive, asks for discounts repeatedly",
    "Thane tenant in a flat, asks if solar is possible; landlord may not agree",
    "Nashik retired teacher, Rs 3,200 bill, needs to consult son before deciding, prefers calls in the evening",
    "Pune IT professional, Rs 9,000 bill, wants everything done this month, ready to pay upfront",
    "Navi Mumbai homeowner who got a QuickSun quote of Rs 46,000/kW and suspects Arka is overpriced",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--turns", type=int, default=6)
    a = ap.parse_args()
    if not settings.llm_enabled:
        sys.exit("ANTHROPIC_API_KEY is required.")
    db.init_db()
    for i in range(a.n):
        persona = random.choice(PERSONAS)
        lead = leads.create_lead(f"Sim Customer {i + 1}", f"+9170000{random.randint(10000, 99999)}", None, None,
                                 random.choice(["website", "meta_ads", "google_ads", "referral"]))
        msg = simulated_customer(persona, "(no messages yet - you are writing first after seeing an ad)")
        for _ in range(a.turns):
            if not msg:
                break
            r = agent.handle_message(lead["id"], msg, "whatsapp", sync_analysis=True)
            if r["lead"]["opted_out"] or r["lead"]["human_handling"]:
                break
            msg = simulated_customer(persona, transcript_of(lead["id"]))
        print(f"{lead['id']}: {db.get_lead(lead['id'])['status']} - {persona[:60]}")


if __name__ == "__main__":
    main()
