import numpy as np
from aise.stats.reality_check import reality_check


def test_noise_rejects_near_nominal():
    rej = 0
    for s in range(200):
        M = np.random.default_rng(s).normal(0, 0.01, size=(250, 10))
        rej += reality_check(M, B=200, seed=s, also_blocks=())["reality_check_p"] < 0.05
    assert 0.01 <= rej / 200 <= 0.10


def test_planted_column_found():
    rng = np.random.default_rng(1)
    M = rng.normal(0, 0.01, size=(500, 10))
    M[:, 3] += 0.003
    r = reality_check(M, B=500, seed=1)
    assert r["reality_check_p"] < 0.01 and r["best_col"] == 3


def test_more_noise_columns_never_lowers_p():
    rng = np.random.default_rng(2)
    base = rng.normal(0.0004, 0.01, size=(400, 1))
    base[:, 0] += 0.0008  # clearly the best column
    p_prev = reality_check(base, B=400, seed=5, also_blocks=())["reality_check_p"]
    cols = base
    for k in range(6):
        cols = np.hstack([cols, rng.normal(-0.0005, 0.01, size=(400, 1))])  # worse than the base column
        r = reality_check(cols, B=400, seed=5, also_blocks=())
        assert r["best_col"] == 0
        assert r["reality_check_p"] >= p_prev - 1e-12
        p_prev = r["reality_check_p"]


def test_single_column_equals_plain_bootstrap():
    x = np.random.default_rng(3).normal(0.0006, 0.01, size=400)
    r = reality_check(x, B=2000, mean_block=1, seed=3, also_blocks=())
    assert r["reality_check_p"] == r["naive_p_best"]
    rng = np.random.default_rng(99)
    T = len(x)
    bm = np.array([x[rng.integers(0, T, T)].mean() for _ in range(4000)])
    plain = float((np.sqrt(T) * (bm - x.mean()) >= np.sqrt(T) * x.mean()).mean())
    assert abs(plain - r["reality_check_p"]) < 0.03
