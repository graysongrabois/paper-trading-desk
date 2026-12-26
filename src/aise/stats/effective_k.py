"""Effective number of independent trials (R5.5): clustering, Marchenko–Pastur, effective rank.

Input: T×N return matrix. Returns lower and upper bounds:
- clusters: silhouette-optimal k-means on the correlation distance (independent *ideas*);
- marchenko_pastur: eigenvalues of the correlation matrix above the MP upper edge
  (1+√(N/T))² count as signal directions;
- effective_rank: exp(entropy of normalized eigenvalues) — counts variants too (upper bound).
Validated only on simulated clusters (LdP26 A.3); reported as bounds, never as a point estimate.
"""
from __future__ import annotations

import numpy as np


def _corr(M: np.ndarray) -> np.ndarray:
    X = np.asarray(M, float)
    X = X - X.mean(axis=0)
    sd = X.std(axis=0)
    sd[sd == 0] = 1.0
    X = X / sd
    return np.corrcoef(X, rowvar=False)


def effective_rank(M: np.ndarray) -> float:
    C = _corr(M)
    w = np.clip(np.linalg.eigvalsh(C), 1e-12, None)
    p = w / w.sum()
    return float(np.exp(-(p * np.log(p)).sum()))


def marchenko_pastur_count(M: np.ndarray) -> int:
    T, N = M.shape
    C = _corr(M)
    w = np.linalg.eigvalsh(C)
    edge = (1 + np.sqrt(N / T)) ** 2
    return int(max(1, (w > edge).sum()))


def _kmeans(D: np.ndarray, k: int, seed: int, iters: int = 50) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = D.shape[0]
    centers = rng.choice(n, size=k, replace=False)
    labels = np.argmin(D[:, centers], axis=1)
    for _ in range(iters):
        new_centers = []
        for j in range(k):
            members = np.flatnonzero(labels == j)
            if len(members) == 0:
                new_centers.append(centers[j])
                continue
            # medoid: member minimizing total distance to the cluster
            sub = D[np.ix_(members, members)]
            new_centers.append(members[int(np.argmin(sub.sum(axis=1)))])
        new_centers = np.array(new_centers)
        new_labels = np.argmin(D[:, new_centers], axis=1)
        if np.array_equal(new_labels, labels) and np.array_equal(new_centers, centers):
            break
        labels, centers = new_labels, new_centers
    return labels


def _silhouette(D: np.ndarray, labels: np.ndarray) -> float:
    n = len(labels)
    ks = np.unique(labels)
    if len(ks) < 2:
        return -1.0
    s = np.zeros(n)
    for i in range(n):
        own = labels == labels[i]
        own[i] = False
        a = D[i, own].mean() if own.any() else 0.0
        b = min(D[i, labels == k].mean() for k in ks if k != labels[i])
        s[i] = (b - a) / max(a, b) if max(a, b) > 0 else 0.0
    return float(s.mean())


def cluster_count(M: np.ndarray, k_max: int = 10, seed: int = 0) -> tuple[int, float]:
    """Silhouette-optimal number of clusters on correlation distance sqrt(0.5(1-ρ))."""
    C = _corr(M)
    D = np.sqrt(np.clip(0.5 * (1 - C), 0, None))
    np.fill_diagonal(D, 0.0)
    n = D.shape[0]
    best_k, best_s = 1, -1.0
    for k in range(2, min(k_max, n - 1) + 1):
        s_k = max(_silhouette(D, _kmeans(D, k, seed + r)) for r in range(8))  # restarts: k-medoids has local optima
        if s_k > best_s:
            best_k, best_s = k, s_k
    return best_k, best_s


def effective_k(M: np.ndarray) -> dict:
    T, N = M.shape
    kc, sil = cluster_count(M)
    kmp = marchenko_pastur_count(M)
    er = effective_rank(M)
    lower = max(1, min(kc, kmp))
    upper = max(lower, int(np.ceil(er)))
    return {"N": N, "clusters": kc, "silhouette": sil, "marchenko_pastur": kmp, "effective_rank": er,
            "k_lower": lower, "k_upper": min(upper, N),
            "note": "estimators validated only on simulated clusters (LdP26 A.3); report DSR at both bounds"}
