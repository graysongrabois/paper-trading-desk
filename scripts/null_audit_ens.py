"""EXPERIMENT_03 noise audit of the WHOLE combined-brain pipeline. Usage: python scripts/null_audit_ens.py <worlds> <symbols> [--smoke]

Same world generators, thresholds and PASS rule as the other audits (the full statistical gate passes in <= 5% of worlds). Every world runs
everything: two training samples (one-hour and two-hour labels), fits of three walk-forward folds for both models on both labels,
thresholds, the agreement and cost-cap entry rule, simulation, gate statistics and the Reality Check. Window 2016-04-01 .. 2021-03-31.
Resumable: one row per world in data/raw/null_audit_ens.parquet. DSR uses K = 97 (the cumulative 5-minute track count after this
experiment). AUDIT run: nothing here counts toward K. --smoke writes to a scratch file and never writes the verdict JSON.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.engine.sweep import load_panel  # noqa: E402
from aise.ml import rules_ens, rules_ml, train  # noqa: E402
from aise.paths import DECLARATIONS, RAW  # noqa: E402
from aise.stats.nullworld import block_permuted_world, evaluate_world, random_walk_world  # noqa: E402
from aise.stats.reality_check import reality_check  # noqa: E402

DSR_T, PBO_T, PSR_T, K_CUM = 0.95, 0.10, 0.95, 97
START, END = "2016-04-01", "2021-03-31"
EVAL_START = "2018-04-01"


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def run_world(world, universe, schedule, eval_days, n_slots, folds):
    """The entire pipeline on one world."""
    d = Path(tempfile.mkdtemp(prefix="null_ens_"))
    try:
        n_rows = 0
        for hold in rules_ens.HOLDS:
            parts = [train.rows_for_symbol(s, df.reset_index(drop=True), schedule, universe[s], horizon=hold) for s, df in world.items()]
            sample = pd.concat([p for p in parts if len(p)], ignore_index=True)
            n_rows += len(sample)
            train.fit_all(sample, d / f"h{hold}", folds=folds, log=lambda *_: None)
        rules = rules_ens.ens_family(d, schedule)
        r = evaluate_world(world, universe, track="5min", schedule=schedule, days=eval_days, n_slots=n_slots, rules=rules,
                           K_declared=K_CUM, return_series=True)
        M = r.pop("_M")
        if M.shape[1] >= 1:
            rc = reality_check(M.values, B=1000, seed=0, also_blocks=())
            r.update({"rc_p": rc["reality_check_p"], "rc_naive_p": rc["naive_p_best"]})
        else:
            r.update({"rc_p": 1.0, "rc_naive_p": 1.0})
        r["n_sample_rows"] = int(n_rows)
        return r
    finally:
        for hold in rules_ens.HOLDS:
            rules_ens._BANKS.pop(str(d / f"h{hold}"), None)
        shutil.rmtree(d, ignore_errors=True)


def main(n_worlds: int, n_symbols: int, smoke: bool = False, seed: int = 7):
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols("5min"))
    rng = np.random.default_rng(seed)
    pool = [s for s in union if s in have]
    syms = sorted(rng.choice(pool, size=min(n_symbols, len(pool)), replace=False))
    panel, universe = load_panel(ld, "5min", syms, START, END)
    days = cal.trading_days_between(START, END)
    eval_days = days[days >= pd.Timestamp(EVAL_START)]
    schedule = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
    n_slots = len(panel)
    folds = train.fold_table()[:3]
    out_path = (ROOT / "logs" / "null_audit_ens_smoke.parquet") if smoke else RAW / "null_audit_ens.parquet"
    rows = pd.read_parquet(out_path).to_dict("records") if out_path.exists() else []
    done = {r["world"] for r in rows}
    log(f"combined-brain null audit: {len(panel)} symbols, {len(eval_days)} evaluation days, {n_worlds} worlds ({len(done)} already done)")
    for w in range(n_worlds):
        if w in done:
            continue
        kind = "random_walk" if w % 2 == 0 else "block_permuted"
        world = random_walk_world(panel, seed * 1000 + w) if kind == "random_walk" else block_permuted_world(panel, seed * 1000 + w)
        t0 = time.time()
        r = run_world(world, universe, schedule, eval_days, n_slots, folds)
        r.update({"world": w, "kind": kind, "seconds": time.time() - t0})
        rows.append(r)
        pd.DataFrame(rows).to_parquet(out_path, index=False)
        log(f"  world {w + 1}/{n_worlds} ({kind}) {r['seconds']:.0f}s: best {r['best']} sr {r['sr_best']:.3f} dsr {r['dsr_K']:.3f} pbo {r['pbo']:.2f} rc_p {r['rc_p']:.3f}")
    df = pd.DataFrame(rows)
    if len(df) < n_worlds:
        return
    full = (df.dsr_K >= DSR_T) & (df.pbo <= PBO_T) & df.beats_bh & df.alpha_above_zero & (df.rc_p < 0.05)
    rate = float(full.mean())
    summary = {
        "family": "ens (EXPERIMENT_03)", "track": "5min", "n_worlds": int(len(df)), "n_symbols": len(panel), "window": [START, END], "test_folds": 3,
        "K_used_for_DSR": K_CUM,
        "rate_psr_unadjusted_ge_0.95": float(np.mean(df.psr_unadjusted >= PSR_T)),
        "rate_dsr_declaredK_ge_0.95": float(np.mean(df.dsr_K >= DSR_T)),
        "rate_pbo_le_0.10": float(np.mean(df.pbo <= PBO_T)),
        "rate_beats_buy_and_hold": float(df.beats_bh.mean()), "rate_alpha_ci_above_zero": float(df.alpha_above_zero.mean()),
        "rate_reality_check_p_lt_0.05": float((df.rc_p < 0.05).mean()), "rate_naive_best_p_lt_0.05": float((df.rc_naive_p < 0.05).mean()),
        "rate_full_statistical_gate (dsr_K & pbo & beats_bh & alpha>0 & reality_check)": rate,
        "by_kind": {k: float(full[df.kind == k].mean()) for k in df.kind.unique()},
        "mean_rules_that_traded_per_world": float(df.n_rules_traded.mean()), "mean_best_sr_daily": float(df.sr_best.mean()), "mean_frac_rules_net_positive": float(df.frac_rules_net_positive.mean()),
        "nominal_level": 0.05, "verdict": "PASS" if rate <= 0.05 else "FAIL: the pipeline discovers edges in noise",
    }
    if smoke:
        log(json.dumps(summary, indent=1))
        return
    (DECLARATIONS / "M4_NULL_AUDIT_ens.json").write_text(json.dumps(summary, indent=1))
    log(json.dumps(summary, indent=1))


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    main(int(a[0]) if a else 50, int(a[1]) if len(a) > 1 else 20, smoke="--smoke" in sys.argv)
