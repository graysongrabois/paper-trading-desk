"""EXPERIMENT_11 (swing track): the declared label-first family on the 2016-2024 discovery sample. Registry rows on track "swing".

Usage: .venv/bin/python scripts/run_swing.py
Preconditions (checked): swing tests green, declarations/M4_NULL_AUDIT_swing.json PASS, EXPERIMENT_11_SWING.md frozen (declared here once).
Writes declarations/results/result_cards_swing_exp11.json and summary_swing_exp11.json; the plain-English write-up is written by hand from them.
"""
from __future__ import annotations

import json
import subprocess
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
from aise.data.factors import CSV, load_factors  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.engine.swing import K_BUDGET_SWING, simulate_swing_portfolio  # noqa: E402
from aise.engine.swing_rules import declared_swing_family  # noqa: E402
from aise.engine.sweep import load_panel  # noqa: E402
from aise.hashing import code_hash  # noqa: E402
from aise.paths import DECLARATIONS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats.swing_gate import GATE, evaluate  # noqa: E402

DECL = "EXPERIMENT_11_SWING.md"


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def preconditions():
    r = subprocess.run([sys.executable, "-m", "pytest", "tests/test_swing_track.py", "tests/test_swing_rules.py", "-q", "-p", "no:warnings"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("swing tests are not green; blocked")
    p = DECLARATIONS / "M4_NULL_AUDIT_swing.json"
    if not p.exists() or json.loads(p.read_text())["verdict"] != "PASS":
        raise SystemExit("swing noise audit missing or failed; blocked (R4.8)")


def main():
    preconditions()
    reg = Registry()
    dh = reg.declare(DECL, DECLARATIONS / DECL)
    if reg.count_trials("swing", tag="confirmatory"):
        raise SystemExit("EXPERIMENT_11 trials already exist in the registry; a re-run is not a new look (write up what is there)")
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    lists = load_monthly_lists()
    union = sorted({s for v in lists.values() for s in v})
    have = set(ld.symbols("daily"))
    syms = [s for s in union if s in have]
    start, end = "2016-04-01", B.DISCOVERY_END
    panel, universe = load_panel(ld, "daily", syms, start, end)
    days = cal.trading_days_between(start, end)
    schedule = CostSchedule.load(RAW / "quotes" / "schedule_measured.json")
    f = load_factors().reindex(days)
    market = (f["mkt_rf"] + f["rf"]).ffill().fillna(0.0)
    rules = declared_swing_family()
    run_id = f"exp11_A_swing_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    cfg = {"universe": "A", "n_slots": 150, "window": [start, end], "symbols": sorted(panel), "schedule": schedule.name, "gate": GATE,
           "rules": {r.rule_id: r.params() for r in rules}}
    reg.add_run(run_id, mode="sweep", track="swing", tag="confirmatory", code_hash=code_hash(), config=cfg, declaration_hash=dh,
                note="EXPERIMENT_11 swing, discovery sample; pool: unaudited community membership list")
    # the exploratory timing look of 2026-11-08 (sw_label_t5, seen before the freeze) is counted first, as declared (section 4)
    if not reg.count_trials("swing", tag="exploratory"):
        r5 = next(r for r in rules if r.rule_id == "sw_label_t5")
        ex = simulate_swing_portfolio(panel, r5, schedule=schedule, n_slots=150, universe=universe, days=days)
        reg.add_trial(f"{run_id}_timing_look_sw_label_t5", run_id=run_id, family="swing_label", rule_id="sw_label_t5", params=r5.params(), track="swing",
                      cost_multiplier=1.0, delay_bars=0, criterion="net_sharpe_daily_DSR2026", rationale="timing look before the freeze (declared)",
                      tag="exploratory", window_start=start, window_end=end, status="done", daily_returns=ex.daily_net,
                      summary={k: v for k, v in ex.summary().items() if k != "exits"}, k_max=K_BUDGET_SWING)
    K = reg.count_trials("swing") + len(rules)
    log(f"{run_id}: {len(panel)} names, {len(days)} days, K_swing after this run = {K}")
    ev = evaluate(panel, universe, rules, schedule=schedule, days=days, n_slots=150, K=K, market=market, full=True, random_draws=100, seed=11, log=log)
    for r in rules:
        res = ev["prim"][r.rule_id]
        card = next((c for c in ev["cards"] if c["rule_id"] == r.rule_id), {})
        reg.add_trial(f"{run_id}_{r.rule_id}", run_id=run_id, family="swing_label", rule_id=r.rule_id, params=r.params(), track="swing",
                      cost_multiplier=1.0, delay_bars=0, criterion="net_sharpe_daily_DSR2026", rationale="EXPERIMENT_11 declared family",
                      tag="confirmatory", window_start=start, window_end=end, status="done", daily_returns=res.daily_net,
                      summary={k: v for k, v in card.items() if k not in ("exits",)}, k_max=K_BUDGET_SWING)
    out = DECLARATIONS / "results"
    (out / "result_cards_swing_exp11.json").write_text(json.dumps(ev["cards"], indent=1, default=str))
    bh = ev["bh"]
    summary = {"run_id": run_id, "track": "swing", "K_swing": reg.count_trials("swing"), "K_budget": K_BUDGET_SWING, "best": ev["best"],
               "pbo": ev["pbo"], "effective_k": ev["effective_k"], "reality_check": ev["rc"], "random_entries": ev.get("random"),
               "buy_and_hold": {"sharpe_daily": ev["sr_bh"], "mean_net_daily_bp": float(bh.mean() * 1e4),
                                "per_year_net_daily_bp": {int(y): float(v * 1e4) for y, v in bh.groupby(bh.index.year).mean().items()}},
               "candidates": [c["rule_id"] for c in ev["cards"] if c.get("passes")], "declaration_sha256": dh,
               "market_for_alpha": "Ken French daily Mkt-RF + RF" if CSV.exists() else "missing"}
    summary["verdict"] = ("NULL: no swing rule passes every gate item on the discovery sample" if not summary["candidates"]
                          else f"{len(summary['candidates'])} candidate(s); the sealed sample stays closed until the owner says so")
    (out / "summary_swing_exp11.json").write_text(json.dumps(summary, indent=1, default=str))
    reg.ledger_add("opus-session", f"EXPERIMENT_11 swing discovery run {run_id}", periods=f"{start}..{end}", symbols=f"{len(panel)} names",
                   slices="result cards", motivates="none", counts_as_trial=True)
    log(json.dumps({k: v for k, v in summary.items() if k not in ("effective_k", "reality_check", "pbo")}, indent=1, default=str))
    for c in ev["cards"]:
        log(f"{c['rule_id']}: {c['n_trades']} trades, net {c['mean_net_bp_per_trade']:.1f} bp/trade (gross {c['mean_gross_bp_per_trade']:.1f}, cost "
            f"{c['mean_cost_bp_per_trade']:.1f}), Sharpe/yr {c['sharpe_annual']:.2f} vs buy-and-hold {ev['sr_bh'] * np.sqrt(252):.2f}, alpha "
            f"{c['alpha_daily_bp']:.2f} bp/day CI {c['alpha_ci95_bp'][0]:.2f}..{c['alpha_ci95_bp'][1]:.2f}, beta {c['beta']:.2f}, DSR {c['dsr_K']:.2f}, "
            f"RC p {c['rc_adjusted_p']:.2f}, gates a{int(c['gate_a_costs'])} b{int(c['gate_b_headroom'])} d{int(c['gate_d_stats'])} "
            f"e{int(c['gate_e_baselines'])} f{int(c['gate_f_reality_check'])}")


if __name__ == "__main__":
    main()
