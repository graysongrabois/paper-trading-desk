"""M4: PSR/DSR/MinTRL/PBO/effective-K reproduce the worked examples in notes 02, 03 and 11."""
import numpy as np
import pandas as pd
import pytest

from aise.stats import sharpe as S
from aise.stats.effective_k import effective_k, effective_rank
from aise.stats.pbo import cscv


def test_expected_max_matches_exhibit_1_note03():
    # unit variance, null: E[max] = 1.58 (N=10), 2.53 (100), 3.26 (1000)
    assert abs(S.expected_max(10, 1.0) - 1.58) < 0.01
    assert abs(S.expected_max(100, 1.0) - 2.53) < 0.01
    assert abs(S.expected_max(1000, 1.0) - 3.26) < 0.01


def test_dsr_2014_worked_example_note03():
    # annualized SR 2.5 over 5 years daily (T=1250), skew -3, kurt 10, N=100, V annual 1/2
    sr = 2.5 / np.sqrt(250)
    var_sr = 0.5 / 250
    d = S.dsr(sr, 1250, -3.0, 10.0, 100, var_sr, form="2014")
    assert abs(d["sr0_k"] - 0.1132) < 0.0005
    assert abs(d["dsr"] - 0.9004) < 0.001
    assert abs(S.dsr(sr, 1250, -3.0, 10.0, 46, var_sr, form="2014")["dsr"] - 0.9505) < 0.001
    assert abs(S.dsr(sr, 1250, 0.0, 3.0, 88, var_sr, form="2014")["dsr"] - 0.9505) < 0.001


def test_ldp26_worked_examples_note11():
    T, sr, skew, kurt, rho = 24, 0.456, -2.448, 10.164, 0.2
    assert abs(S.sr_sd(sr, T, skew, kurt, rho) - 0.379) < 0.002
    assert abs(S.sr_sd(sr, T, 0.0, 3.0, 0.0) - 0.214) < 0.002
    assert abs(S.psr(sr, T, skew, kurt, rho, sr0=0.0) - 0.966) < 0.002
    assert abs(S.psr(sr, T, skew, kurt, rho, sr0=0.1) - 0.900) < 0.002
    assert abs(S.min_trl(sr, skew, kurt, rho, sr0=0.0) - 19.54) < 0.2
    assert abs(S.min_trl(sr, skew, kurt, rho, sr0=0.1) - 39.37) < 0.3
    assert abs((1 - S.power(T, skew, kurt, rho, sr1=0.5)) - 0.411) < 0.003
    assert abs(S.sd_of_max_std_normals(10) - 0.587) < 0.002
    assert abs(S.sd_of_max_std_normals(100) - 0.429) < 0.002
    d = S.dsr(sr, T, skew, kurt, K=10, var_sr=0.1, rho=rho)
    assert abs(d["sr0_k"] - 0.498) < 0.002
    assert abs(d["sigma"] - 0.186) < 0.002
    assert abs(d["dsr"] - 0.41) < 0.01
    # the two DSR forms differ (≈0.45 vs 0.41 on this example, note 03 corrections)
    d14 = S.dsr(sr, T, skew, kurt, K=10, var_sr=0.1, form="2014")
    assert abs(d14["dsr"] - 0.45) < 0.02


def test_dsr_falls_as_trials_accumulate():
    sr = 0.05
    vals = [S.dsr(sr, 1000, 0.0, 3.0, K, 0.0005)["dsr"] for K in (1, 10, 100, 1000)]
    assert all(vals[i] > vals[i + 1] for i in range(3))


def test_pbo_near_half_on_noise_and_low_with_true_signal():
    rng = np.random.default_rng(0)
    T, N = 1000, 20
    noise = rng.normal(0, 0.01, (T, N))
    r = cscv(noise, S=8)
    assert 0.3 < r["pbo"] < 0.7
    signal = noise.copy()
    signal[:, 3] += 0.004  # one genuinely good trial
    r2 = cscv(signal, S=8)
    assert r2["pbo"] < 0.1
    assert r2["mean_oos_sr_best"] > 0


def test_effective_k_bounds_on_simulated_clusters():
    rng = np.random.default_rng(1)
    T = 1500
    f = rng.normal(0, 1, (T, 3))
    cols = []
    for j in range(3):
        for _ in range(6):
            cols.append(f[:, j] + rng.normal(0, 0.3, T))
    M = np.column_stack(cols)
    ek = effective_k(M)
    assert ek["clusters"] == 3
    assert ek["marchenko_pastur"] == 3
    assert ek["k_lower"] <= 3 <= ek["k_upper"] <= 18
    assert 3 <= effective_rank(M) <= 18


def test_moments_and_ess():
    rng = np.random.default_rng(2)
    r = rng.normal(0.001, 0.01, 5000)
    m = S.moments(r)
    assert abs(m["skew"]) < 0.1 and abs(m["kurt"] - 3) < 0.3 and abs(m["rho"]) < 0.05
    assert abs(S.effective_sample_size_ar1(1000, 0.2) - 666.67) < 0.1
