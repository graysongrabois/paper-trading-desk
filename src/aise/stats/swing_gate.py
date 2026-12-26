"""The swing track's statistics and gate (EXPERIMENT_11). One function runs a family of swing rules on a panel and returns the daily net
matrix, the baselines and a result card per rule, so the real run (`scripts/run_swing.py`) and the noise audit (`scripts/null_audit_swing.py`)
use exactly the same pipeline.

Gate items (declared in declarations/EXPERIMENT_11_SWING.md; all must pass):
 a costs      net per day > 0 at 1x cost, at 2x cost, and with the entry one session late;
 b headroom   gross bp per trade >= 2 x the round-trip cost per trade;
 d statistics DSR at the cumulative swing K >= 0.95, DSR at the upper effective K >= 0.90, PBO <= 0.10, MinTRL <= the sample length;
 e baselines  Sharpe above the same slots' buy-and-hold, market alpha's 95% interval above zero, Sharpe above the 95th percentile of the
              same rule with random entry days (same number of entries per symbol, same ATR brackets);
 f selection  White's Reality Check, per-column adjusted p < 0.05 across the family.
The noise audit uses the statistical items (d's DSR and PBO, e's buy-and-hold and alpha) on worlds with no predictability."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..engine.swing import simulate_swing_portfolio
from .baselines import alpha_beta, buy_and_hold
from .effective_k import effective_k
from .pbo import cscv
from .reality_check import reality_check
from .sharpe import cross_trial_variance, dsr, min_trl, moments, power, psr

GATE = {"dsr_K": 0.95, "dsr_k_upper": 0.90, "pbo": 0.10, "headroom": 2.0, "rc_p": 0.05, "random_pct": 95}


def random_entries(panel: dict, universe: Optional[dict], rule, real: dict, seed: int) -> dict:
    """Same number of entries per symbol as the rule made, on random sessions where the symbol is in the universe and has a bracket."""
    rng = np.random.default_rng(seed)
    out = {}
    for s, df in panel.items():
        df = df.reset_index(drop=True)
        n_real = int(real.get(s, 0))
        e = np.zeros(len(df), bool)
        if n_real:
            _, sp = rule.levels(df)
            ok = np.isfinite(sp)
            if universe is not None and s in universe:
                ok &= np.asarray(universe[s], bool)
            idx = np.flatnonzero(ok[:-1])
            if len(idx):
                e[rng.choice(idx, size=min(n_real, len(idx)), replace=False)] = True
        out[s] = e
    return out


def evaluate(panel: dict, universe: Optional[dict], rules: list, *, schedule: CostSchedule, days: pd.DatetimeIndex, n_slots: int, K: int,
             market: Optional[pd.Series] = None, full: bool = True, random_draws: int = 0, seed: int = 0, log=None) -> dict:
    prim, variants = {}, {}
    for r in rules:
        prim[r.rule_id] = simulate_swing_portfolio(panel, r, schedule=schedule, n_slots=n_slots, universe=universe, days=days)
        if full:
            variants[r.rule_id] = {f"cost{cm:g}_delay{dl}": simulate_swing_portfolio(panel, r, schedule=schedule, n_slots=n_slots, universe=universe,
                                                                                     days=days, cost_multiplier=cm, delay=dl).summary()
                                   for cm, dl in ((0.5, 0), (2.0, 0), (3.0, 0), (1.0, 1))}
        if log:
            log(f"  {r.rule_id}: {prim[r.rule_id].summary()['n_trades']} trades")
    M = pd.DataFrame({k: v.daily_net for k, v in prim.items()})
    bh = buy_and_hold(panel, universe, track="daily", schedule=schedule, n_slots=n_slots, days=days).daily_net
    sr_bh = float(bh.mean() / bh.std(ddof=1)) if bh.std(ddof=1) > 0 else 0.0
    mkt = market.reindex(M.index).fillna(0.0) if market is not None else bh
    traded = M.loc[:, M.std(ddof=1) > 0]
    if traded.shape[1] < 2:
        return {"M": M, "cards": [], "pbo": {"pbo": 1.0}, "best": None, "sr_bh": sr_bh, "prim": prim}
    srs = traded.mean() / traded.std(ddof=1)
    best = srs.idxmax()
    mb = moments(traded[best].values)
    var_sr = cross_trial_variance(srs.values, mb["T"], mb["rho"])["var_sr"]
    ek = effective_k(traded.values)
    pbo = cscv(traded.values, S=16 if full else 8)
    rc = reality_check(traded.values) if full else None
    sr1 = 0.5 / np.sqrt(252)
    cards = []
    for i, rid in enumerate(traded.columns):
        res = prim[rid]
        s = res.summary()
        m = moments(traded[rid].values)
        dK = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K, var_sr, m["rho"])
        dU = dsr(m["sr"], m["T"], m["skew"], m["kurt"], max(K, ek["k_upper"]), var_sr, m["rho"])
        ab = alpha_beta(traded[rid], mkt)
        card = {"rule_id": rid, "T_days": m["T"], "n_trades": s["n_trades"], "exposure": s["exposure"], "mean_sessions_held": s["mean_sessions_held"],
                "exits": s["exits"], "gap_through_stop_trades": s["gap_through_stop_trades"], "worst_gap_loss_bp": s["worst_gap_loss_bp"],
                "skipped_gap_down_entries": s["skipped_gap_down_entries"],
                "mean_net_bp_per_trade": s["mean_net_bp"], "mean_gross_bp_per_trade": s["mean_gross_bp"], "mean_cost_bp_per_trade": s["mean_cost_bp"],
                "mean_net_daily_bp": s["mean_net_daily"] * 1e4, "sharpe_daily": m["sr"], "sharpe_annual": m["sr"] * np.sqrt(252),
                "skew": m["skew"], "kurt": m["kurt"], "rho": m["rho"], "psr_nominal": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
                "dsr_K": dK["dsr"], "dsr_k_upper": dU["dsr"], "K": K, "min_trl_days": min_trl(m["sr"], m["skew"], m["kurt"], m["rho"]),
                "power_at_sr1": power(m["T"], m["skew"], m["kurt"], m["rho"], sr1), "sharpe_buy_and_hold": sr_bh,
                "alpha_daily_bp": ab["alpha_daily"] * 1e4, "alpha_ci95_bp": [x * 1e4 for x in ab["alpha_ci95"]], "beta": ab["beta"]}
        if full:
            v = variants[rid]
            card["variants"] = {k: {"mean_net_daily_bp": x["mean_net_daily"] * 1e4, "sharpe_daily": x["sharpe_daily"], "mean_net_bp_per_trade": x["mean_net_bp"]}
                                for k, x in v.items()}
            card["net_pos_1x"] = s["mean_net_daily"] > 0
            card["net_pos_2x"] = v["cost2_delay0"]["mean_net_daily"] > 0
            card["net_pos_delay1"] = v["cost1_delay1"]["mean_net_daily"] > 0
            card["rc_adjusted_p"] = float(rc["per_column_adjusted_p"][i])
            per_year = traded[rid].groupby(traded.index.year).agg(["mean", "std", "count"])
            card["per_year_net_daily_bp"] = {int(y): float(r["mean"] * 1e4) for y, r in per_year.iterrows()}
        cards.append(card)
    out = {"M": M, "cards": cards, "best": best, "sr_bh": sr_bh, "bh": bh, "pbo": pbo, "effective_k": ek, "var_sr": var_sr, "rc": rc, "prim": prim}
    if random_draws:
        r_best = next(r for r in rules if r.rule_id == best)
        counts = prim[best].trades.groupby("symbol").size().to_dict() if len(prim[best].trades) else {}
        dist = []
        for k in range(random_draws):
            ov = random_entries(panel, universe, r_best, counts, seed + k)
            rr = simulate_swing_portfolio(panel, r_best, schedule=schedule, n_slots=n_slots, universe=universe, days=days, entries_override=ov)
            dist.append(rr.summary()["sharpe_daily"])
            if log and (k + 1) % 20 == 0:
                log(f"  random entries {k + 1}/{random_draws}")
        out["random"] = {"rule": best, "n_draws": random_draws, "sharpe_p95": float(np.percentile(dist, GATE["random_pct"])),
                         "sharpe_mean": float(np.mean(dist)), "share_at_or_above_best": float(np.mean(np.array(dist) >= srs[best]))}
    for c in cards:
        c["beats_buy_and_hold"] = bool(c["sharpe_daily"] > sr_bh)
        c["alpha_ci_above_zero"] = bool(c["alpha_ci95_bp"][0] > 0)
        if full:
            c["gate_a_costs"] = bool(c["net_pos_1x"] and c["net_pos_2x"] and c["net_pos_delay1"])
            hd = (c["mean_gross_bp_per_trade"] or 0) / c["mean_cost_bp_per_trade"] if c["mean_cost_bp_per_trade"] else float("nan")
            c["headroom_x"] = hd
            c["gate_b_headroom"] = bool(hd >= GATE["headroom"])
            c["gate_d_stats"] = bool(c["dsr_K"] >= GATE["dsr_K"] and c["dsr_k_upper"] >= GATE["dsr_k_upper"] and pbo["pbo"] <= GATE["pbo"]
                                     and c["min_trl_days"] <= c["T_days"])
            rnd = out.get("random")
            c["beats_random_entries_p95"] = None if not rnd or rnd["rule"] != c["rule_id"] else bool(c["sharpe_daily"] > rnd["sharpe_p95"])
            c["gate_e_baselines"] = bool(c["beats_buy_and_hold"] and c["alpha_ci_above_zero"] and c["beats_random_entries_p95"] is not False)
            c["gate_f_reality_check"] = bool(c["rc_adjusted_p"] < GATE["rc_p"])
            c["passes"] = bool(c["gate_a_costs"] and c["gate_b_headroom"] and c["gate_d_stats"] and c["gate_e_baselines"] and c["gate_f_reality_check"])
    return out


def world_verdict(ev: dict) -> dict:
    """The noise audit's per-world numbers: the best rule's DSR, the family's PBO, buy-and-hold and alpha (same items as M4_NULL_AUDIT)."""
    if not ev["cards"]:
        return {"best": None, "dsr_K": 0.0, "pbo": 1.0, "beats_bh": False, "alpha_above_zero": False, "psr": 0.0, "sr_best": 0.0, "full_gate": False}
    c = next(x for x in ev["cards"] if x["rule_id"] == ev["best"])
    full = bool(c["dsr_K"] >= GATE["dsr_K"] and ev["pbo"]["pbo"] <= GATE["pbo"] and c["beats_buy_and_hold"] and c["alpha_ci_above_zero"])
    return {"best": ev["best"], "dsr_K": c["dsr_K"], "pbo": ev["pbo"]["pbo"], "beats_bh": c["beats_buy_and_hold"], "alpha_above_zero": c["alpha_ci_above_zero"],
            "psr": c["psr_nominal"], "sr_best": c["sharpe_daily"], "mean_net_bp_per_trade": c["mean_net_bp_per_trade"], "full_gate": full}
