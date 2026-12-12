"""Closing the loop: human-confirmed AI mistakes become regression test cases.

When a reviewer confirms a quality flag in the dashboard, the conversation up to the flagged reply is
saved to evals/regression_cases.json together with the reviewer's note on what should have happened.
`python -m evals.run_evals --suite regression` replays every case against the current prompt/model, and
an LLM judge checks the new reply against the reviewer's expectation - so a fixed mistake stays fixed.
"""
from __future__ import annotations

import json

from . import clock, db
from .config import ROOT

REGRESSION_FILE = ROOT / "evals" / "regression_cases.json"


def add_regression_case(flag: dict, reviewer_note: str) -> dict:
    msgs = db.query("SELECT role, content FROM messages WHERE conversation_id=? AND id < ? AND role IN "
                    "('customer','agent') ORDER BY id", [flag["conversation_id"], flag["message_id"] or 10**12])
    turns = [m["content"] for m in msgs if m["role"] == "customer"]
    bad = db.query_one("SELECT content FROM messages WHERE id=?", [flag["message_id"]]) if flag["message_id"] else None
    case = {"id": f"reg-{flag['id']}", "created_at": clock.now_iso(), "flag_type": flag["flag_type"],
            "customer_turns": turns[-6:], "bad_reply": bad["content"] if bad else None,
            "expectation": reviewer_note or flag["detail"], "source_lead": flag["lead_id"]}
    cases = json.loads(REGRESSION_FILE.read_text(encoding="utf-8")) if REGRESSION_FILE.exists() else []
    cases = [c for c in cases if c["id"] != case["id"]] + [case]
    REGRESSION_FILE.write_text(json.dumps(cases, indent=2, ensure_ascii=False), encoding="utf-8")
    db.log_event(flag["lead_id"], "regression_case_added", {"case": case["id"]})
    return case
