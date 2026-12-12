"""Model benchmark: run the same eval suite with different agent models / effort levels and compare.

    python -m evals.benchmark_models                      # default grid
    python -m evals.benchmark_models --models claude-opus-5-5 claude-sonnet-5-5 --efforts low medium

Each configuration runs `evals.run_evals` in a subprocess (fresh isolated DB) with AGENT_MODEL / AGENT_EFFORT
set, then the per-run metrics are tabulated into evals/results/benchmark.md and benchmark.json.
Requires ANTHROPIC_API_KEY (it costs real money - roughly USD 1-3 per configuration at current prices).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evals" / "results"
COLUMNS = ["mandatory_scenarios_passed", "all_scenarios_passed", "check_pass_rate_pct",
           "product_knowledge_accuracy_pct", "hallucination_rate_pct", "lead_qualification_field_accuracy_pct",
           "judge_overall_avg", "judge_objection_handling_avg", "turn_latency_p50_ms", "turn_latency_p95_ms",
           "agent_cost_per_conversation_inr", "llm_success_rate_pct"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
    ap.add_argument("--efforts", nargs="+", default=["low"])
    a = ap.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is required for model benchmarking.")
    rows = []
    for model in a.models:
        for effort in a.efforts:
            tag = f"{model}-{effort}"
            print(f"\n=== {tag} ===")
            env = {**os.environ, "AGENT_MODEL": model, "AGENT_EFFORT": effort}
            subprocess.run([sys.executable, "-m", "evals.run_evals", "--tag", tag], cwd=ROOT, env=env, check=False)
            r = json.loads((RESULTS / "latest.json").read_text(encoding="utf-8"))
            rows.append({"model": model, "effort": effort, **{c: r["metrics"].get(c) for c in COLUMNS}})
    (RESULTS / "benchmark.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    md = ["# Model benchmark", "", "| model | effort | " + " | ".join(COLUMNS) + " |",
          "|---|---|" + "---|" * len(COLUMNS)]
    md += [f"| {r['model']} | {r['effort']} | " + " | ".join(str(r[c]) for c in COLUMNS) + " |" for r in rows]
    (RESULTS / "benchmark.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
