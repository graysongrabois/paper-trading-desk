import numpy as np

from aise.stats.nullworld import block_permuted_world, random_walk_world
from ml_synth import make_symbol


def test_volume_in_null_worlds():
    df = make_symbol(1, False, start="2020-01-02", end="2020-02-14")
    panel = {"S0": df}
    rw = random_walk_world(panel, 3)["S0"]
    assert np.array_equal(rw["v"].values, df["v"].values)           # random-walk world: real volume unchanged
    bp = block_permuted_world(panel, 3, block=20)["S0"]
    assert len(bp) == len(df)
    # volume moved with its block: every permuted volume is a real volume value
    assert set(np.round(bp["v"].values, 6)) <= set(np.round(df["v"].values, 6))
    assert not np.array_equal(bp["v"].values, df["v"].values)
