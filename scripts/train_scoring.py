"""Train the lead-scoring logistic regression and write data/scoring_model.json.

Training data: until real CRM outcomes exist, we simulate 4,000 historical leads from a documented
generative process (persona mix, feature noise, and a hidden ground-truth conversion function that
includes an interaction effect and label noise the linear model cannot fully capture). This lets
us verify the pipeline end to end (features -> fit -> holdout AUC / calibration) honestly. With real
data, replace `simulate()` with a query over closed leads (converted vs lost/nurture after 30 days).

Usage: python -m scripts.train_scoring
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import settings  # noqa: E402
from app.scoring import FEATURES, auc, fit_logistic  # noqa: E402


def simulate(n: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    bill = rng.lognormal(np.log(3500), 0.55, n)
    bill_known = rng.random(n) < 0.85
    X = np.zeros((n, len(FEATURES)))
    X[:, 0] = np.where(bill_known, np.minimum(np.log1p(bill) / np.log(20000), 1.2), 0)
    X[:, 1] = bill_known
    X[:, 2] = rng.random(n) < 0.8                                   # owner
    X[:, 3] = rng.choice([1.0, 0.85, 0.6, 0.35, 0.1, 0.05, 0.3], n, p=[.08, .17, .3, .15, .08, .07, .15])
    X[:, 4] = np.clip(rng.gamma(2, 0.18, n), 0, 1)                   # engagement
    X[:, 5] = rng.choice([1.0, 0.5, 0.4, 0.0], n, p=[.35, .45, .1, .1])
    X[:, 6] = rng.poisson(0.7, n)                                    # unresolved objections
    X[:, 7] = rng.random(n) < (0.3 + 0.5 * X[:, 4])                  # has quote, correlated with engagement
    X[:, 8] = rng.random(n) < 0.2                                    # power cuts
    X[:, 9] = rng.choice([1.0, 0.7, 0.6, 0.6, 0.8, 0.4], n, p=[.12, .2, .22, .07, .05, .34])
    X[:, 10] = rng.random(n) < 0.15                                  # competitor mentioned
    X[:, 11] = rng.random(n) < (0.2 + 0.4 * X[:, 4])                 # replied to follow-up
    # hidden ground truth: not exactly the model family (interaction + threshold + noise)
    z = (-8.6 + 2.2 * X[:, 0] + 1.5 * X[:, 2] + 2.3 * X[:, 3] + 1.8 * X[:, 4] + 0.8 * X[:, 5] - 0.6 * X[:, 6]
         + 1.0 * X[:, 7] + 0.6 * X[:, 8] + 0.9 * X[:, 9] - 0.3 * X[:, 10] + 0.6 * X[:, 11]
         + 0.8 * X[:, 3] * X[:, 7]                                   # urgency x has quote interaction
         - 1.2 * (bill < 1000) + rng.normal(0, 0.6, n))
    y = (rng.random(n) < 1 / (1 + np.exp(-z))).astype(float)
    return X, y


def main() -> None:
    rng = np.random.default_rng(42)
    X, y = simulate(4000, rng)
    idx = rng.permutation(len(y))
    tr, te = idx[:3000], idx[3000:]
    w, b = fit_logistic(X[tr], y[tr])
    p = 1 / (1 + np.exp(-(X[te] @ w + b)))
    bins = np.clip((p * 5).astype(int), 0, 4)
    calib = [{"bin": f"{i/5:.1f}-{(i+1)/5:.1f}", "n": int((bins == i).sum()),
              "predicted": round(float(p[bins == i].mean()), 3) if (bins == i).any() else None,
              "actual": round(float(y[te][bins == i].mean()), 3) if (bins == i).any() else None} for i in range(5)]
    top_decile = np.argsort(-p)[: len(p) // 10]
    metrics = {"train_n": len(tr), "test_n": len(te), "base_rate": round(float(y.mean()), 3),
               "holdout_auc": round(auc(y[te], p), 3), "holdout_brier": round(float(((p - y[te]) ** 2).mean()), 4),
               "top_decile_conversion": round(float(y[te][top_decile].mean()), 3),
               "lift_top_decile": round(float(y[te][top_decile].mean() / y[te].mean()), 2), "calibration": calib,
               "data": "simulated historical leads (see scripts/train_scoring.py docstring)"}
    model = {"features": FEATURES, "weights": [round(float(v), 4) for v in w], "bias": round(float(b), 4),
             "metrics": metrics}
    settings.scoring_model_path.write_text(json.dumps(model, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    print("weights:", dict(zip(FEATURES, model["weights"])), "bias", model["bias"])


if __name__ == "__main__":
    main()
