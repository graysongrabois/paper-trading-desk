"""Null-world audit (R4.8): run the whole pipeline on data with no predictability.

Two generators:
- random_walk: log prices from i.i.d. Normal increments with the panel's volatility, no drift;
- block_permuted: each symbol's real bar-to-bar log returns are block-shuffled (blocks of `block`
  bars) so the marginal distribution and short-run volatility clustering survive while any
  predictable structure across bars is destroyed. Opens are rebuilt from the previous close plus
  the real open-gap ratio (also shuffled with its block).
For each world the 29 rules run through the same engine, selection (best net Sharpe), DSR at the
declared K, PBO and the gate's statistical items; the audit reports the rate at which a world
"passes" (DSR ≥ 0.95 or PBO ≤ 0.10 or PSR ≥ 0.95 unadjusted) which must stay at or below the
nominal level after deflation.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..engine.rules import Rule, declared_family
from ..engine.vectorized import simulate_portfolio
from .effective_k import effective_k
from .pbo import cscv
from .sharpe import cross_trial_variance, dsr, moments, psr


def _rebuild(df: pd.DataFrame, log_c: np.ndarray, gap: np.ndarray, hl: tuple[np.ndarray, np.ndarray]) -> pd.DataFrame:
    out = df.copy()
    c = np.exp(log_c)
    o = np.empty_like(c)
    o[0] = c[0] * gap[0]
    o[1:] = c[:-1] * gap[1:]
    out["c"], out["o"] = c, o
    out["h"] = np.maximum(o, c) * hl[0]
    out["l"] = np.minimum(o, c) * hl[1]
    return out


def random_walk_world(panel: dict[str, pd.DataFrame], seed: int) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    out = {}
    for s, df in panel.items():
        c = df["c"].values
        lr = np.diff(np.log(c))
        vol = lr.std() if len(lr) > 1 else 0.01
        # martingale in price: E[c_{t+1} | c_t] = c_t, so the log drift is -vol^2/2 (no risk premium, no predictability)
        inc = rng.normal(-0.5 * vol ** 2, vol, len(c) - 1)
        log_c = np.r_[np.log(c[0]), np.log(c[0]) + np.cumsum(inc)]
        gap = np.exp(rng.normal(0, max(1e-6, np.std(np.log(df["o"].values[1:] / c[:-1]))), len(c))) if len(c) > 1 else np.ones(len(c))
        hu = (df["h"] / np.maximum(df["o"], df["c"])).values
        lu = (df["l"] / np.minimum(df["o"], df["c"])).values
        out[s] = _rebuild(df, log_c, gap, (rng.permutation(hu), rng.permutation(lu)))
    return out


def block_permuted_world(panel: dict[str, pd.DataFrame], seed: int, block: int = 20) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    out = {}
    for s, df in panel.items():
        c = df["c"].values
        n = len(c)
        if n < 3:
            out[s] = df.copy()
            continue
        lr = np.diff(np.log(c))
        gap = np.r_[1.0, df["o"].values[1:] / c[:-1]]
        hu = (df["h"] / np.maximum(df["o"], df["c"])).values
        lu = (df["l"] / np.minimum(df["o"], df["c"])).values
        idx = np.arange(1, n)
        blocks = np.array_split(idx, max(1, (n - 1) // block))
        order = rng.permutation(len(blocks))
        perm = np.concatenate([blocks[i] for i in order])
        new_lr = lr[perm - 1]
        log_c = np.r_[np.log(c[0]), np.log(c[0]) + np.cumsum(new_lr)]
        new_gap = np.r_[gap[0], gap[perm]]
        out[s] = _rebuild(df, log_c, new_gap, (np.r_[hu[0], hu[perm]], np.r_[lu[0], lu[perm]]))
        if "v" in df.columns:   # volume moves with its block (ML family); the random-walk world keeps real volume unchanged
            v = df["v"].values
            out[s]["v"] = np.r_[v[0], v[perm]]
    return out


def evaluate_world(panel, universe, *, track: str, schedule: CostSchedule, days: pd.DatetimeIndex, n_slots: int,
                   rules: Optional[list[Rule]] = None, K_declared: int = 29, sr1_per_period: float = 0.5 / np.sqrt(252),
                   return_series: bool = False) -> dict:
    rules = rules or declared_family()
    series = {}
    for r in rules:
        res = simulate_portfolio(panel, r, track=track, schedule=schedule, n_slots=n_slots, universe=universe, days=days)
        series[r.rule_id] = res.daily_net
    M = pd.DataFrame(series)
    n_all = M.shape[1]
    M = M.loc[:, M.std(ddof=1) > 0]            # a rule that never traded in this world has no Sharpe ratio; it cannot pass anything
    if M.shape[1] < 2:
        out = {"best": None, "sr_best": 0.0, "psr_unadjusted": 0.0, "dsr_K": 0.0, "dsr_k_lower": 0.0, "k_lower": 1, "k_upper": 1, "pbo": 1.0,
               "mean_net_best": 0.0, "frac_rules_net_positive": float((M.mean() > 0).sum() / max(n_all, 1)), "sr_buy_and_hold": 0.0, "beats_bh": False,
               "alpha_daily": 0.0, "alpha_ci_lo": 0.0, "alpha_above_zero": False, "beta": 0.0, "n_rules_traded": int(M.shape[1])}
        if return_series:
            out["_M"] = M
        return out
    srs = M.mean() / M.std(ddof=1)
    best = srs.idxmax()
    m = moments(M[best].values)
    var_sr = cross_trial_variance(srs.values, m["T"], m["rho"])["var_sr"]
    d = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K_declared, var_sr, m["rho"])
    ek = effective_k(M.values)
    d_lo = dsr(m["sr"], m["T"], m["skew"], m["kurt"], ek["k_lower"], var_sr, m["rho"])
    p = cscv(M.values, S=8)
    # gate item (e) inside the world: beat the world's own buy-and-hold and have alpha above zero vs its market
    from .baselines import alpha_beta, buy_and_hold

    bh = buy_and_hold(panel, universe, track=track, schedule=schedule, n_slots=n_slots, days=days).daily_net
    sr_bh = float(bh.mean() / bh.std(ddof=1)) if bh.std(ddof=1) > 0 else 0.0
    ab = alpha_beta(M[best], bh)
    out = {"best": best, "sr_best": m["sr"], "psr_unadjusted": psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
            "dsr_K": d["dsr"], "dsr_k_lower": d_lo["dsr"], "k_lower": ek["k_lower"], "k_upper": ek["k_upper"], "pbo": p["pbo"],
            "mean_net_best": float(M[best].mean()), "frac_rules_net_positive": float((M.mean() > 0).sum() / max(n_all, 1)), "n_rules_traded": int(M.shape[1]),
            "sr_buy_and_hold": sr_bh, "beats_bh": bool(m["sr"] > sr_bh), "alpha_daily": ab["alpha_daily"], "alpha_ci_lo": ab["alpha_ci95"][0],
            "alpha_above_zero": bool(ab["alpha_ci95"][0] > 0), "beta": ab["beta"]}
    if return_series:
        out["_M"] = M
    return out
