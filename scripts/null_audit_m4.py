"""M4 null-world audit (R4.8). Usage: python scripts/null_audit_m4.py [track] [n_worlds] [n_symbols]

Runs the whole pipeline (29 rules -> engine -> selection -> DSR/PBO/effective K) on synthetic
worlds with no predictability and reports the pass rate against the gate's statistical items.
The audit is an AUDIT run (tag AUDIT): its trials do not count toward K.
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
from aise.paths import DECLARATIONS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats.nullworld import block_permuted_world, evaluate_world, random_walk_world  # noqa: E402

DSR_THRESHOLD, PBO_THRESHOLD, PSR_THRESHOLD = 0.95, 0.10, 0.95


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main(track: str = "daily", n_worlds: int = 100, n_symbols: int = 50, seed: int = 7):
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols(track))
    rng = np.random.default_rng(seed)
    syms = sorted(rng.choice([s for s in union if s in have], size=min(n_symbols, len(have)), replace=False))
    start, end = "2016-04-01", B.DISCOVERY_END
    panel, universe = load_panel(ld, track, syms, start, end)
    days = cal.trading_days_between(start, end)
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    n_slots = len(panel)
    log(f"null audit {track}: {len(panel)} symbols, {len(days)} days, schedule {schedule.name}, {n_worlds} worlds")
    reg = Registry()
    run_id = f"null_audit_{track}_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    reg.add_run(run_id, mode="sweep", track=track, tag="AUDIT", code_hash="audit", config={"n_worlds": n_worlds, "symbols": syms, "schedule": schedule.name},
                note="null-world audit; trials here do not count toward K")
    rows = []
    for w in range(n_worlds):
        kind = "random_walk" if w % 2 == 0 else "block_permuted"
        world = random_walk_world(panel, seed * 1000 + w) if kind == "random_walk" else block_permuted_world(panel, seed * 1000 + w)
        t0 = time.time()
        r = evaluate_world(world, universe, track=track, schedule=schedule, days=days, n_slots=n_slots)
        r.update({"world": w, "kind": kind, "seconds": time.time() - t0})
        rows.append(r)
        if (w + 1) % 5 == 0:
            df = pd.DataFrame(rows)
            full = (df.dsr_K >= DSR_THRESHOLD) & (df.pbo <= PBO_THRESHOLD) & df.beats_bh & df.alpha_above_zero
            log(f"  {w + 1}/{n_worlds}: psr>=.95 {np.mean(df.psr_unadjusted >= PSR_THRESHOLD):.2f} | dsr_K>=.95 {np.mean(df.dsr_K >= DSR_THRESHOLD):.2f} "
                f"| pbo<=.10 {np.mean(df.pbo <= PBO_THRESHOLD):.2f} | beats_bh {df.beats_bh.mean():.2f} | alpha>0 {df.alpha_above_zero.mean():.2f} "
                f"| FULL GATE {full.mean():.2f} | {r['seconds']:.0f}s/world")
            df.to_parquet(RAW / f"null_audit_{track}.parquet", index=False)
    df = pd.DataFrame(rows)
    df.to_parquet(RAW / f"null_audit_{track}.parquet", index=False)
    full = (df.dsr_K >= DSR_THRESHOLD) & (df.pbo <= PBO_THRESHOLD) & df.beats_bh & df.alpha_above_zero
    summary = {
        "track": track, "n_worlds": n_worlds, "n_symbols": len(panel), "window": [start, end],
        "rate_psr_unadjusted_ge_0.95": float(np.mean(df.psr_unadjusted >= PSR_THRESHOLD)),
        "rate_dsr_declaredK_ge_0.95": float(np.mean(df.dsr_K >= DSR_THRESHOLD)),
        "rate_dsr_kLower_ge_0.95": float(np.mean(df.dsr_k_lower >= DSR_THRESHOLD)),
        "rate_pbo_le_0.10": float(np.mean(df.pbo <= PBO_THRESHOLD)),
        "rate_dsr_and_pbo_only": float(np.mean((df.dsr_K >= DSR_THRESHOLD) & (df.pbo <= PBO_THRESHOLD))),
        "rate_beats_buy_and_hold": float(df.beats_bh.mean()), "rate_alpha_ci_above_zero": float(df.alpha_above_zero.mean()),
        "rate_full_statistical_gate (dsr_K & pbo & beats_bh & alpha>0)": float(full.mean()),
        "by_kind": {k: float(full[df.kind == k].mean()) for k in df.kind.unique()},
        "mean_best_sr_daily": float(df.sr_best.mean()), "mean_frac_rules_net_positive": float(df.frac_rules_net_positive.mean()),
        "k_lower_median": float(df.k_lower.median()), "k_upper_median": float(df.k_upper.median()),
        "nominal_level": 0.05, "verdict": None,
        "note": ("DSR and PBO alone do not reject long-only rules in worlds with drift (block-permuted worlds keep the real 2016-2024 drift; "
                 "a long-only rule inherits it as beta). The gate's baseline and alpha items (R12.3e, R6.12) are what reject it; "
                 "the verdict uses the full statistical gate, and the DSR/PBO-only rate is reported as a diagnostic."),
    }
    summary["verdict"] = "PASS" if summary["rate_full_statistical_gate (dsr_K & pbo & beats_bh & alpha>0)"] <= 0.05 else "FAIL: the pipeline discovers edges in noise"
    (DECLARATIONS / f"M4_NULL_AUDIT_{track}.json").write_text(json.dumps(summary, indent=1))
    log(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "daily", int(sys.argv[2]) if len(sys.argv) > 2 else 100, int(sys.argv[3]) if len(sys.argv) > 3 else 50)
