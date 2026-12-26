"""Noise audit of the whole swing pipeline (MASTER_PLAN §4a (c); R4.8 pattern of scripts/null_audit_m4.py).

Usage: .venv/bin/python scripts/null_audit_swing.py [n_worlds=50] [n_symbols=100]

The four declared swing rules -> engine/swing.py -> stats/swing_gate.evaluate (selection of the best, DSR at the swing K, PBO, buy-and-hold,
alpha) on synthetic worlds with no predictability (half random walks, half block-shuffled real returns that keep the real drift). PASS = the
full statistical gate passes in at most 5% of worlds. Writes declarations/M4_NULL_AUDIT_swing.json. An AUDIT run: its trials do not count.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data import bars as B  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.engine.sweep import load_panel  # noqa: E402
from aise.engine.swing_rules import declared_swing_family  # noqa: E402
from aise.paths import DECLARATIONS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats.nullworld import block_permuted_world, random_walk_world  # noqa: E402
from aise.stats.swing_gate import evaluate, world_verdict  # noqa: E402

K_AUDIT = 5      # the swing K the real run will be judged at (1 exploratory timing look + 4 declared trials)


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main(n_worlds: int = 50, n_symbols: int = 100, seed: int = 11):
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols("daily"))
    rng = np.random.default_rng(seed)
    syms = sorted(rng.choice([s for s in union if s in have], size=n_symbols, replace=False))
    start, end = "2016-04-01", B.DISCOVERY_END
    panel, universe = load_panel(ld, "daily", syms, start, end)
    days = cal.trading_days_between(start, end)
    schedule = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
    rules = declared_swing_family()
    n_slots = len(panel)
    reg = Registry()
    run_id = f"null_audit_swing_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    reg.add_run(run_id, mode="sweep", track="swing", tag="AUDIT", code_hash="audit",
                config={"n_worlds": n_worlds, "symbols": syms, "schedule": schedule.name, "rules": [r.rule_id for r in rules], "K": K_AUDIT},
                note="swing noise audit; trials here do not count toward K_swing")
    log(f"swing noise audit: {len(panel)} symbols, {len(days)} days, {n_worlds} worlds, rules {[r.rule_id for r in rules]}")
    rows = []
    for w in range(n_worlds):
        kind = "random_walk" if w % 2 == 0 else "block_permuted"
        world = random_walk_world(panel, seed * 1000 + w) if kind == "random_walk" else block_permuted_world(panel, seed * 1000 + w)
        t0 = time.time()
        ev = evaluate(world, universe, rules, schedule=schedule, days=days, n_slots=n_slots, K=K_AUDIT, full=False)
        r = world_verdict(ev)
        r.update({"world": w, "kind": kind, "seconds": time.time() - t0})
        rows.append(r)
        if (w + 1) % 5 == 0:
            df = pd.DataFrame(rows)
            log(f"  {w + 1}/{n_worlds}: dsr>=.95 {np.mean(df.dsr_K >= 0.95):.2f} | pbo<=.10 {np.mean(df.pbo <= 0.10):.2f} | beats_bh {df.beats_bh.mean():.2f} "
                f"| alpha>0 {df.alpha_above_zero.mean():.2f} | FULL {df.full_gate.mean():.2f} | {r['seconds']:.0f}s/world")
    df = pd.DataFrame(rows)
    df.to_parquet(RAW / "null_audit_swing.parquet", index=False)
    summary = {
        "track": "swing", "n_worlds": n_worlds, "n_symbols": len(panel), "window": [start, end], "K": K_AUDIT, "rules": [r.rule_id for r in rules],
        "rate_dsr_K_ge_0.95": float(np.mean(df.dsr_K >= 0.95)), "rate_pbo_le_0.10": float(np.mean(df.pbo <= 0.10)),
        "rate_beats_buy_and_hold": float(df.beats_bh.mean()), "rate_alpha_ci_above_zero": float(df.alpha_above_zero.mean()),
        "rate_psr_unadjusted_ge_0.95": float(np.mean(df.psr >= 0.95)),
        "rate_full_statistical_gate": float(df.full_gate.mean()),
        "by_kind": {k: float(df.full_gate[df.kind == k].mean()) for k in df.kind.unique()},
        "mean_best_net_bp_per_trade": float(df.mean_net_bp_per_trade.mean()),
        "nominal_level": 0.05, "verdict": None,
        "note": "Block-permuted worlds keep the real 2016-2024 drift, so a long-only rule inherits it as beta; the buy-and-hold and alpha items reject that.",
    }
    summary["verdict"] = "PASS" if summary["rate_full_statistical_gate"] <= 0.05 else "FAIL: the pipeline discovers edges in noise"
    (DECLARATIONS / "M4_NULL_AUDIT_swing.json").write_text(json.dumps(summary, indent=1))
    log(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50, int(sys.argv[2]) if len(sys.argv) > 2 else 100)
