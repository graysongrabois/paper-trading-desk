"""Benchmarks run on the same panel, window, costs and timing (T7; R6.12 alpha vs beta)."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from ..costs.schedule import CostSchedule
from ..engine.rules import Rule
from ..engine.vectorized import PortfolioResult, simulate_portfolio


def _planted(name: str, sig_by_symbol: dict[str, np.ndarray]) -> Rule:
    return Rule(name, "baseline", {}, "baseline", lambda o, h, l, c: np.zeros(len(c), np.int8))


def always_long(panel, universe, *, track, schedule, cost_multiplier=1.0, delay=0, n_slots=150, days=None) -> PortfolioResult:
    sigs = {s: np.ones(len(df), np.int8) for s, df in panel.items()}
    return simulate_portfolio(panel, _planted("always_long", sigs), track=track, schedule=schedule, cost_multiplier=cost_multiplier,
                              delay=delay, n_slots=n_slots, universe=universe, days=days, signals=sigs)


def buy_and_hold(panel, universe, *, track, schedule, n_slots=150, days=None) -> PortfolioResult:
    """Equal-weight buy-and-hold of the same slots: always long, one entry cost, no exits except membership changes."""
    return always_long(panel, universe, track=track, schedule=schedule, cost_multiplier=1.0, delay=0, n_slots=n_slots, days=days)


def last_sign(panel, universe, *, track, schedule, cost_multiplier=1.0, delay=0, n_slots=150, days=None) -> PortfolioResult:
    """Long after an up bar (persistence)."""
    sigs = {}
    for s, df in panel.items():
        c = df["c"].values
        sig = np.zeros(len(c), np.int8)
        sig[1:] = (c[1:] > c[:-1])
        sigs[s] = sig
    return simulate_portfolio(panel, _planted("last_sign", sigs), track=track, schedule=schedule, cost_multiplier=cost_multiplier,
                              delay=delay, n_slots=n_slots, universe=universe, days=days, signals=sigs)


def random_same_trade_count(panel, universe, strategy_signals: dict[str, np.ndarray], *, track, schedule, n_draws=1000, seed=0,
                            cost_multiplier=1.0, delay=0, n_slots=150, days=None, max_symbols: Optional[int] = None) -> pd.DataFrame:
    """Distribution of net daily Sharpe over random strategies with the same number of long bars per symbol
    (block-shuffled position runs, so the hold structure is kept). Returns a frame of summary stats per draw."""
    rng = np.random.default_rng(seed)
    syms = list(panel)
    if max_symbols:
        syms = syms[:max_symbols]
    rows = []
    for d in range(n_draws):
        sigs = {}
        for s in syms:
            sig = strategy_signals[s]
            # split into runs of equal value, shuffle the runs
            if len(sig) == 0:
                sigs[s] = sig
                continue
            change = np.r_[True, sig[1:] != sig[:-1]]
            starts = np.flatnonzero(change)
            runs = np.split(sig, starts[1:])
            rng.shuffle(runs)
            sigs[s] = np.concatenate(runs).astype(np.int8)
        res = simulate_portfolio({s: panel[s] for s in syms}, _planted("random", sigs), track=track, schedule=schedule,
                                 cost_multiplier=cost_multiplier, delay=delay, n_slots=n_slots,
                                 universe=None if universe is None else {s: universe[s] for s in syms}, days=days, signals=sigs)
        sm = res.summary()
        rows.append({"draw": d, "sharpe_daily": sm["sharpe_daily"], "mean_net_daily": sm["mean_net_daily"], "n_trades": sm["n_trades"]})
    return pd.DataFrame(rows)


def alpha_beta(strategy_daily: pd.Series, market_daily: pd.Series, rf_daily: Optional[pd.Series] = None) -> dict:
    """OLS of strategy excess return on market excess return; HAC (Newey–West, 5 lags) standard errors."""
    df = pd.DataFrame({"s": strategy_daily, "m": market_daily}).dropna()
    if rf_daily is not None:
        rf = rf_daily.reindex(df.index).fillna(0.0)
        df["s"] = df["s"] - rf
        df["m"] = df["m"] - rf
    y = df["s"].values
    X = np.c_[np.ones(len(df)), df["m"].values]
    beta_hat = np.linalg.lstsq(X, y, rcond=None)[0]
    resid = y - X @ beta_hat
    n, k = X.shape
    XtX_inv = np.linalg.inv(X.T @ X)
    L = 5
    S = (X * resid[:, None]).T @ (X * resid[:, None])
    for lag in range(1, L + 1):
        w = 1 - lag / (L + 1)
        G = (X[lag:] * resid[lag:, None]).T @ (X[:-lag] * resid[:-lag, None])
        S += w * (G + G.T)
    cov = XtX_inv @ S @ XtX_inv
    se = np.sqrt(np.diag(cov))
    return {"alpha_daily": float(beta_hat[0]), "alpha_se": float(se[0]), "alpha_ci95": [float(beta_hat[0] - 1.96 * se[0]), float(beta_hat[0] + 1.96 * se[0])],
            "beta": float(beta_hat[1]), "beta_se": float(se[1]), "n": int(n), "units": "daily simple returns; HAC(5) SE"}


def follow_the_best_so_far(returns_matrix: pd.DataFrame, min_history: int = 252) -> pd.Series:
    """Recursive selection baseline (R7.7): each day hold the rule with the best Sharpe to date (strictly prior data)."""
    M = returns_matrix.values
    T, N = M.shape
    out = np.zeros(T)
    cs = np.cumsum(M, axis=0)
    cs2 = np.cumsum(M ** 2, axis=0)
    for t in range(min_history, T):
        n = t  # data through t-1
        mu = cs[t - 1] / n
        var = cs2[t - 1] / n - mu ** 2
        sr = np.where(var > 0, mu / np.sqrt(np.clip(var, 1e-18, None)), -np.inf)
        out[t] = M[t, int(np.argmax(sr))]
    return pd.Series(out, index=returns_matrix.index)
