"""White's Reality Check with the Politis-Romano stationary bootstrap (Sullivan et al., note 04; R5.11).

Input: T x N matrix of daily net returns (one column per trial) and an optional benchmark series
(default: zero, i.e. cash). f_k = column k minus benchmark. Statistic V = max_k sqrt(T) * mean(f_k).
All columns are resampled together with the same day indices, each column is re-centred on its own
mean, and p = share of bootstrap maxima >= V. The index draws depend only on (T, B, block, seed),
never on N, so adding columns with the same seed can only raise the bootstrap maxima.

Block length: Sullivan used B = 500; the 10-day mean block for intraday-flat daily returns is an
inference of this project, so 5 and 20 are reported beside it.
"""
from __future__ import annotations

import numpy as np


def stationary_indices(T: int, B: int, mean_block: float, seed: int) -> np.ndarray:
    """B x T index matrix of stationary-bootstrap resamples (geometric blocks, circular)."""
    rng = np.random.default_rng(seed)
    p = 1.0 / max(mean_block, 1.0)
    idx = np.empty((B, T), dtype=np.int32)
    idx[:, 0] = rng.integers(0, T, size=B)
    restart = rng.random((B, T)) < p
    starts = rng.integers(0, T, size=(B, T))
    for t in range(1, T):
        idx[:, t] = np.where(restart[:, t], starts[:, t], (idx[:, t - 1] + 1) % T)
    return idx


def _boot_means(F: np.ndarray, idx: np.ndarray, chunk: int = 100) -> np.ndarray:
    B = idx.shape[0]
    out = np.empty((B, F.shape[1]))
    for i in range(0, B, chunk):
        out[i:i + chunk] = F[idx[i:i + chunk]].mean(axis=1)
    return out


def _one(F: np.ndarray, block: float, B: int, seed: int) -> dict:
    T, N = F.shape
    mu = F.mean(axis=0)
    V = float(np.sqrt(T) * mu.max())
    idx = stationary_indices(T, B, block, seed)
    bm = _boot_means(F, idx)
    Vstar = np.sqrt(T) * (bm - mu).max(axis=1)
    best = int(mu.argmax())
    naive_star = np.sqrt(T) * (bm[:, best] - mu[best])
    Vk = np.sqrt(T) * mu
    return {"mean_block": block, "V": V, "best_col": best,
            "rc_p": float((Vstar >= V).mean()),
            # single-step adjusted p for every column: share of bootstrap maxima at or above that column's own statistic
            "per_col_p": [float((Vstar >= x).mean()) for x in Vk],
            "naive_p_best": float((naive_star >= V).mean())}


def reality_check(M, benchmark=None, B: int = 2000, mean_block: float = 10, seed: int = 0,
                  also_blocks: tuple = (5, 20)) -> dict:
    """Return the Reality Check p-value and the naive p-value of the best column alone (side by side)."""
    M = np.asarray(M, float)
    if M.ndim == 1:
        M = M[:, None]
    T, N = M.shape
    F = M - (0.0 if benchmark is None else np.asarray(benchmark, float)[:, None])
    main = _one(F, mean_block, B, seed)
    others = [_one(F, b, B, seed) for b in also_blocks]
    return {"T": T, "N": N, "B": B, "seed": seed,
            "best_col": main["best_col"], "best_mean_daily": float(F.mean(axis=0).max()),
            "reality_check_p": main["rc_p"], "naive_p_best": main["naive_p_best"], "per_column_adjusted_p": main["per_col_p"],
            "other_blocks": [{"mean_block": o["mean_block"], "reality_check_p": o["rc_p"],
                              "naive_p_best": o["naive_p_best"], "per_column_adjusted_p": o["per_col_p"]} for o in others],
            "note": "B=2000, mean block 10 trading days; Sullivan used B=500, the block length is this project's inference"}
