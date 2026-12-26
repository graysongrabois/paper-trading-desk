"""Report-only: White's Reality Check on the stored EXPERIMENT_01 trial matrices (retrospective; changes no verdict).

Writes declarations/results/reality_check_exp01.json. Benchmark = cash (0). Sullivan used B=500;
this uses B=2000 and a 10-day mean block (5 and 20 also shown); the block length is this project's inference.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.paths import DECLARATIONS  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats.reality_check import reality_check  # noqa: E402


def main():
    reg = Registry()
    t = reg.trials()
    out = {"kind": "retrospective, report-only; changes no EXPERIMENT_01 verdict",
           "note": "B=2000, mean block 10 trading days (5 and 20 also shown). Sullivan used B=500; the block length for intraday-flat daily returns is an inference of this project.",
           "runs": {}}
    for run_id, g in t.groupby("run_id"):
        if not run_id.startswith("exp01_"):
            continue
        M = reg.returns_matrix(list(g.trial_id)).dropna()
        r = reality_check(M.values, B=2000, mean_block=10, seed=0)
        r["best_rule"] = g.set_index("trial_id").loc[M.columns[r["best_col"]], "rule_id"]
        r["dates"] = [str(M.index.min().date()), str(M.index.max().date())]
        out["runs"][run_id] = r
        print(run_id, f"N={r['N']} T={r['T']} best={r['best_rule']} RC p={r['reality_check_p']:.3f} naive p={r['naive_p_best']:.3f}", flush=True)
    p = DECLARATIONS / "results" / "reality_check_exp01.json"
    p.write_text(json.dumps(out, indent=1, default=str))
    print("wrote", p)


if __name__ == "__main__":
    main()
