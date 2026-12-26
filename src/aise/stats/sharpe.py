"""Sharpe-ratio inference at the native frequency (R4.9, R5.4, R6.4, R6.10).

Formulas (paraphrased from notes 03 and 11; all per-period, never annualized):
- Variance of the Sharpe estimator with AR(1) dependence (LdP26 Eq. 2):
    V[SR̂] = (1/T) * [ (1+ρ)/(1−ρ) − γ3·SR·(1+ρ+ρ²)/(1−ρ²) + ((γ4−1)/4)·SR²·(1+ρ²)/(1−ρ²) ]
  with ρ = 0 this is the 2014 form (1 − γ3·SR + ((γ4−1)/4)·SR²)/T  (note 03 uses T−1).
- PSR(SR0) = Φ[(SR̂ − SR0) / σ(SR0)], σ evaluated at SR = SR0 (LdP26) or at SR̂ (2014 form).
- MinTRL = [variance factor at SR0] · (z_{1−α} / (SR̂ − SR0))².
- Power: SR_c = SR0 + σ(SR0)·z_{1−α}; β = Φ[(SR_c − SR1)/σ(SR1)].
- E[max of K] ≈ SR0 + √V · ((1−γ)Φ⁻¹(1−1/K) + γΦ⁻¹(1−1/(K e))), γ = Euler–Mascheroni.
- DSR 2026 = Φ[(SR̂ − SR0,K) / (√V · SD[max of K std normals])]; DSR 2014 = PSR(SR0,K) with the 2014 σ.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional

import numpy as np
from scipy import integrate, stats

EULER_GAMMA = 0.5772156649015329


def moments(r: np.ndarray) -> dict:
    r = np.asarray(r, float)
    r = r[~np.isnan(r)]
    T = len(r)
    mu, sd = r.mean(), r.std(ddof=1)
    z = (r - mu) / sd if sd > 0 else np.zeros_like(r)
    skew = float(np.mean(z ** 3))
    kurt = float(np.mean(z ** 4))  # Pearson (raw) kurtosis, 3 for Normal
    rho = float(np.corrcoef(r[:-1], r[1:])[0, 1]) if T > 2 and sd > 0 else 0.0
    sr = float(mu / sd) if sd > 0 else float("nan")
    return {"T": T, "mean": float(mu), "sd": float(sd), "sr": sr, "skew": skew, "kurt": kurt, "rho": rho}


def var_factor(sr: float, skew: float, kurt: float, rho: float = 0.0) -> float:
    """The bracket in V[SR̂] = factor / T (LdP26 Eq. 2; rho=0 gives the 2014 form)."""
    a = (1 + rho) / (1 - rho)
    b = skew * sr * (1 + rho + rho ** 2) / (1 - rho ** 2)
    c = (kurt - 1) / 4 * sr ** 2 * (1 + rho ** 2) / (1 - rho ** 2)
    return a - b + c


def sr_sd(sr: float, T: int, skew: float, kurt: float, rho: float = 0.0, minus_one: bool = False) -> float:
    return float(np.sqrt(var_factor(sr, skew, kurt, rho) / (T - 1 if minus_one else T)))


def psr(sr_hat: float, T: int, skew: float, kurt: float, rho: float = 0.0, sr0: float = 0.0, form: str = "2026") -> float:
    """form='2026': σ evaluated at SR0 with AR(1); form='2014': σ at SR̂, T−1, no AR(1)."""
    if form == "2014":
        sd = sr_sd(sr_hat, T, skew, kurt, 0.0, minus_one=True)
    else:
        sd = sr_sd(sr0, T, skew, kurt, rho)
    return float(stats.norm.cdf((sr_hat - sr0) / sd))


def min_trl(sr_hat: float, skew: float, kurt: float, rho: float = 0.0, sr0: float = 0.0, alpha: float = 0.05) -> float:
    """Minimum track-record length (periods) for PSR ≥ 1−α; inf if SR̂ ≤ SR0."""
    if sr_hat <= sr0:
        return float("inf")
    z = stats.norm.ppf(1 - alpha)
    return float(var_factor(sr0, skew, kurt, rho) * (z / (sr_hat - sr0)) ** 2)


def power(T: int, skew: float, kurt: float, rho: float, sr1: float, sr0: float = 0.0, alpha: float = 0.05) -> float:
    """1 − β at the alternative SR1 (LdP26 Eqs. 12–17)."""
    z = stats.norm.ppf(1 - alpha)
    sr_c = sr0 + sr_sd(sr0, T, skew, kurt, rho) * z
    beta = stats.norm.cdf((sr_c - sr1) / sr_sd(sr1, T, skew, kurt, rho))
    return float(1 - beta)


def expected_max(K: int, var_sr: float, sr0: float = 0.0) -> float:
    """E[max of K Sharpe estimates] under the null, False Strategy Theorem (DSR14 Eq. 1 / LdP26 Eq. 28)."""
    if K <= 1:
        return sr0
    return float(sr0 + np.sqrt(var_sr) * ((1 - EULER_GAMMA) * stats.norm.ppf(1 - 1 / K) + EULER_GAMMA * stats.norm.ppf(1 - 1 / (K * np.e))))


def sd_of_max_std_normals(K: int) -> float:
    """SD of the maximum of K i.i.d. standard normals, by numerical integration (LdP26 Exhibit 4)."""
    if K <= 1:
        return 1.0
    pdf = lambda x: K * stats.norm.pdf(x) * stats.norm.cdf(x) ** (K - 1)  # noqa: E731
    m1 = integrate.quad(lambda x: x * pdf(x), -12, 12)[0]
    m2 = integrate.quad(lambda x: x * x * pdf(x), -12, 12)[0]
    return float(np.sqrt(m2 - m1 ** 2))


def dsr(sr_hat: float, T: int, skew: float, kurt: float, K: int, var_sr: float, rho: float = 0.0, sr0: float = 0.0,
        form: str = "2026") -> dict:
    """Deflated Sharpe ratio. var_sr = cross-trial variance of the per-period Sharpe estimates V[{SR̂_k}]."""
    sr0k = expected_max(K, var_sr, sr0)
    if form == "2014":
        value = psr(sr_hat, T, skew, kurt, 0.0, sr0=sr0k, form="2014")
        sigma = sr_sd(sr_hat, T, skew, kurt, 0.0, minus_one=True)
    else:
        sigma = float(np.sqrt(var_sr) * sd_of_max_std_normals(K)) if K > 1 else sr_sd(sr0, T, skew, kurt, rho)
        value = float(stats.norm.cdf((sr_hat - sr0k) / sigma))
    return {"dsr": value, "sr0_k": sr0k, "sigma": sigma, "K": K, "var_sr": var_sr, "form": form}


@dataclass
class SharpeReport:
    T: int
    sr: float
    skew: float
    kurt: float
    rho: float
    psr_2026: float
    psr_2014: float
    min_trl_periods: float
    power_at_sr1: float
    sr1: float
    K: int
    var_sr: float
    sr0_k: float
    dsr_2026: float
    dsr_2014: float
    units: str = "per-period (native frequency), non-annualized"

    def to_dict(self):
        return asdict(self)


def report(returns: np.ndarray, K: int, var_sr: float, sr1_per_period: float, alpha: float = 0.05) -> SharpeReport:
    m = moments(returns)
    d26 = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K, var_sr, m["rho"], form="2026")
    d14 = dsr(m["sr"], m["T"], m["skew"], m["kurt"], K, var_sr, 0.0, form="2014")
    return SharpeReport(
        T=m["T"], sr=m["sr"], skew=m["skew"], kurt=m["kurt"], rho=m["rho"],
        psr_2026=psr(m["sr"], m["T"], m["skew"], m["kurt"], m["rho"]),
        psr_2014=psr(m["sr"], m["T"], m["skew"], m["kurt"], 0.0, form="2014"),
        min_trl_periods=min_trl(m["sr"], m["skew"], m["kurt"], m["rho"], alpha=alpha),
        power_at_sr1=power(m["T"], m["skew"], m["kurt"], m["rho"], sr1_per_period, alpha=alpha), sr1=sr1_per_period,
        K=K, var_sr=var_sr, sr0_k=d26["sr0_k"], dsr_2026=d26["dsr"], dsr_2014=d14["dsr"],
    )


def cross_trial_variance(sr_estimates: np.ndarray, T: int, rho: float = 0.0) -> dict:
    """V[{SR̂_k}] for the DSR, floored at the single-trial sampling variance under the null.

    Calibration finding (null-world audit, 2026-11-03): with 29 near-duplicate rules the observed
    cross-trial variance can be far below the sampling variance of one Sharpe estimate (≈ (1+ρ)/(1−ρ)/T),
    which makes σ[SR0,K] tiny and the DSR anti-conservative (14% false positives at the 0.95 threshold in
    martingale worlds). The floor restores the nominal rate; both numbers are reported.
    """
    v_cross = float(np.var(np.asarray(sr_estimates, float), ddof=1)) if len(sr_estimates) > 1 else 0.0
    v_floor = float(var_factor(0.0, 0.0, 3.0, rho) / T)
    return {"var_sr": max(v_cross, v_floor), "var_cross_trial": v_cross, "var_floor_single_trial": v_floor, "floored": v_cross < v_floor}


def effective_sample_size_ar1(T: int, rho: float) -> float:
    """T(1−ρ)/(1+ρ) (LdP26 Eq. 61, first term)."""
    return float(T * (1 - rho) / (1 + rho))
