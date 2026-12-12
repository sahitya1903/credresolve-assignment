"""Lead scoring / conversion-probability model.

A logistic regression over interpretable features (bill size, ownership, timeline, engagement,
sentiment, objections, quote shared, power cuts, lead source, ...).

Why logistic regression and not an LLM or gradient boosting?
  * explainable per-feature contributions -> sales managers trust it and we can show "why hot";
  * well-calibrated probabilities (we use them for expected-revenue and follow-up prioritisation);
  * trains in milliseconds on a few thousand rows; zero inference cost or latency.
The LLM's job is to *extract* the features from free-text conversations; the model turns them into
a probability. With real CRM outcomes, retrain weekly (scripts/train_scoring.py) and graduate to
gradient boosting once there are >10k labelled leads.
"""
from __future__ import annotations

import json
import math
from typing import Any

import numpy as np

from . import db
from .config import settings

FEATURES = ["bill_level", "bill_known", "owner", "timeline", "engagement", "sentiment", "unresolved_objections",
            "has_quote", "power_cuts", "source_quality", "competitor_mentioned", "replied_to_followup"]

DEFAULT_MODEL = {
    "features": FEATURES,
    "weights": [1.6, 0.4, 1.3, 2.0, 1.4, 0.9, -0.55, 0.9, 0.5, 0.8, -0.2, 0.7],
    "bias": -4.3,
    "metrics": {"note": "default prior weights - run scripts/train_scoring.py"},
}
TIMELINE = {"immediate": 1.0, "within_1_month": 0.85, "1_3_months": 0.6, "3_6_months": 0.35,
            "6_plus_months": 0.1, "just_exploring": 0.05}
SOURCE = {"referral": 1.0, "website": 0.7, "google_ads": 0.6, "partner": 0.6, "walk_in": 0.8,
          "meta_ads": 0.4, "csv_import": 0.5, "event": 0.5}
SENTIMENT = {"positive": 1.0, "neutral": 0.5, "mixed": 0.4, "negative": 0.0}


def _load() -> dict:
    p = settings.scoring_model_path
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return DEFAULT_MODEL


def features_for(lead: dict) -> dict[str, float]:
    prof = lead.get("profile") or {}
    bill = prof.get("monthly_bill_inr")
    lid = lead["id"]
    cust_msgs = db.scalar("SELECT COUNT(*) FROM messages WHERE lead_id=? AND role='customer'", [lid]) or 0
    has_quote = 1.0 if db.scalar("SELECT COUNT(*) FROM quotes WHERE lead_id=?", [lid]) else 0.0
    replied = db.scalar("SELECT COUNT(*) FROM messages m WHERE m.lead_id=? AND m.role='customer' AND EXISTS "
                        "(SELECT 1 FROM messages o WHERE o.lead_id=m.lead_id AND o.id < m.id AND "
                        "o.meta_json LIKE '%\"outbound\": true%')", [lid]) or 0
    objections = lead.get("objections") or []
    return {
        "bill_level": min(math.log1p(bill) / math.log(20000), 1.2) if bill else 0.0,
        "bill_known": 1.0 if bill else 0.0,
        "owner": 1.0 if prof.get("ownership") in ("owner", "family_owned", "tenant_with_owner_consent") else 0.0,
        "timeline": TIMELINE.get(prof.get("timeline"), 0.3),
        "engagement": min(cust_msgs, 12) / 12,
        "sentiment": SENTIMENT.get(lead.get("sentiment") or "neutral", 0.5),
        "unresolved_objections": float(sum(1 for o in objections if not o.get("resolved"))),
        "has_quote": has_quote,
        "power_cuts": 1.0 if (prof.get("power_cuts_hours_per_day") or 0) >= 2 else 0.0,
        "source_quality": SOURCE.get(lead.get("source") or "", 0.5),
        "competitor_mentioned": 1.0 if lead.get("competitors") else 0.0,
        "replied_to_followup": 1.0 if replied else 0.0,
    }


def predict(feats: dict[str, float], model: dict | None = None) -> tuple[float, list[dict]]:
    m = model or _load()
    contrib = [{"feature": f, "value": round(feats.get(f, 0.0), 3), "contribution": round(w * feats.get(f, 0.0), 3)}
               for f, w in zip(m["features"], m["weights"])]
    z = m["bias"] + sum(c["contribution"] for c in contrib)
    return 1 / (1 + math.exp(-z)), sorted(contrib, key=lambda c: -abs(c["contribution"]))


def band(p: float) -> str:
    return "hot" if p >= 0.6 else "warm" if p >= 0.3 else "cold"


def score_lead(lead_id: str) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    status = lead["status"]
    if status == "converted":
        p, contrib = 1.0, []
    elif status in ("lost", "do_not_contact", "disqualified"):
        p, contrib = 0.0, []
    else:
        p, contrib = predict(features_for(lead))
        if status == "survey_booked":
            p = max(p, 0.85)
    db.update_lead(lead_id, {"score": round(p, 3), "score_band": band(p)})
    return {"probability": round(p, 3), "band": band(p), "top_factors": contrib[:4]}


# ---------- training ----------

def fit_logistic(X: np.ndarray, y: np.ndarray, l2: float = 0.01, lr: float = 0.5, epochs: int = 3000) -> tuple[np.ndarray, float]:
    w = np.zeros(X.shape[1])
    b = 0.0
    for _ in range(epochs):
        p = 1 / (1 + np.exp(-(X @ w + b)))
        g = p - y
        w -= lr * (X.T @ g / len(y) + l2 * w)
        b -= lr * g.mean()
    return w, b


def auc(y: np.ndarray, p: np.ndarray) -> float:
    order = np.argsort(p)
    ranks = np.empty(len(p))
    ranks[order] = np.arange(1, len(p) + 1)
    pos = y == 1
    n_pos, n_neg = pos.sum(), (~pos).sum()
    return float((ranks[pos].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))
