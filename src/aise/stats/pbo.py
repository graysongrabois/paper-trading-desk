"""Probability of backtest overfitting by CSCV (Bailey et al., note 02; R4.4, R6.8).

Input: a T×N matrix of per-period returns (rows = time, columns = trials).
Split rows into S even blocks; for each of the C(S, S/2) combinations, train = half
the blocks, test = the rest. Pick the best column in-sample by the criterion
(Sharpe), find its out-of-sample rank among the N columns; ω = rank/(N+1)
transformed by the logit λ = log(ω/(1−ω)); PBO = P[λ ≤ 0] (the in-sample best is
below median out of sample). Also returns the IS→OOS performance degradation
(slope of OOS Sharpe on IS Sharpe) and the probability of loss out of sample.
"""
from __future__ import annotations

from itertools import combinations

import numpy as np


def _sharpe(x: np.ndarray) -> np.ndarray:
    mu = x.mean(axis=0)
    sd = x.std(axis=0, ddof=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(sd > 0, mu / sd, 0.0)


def cscv(M: np.ndarray, S: int = 16, max_combos: int = 2000, seed: int = 0) -> dict:
    M = np.asarray(M, float)
    T, N = M.shape
    if N < 2:
        raise ValueError("PBO needs at least two trials")
    S = S if S % 2 == 0 else S + 1
    blocks = np.array_split(np.arange(T), S)
    combos = list(combinations(range(S), S // 2))
    rng = np.random.default_rng(seed)
    if len(combos) > max_combos:
        idx = rng.choice(len(combos), size=max_combos, replace=False)
        combos = [combos[i] for i in idx]
    lambdas, is_sr, oos_sr, oos_loss = [], [], [], []
    for train in combos:
        test = [b for b in range(S) if b not in train]
        tr = np.concatenate([blocks[b] for b in train])
        te = np.concatenate([blocks[b] for b in test])
        sr_is = _sharpe(M[tr])
        sr_oos = _sharpe(M[te])
        best = int(np.argmax(sr_is))
        rank = (sr_oos < sr_oos[best]).sum() + 1  # 1..N
        omega = rank / (N + 1)
        lambdas.append(np.log(omega / (1 - omega)))
        is_sr.append(sr_is[best])
        oos_sr.append(sr_oos[best])
        oos_loss.append(float(sr_oos[best] < 0))
    lambdas = np.array(lambdas)
    is_sr, oos_sr = np.array(is_sr), np.array(oos_sr)
    slope = float(np.polyfit(is_sr, oos_sr, 1)[0]) if np.std(is_sr) > 0 else float("nan")
    return {"pbo": float(np.mean(lambdas <= 0)), "n_combos": len(combos), "S": S, "N": N, "T": T,
            "degradation_slope": slope, "prob_oos_loss": float(np.mean(oos_loss)),
            "mean_is_sr_best": float(is_sr.mean()), "mean_oos_sr_best": float(oos_sr.mean()),
            "note": "CSCV is not chronological; diagnostic of the selection procedure, coarse for small N (R4.4)"}
