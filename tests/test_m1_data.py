"""M1: planted bad data is caught, ticker reuse is flagged, lists rebuild byte for byte,
the sealed partition is unreadable by the research role, snapshots verify."""
import json
import os
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from aise.data import bars as B
from aise.data.calendar import TradingCalendar
from aise.data.gates import gate_bars
from aise.data.identity import check_symbol
from aise.data.sealed import Gatekeeper, SealedAccessError, is_locked, lock
from aise.data.store import snapshot_dir, verify_snapshot
from aise.data.universe import LISTS, load_membership, load_monthly_lists, members_as_of, monthly_screen
from aise.hashing import sha256_file
from aise.paths import SEALED
from aise.registry import Registry

HAVE_DATA = (snapshot_dir("calendar") / "calendar.parquet").exists()
pytestmark = pytest.mark.skipif(not HAVE_DATA, reason="run scripts/ingest_m1.py daily first")


@pytest.fixture(scope="module")
def cal():
    return TradingCalendar()


def _synthetic_5min(cal, symbol="SYN", day="2024-01-16", n_days=3, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    d = pd.Timestamp(day)
    for _ in range(n_days):
        o, c = cal.session(d)
        t = o
        px = 100.0
        while t < c:
            px *= np.exp(rng.normal(0, 0.0005))
            rows.append({"symbol": symbol, "t": t, "o": px, "h": px * 1.001, "l": px * 0.999, "c": px, "v": 1000, "n": 10, "vw": px})
            t += timedelta(minutes=5)
        d = cal.shift(d, 1)
    return pd.DataFrame(rows)


def test_gates_pass_clean_synthetic(cal):
    df = _synthetic_5min(cal)
    res = gate_bars(df, "5min", cal)
    assert res.passed, res.failures


def test_gates_catch_missing_duplicate_shifted(cal):
    df = _synthetic_5min(cal)
    # missing: drop 5% of bars on day 1
    miss = df.drop(df.index[5:10]).reset_index(drop=True)
    r = gate_bars(miss, "5min", cal, max_missing_frac=0.01)
    assert not r.passed and any(f["check"] == "missing_bars" for f in r.failures)
    # duplicate timestamp
    dup = pd.concat([df, df.iloc[[7]]], ignore_index=True)
    r = gate_bars(dup, "5min", cal)
    assert not r.passed and any(f["check"] == "duplicate" for f in r.failures)
    # shifted timestamp (off the 5-minute grid)
    sh = df.copy()
    sh.loc[3, "t"] = sh.loc[3, "t"] + timedelta(minutes=2)
    r = gate_bars(sh, "5min", cal)
    assert not r.passed and any(f["check"] == "shifted_timestamp" for f in r.failures)
    # close outside the bar's range
    bad = df.copy()
    bad.loc[4, "c"] = bad.loc[4, "h"] * 1.05
    r = gate_bars(bad, "5min", cal)
    assert not r.passed and any(f["check"] == "close_outside_range" for f in r.failures)


def test_ticker_reuse_detector_on_fixtures():
    flags = json.loads((LISTS / "monthly" / "identity_flags.json").read_text())
    for s in ("SHLD", "BBBY", "FB"):
        assert s in flags, f"{s} should be flagged as a reused ticker"
    # a clean large name is not flagged
    assert "AAPL" not in flags and "MSFT" not in flags


def test_identity_check_synthetic_gap_and_jump():
    t = pd.date_range("2020-01-01", periods=100, freq="B", tz="UTC")
    df = pd.DataFrame({"symbol": "X", "t": t, "c": np.linspace(50, 60, 100)})
    assert not check_symbol(df).flagged
    gap = pd.concat([df.iloc[:50], df.iloc[50:].assign(t=df["t"].iloc[50:] + pd.Timedelta(days=400))])
    assert check_symbol(gap).flagged
    jump = df.copy()
    jump.loc[jump.index[60:], "c"] *= 10
    assert check_symbol(jump).flagged
    # a real 4:1 split is explained and not flagged
    split = df.copy()
    split.loc[split.index[60:], "c"] /= 4
    ex = str(split["t"].iloc[60].tz_convert("America/New_York").date())
    assert not check_symbol(split, splits={ex: 4.0}).flagged


def test_monthly_lists_rebuild_byte_for_byte(cal):
    """Re-running the screen from the stored daily bars reproduces every monthly file exactly."""
    mem = load_membership()
    lists = load_monthly_lists()
    meta = json.loads((LISTS / "monthly" / "meta.json").read_text())
    assert meta["membership_sha256"] == sha256_file(LISTS / "sp500_history_updated.csv")
    excluded = set(meta["excluded_tickers"])
    # rebuild three rank dates spread across the window
    rds = [sorted(lists)[i] for i in (5, 50, len(lists) - 1)]
    frames = []
    for s in mem.pipe(lambda m: sorted({t for rd in rds for t in members_as_of(m, rd)})):
        df = B.load_bars(s, "daily")
        if df.empty:
            continue
        frames.append(pd.DataFrame({"symbol": s, "date": df["t"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None),
                                    "close": df["c"], "volume": df["v"]}))
    daily = pd.concat(frames, ignore_index=True)
    rebuilt = monthly_screen(mem, daily, pd.DatetimeIndex(pd.to_datetime(rds)), excluded=excluded)
    for rd in rds:
        assert json.dumps(rebuilt[rd]) == (LISTS / "monthly" / f"{rd}.json").read_text()


def test_monthly_screen_is_point_in_time():
    """Nothing after the rank date may change the list: perturb later data and compare."""
    mem = load_membership()
    rd = pd.Timestamp("2020-03-02")
    syms = members_as_of(mem, rd)[:60]
    frames = []
    for s in syms:
        df = B.load_bars(s, "daily")
        if df.empty:
            continue
        frames.append(pd.DataFrame({"symbol": s, "date": df["t"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None),
                                    "close": df["c"], "volume": df["v"]}))
    daily = pd.concat(frames, ignore_index=True)
    a = monthly_screen(mem, daily, pd.DatetimeIndex([rd]), top_n=20)
    later = daily.copy()
    later.loc[later["date"] >= rd, "volume"] *= 1000
    later.loc[later["date"] >= rd, "close"] = 1.0
    b = monthly_screen(mem, later, pd.DatetimeIndex([rd]), top_n=20)
    assert a == b


def test_members_as_of_uses_only_past_rows():
    mem = load_membership()
    before = members_as_of(mem, "2016-06-01")
    assert "META" not in before and "FB" in before


def test_snapshots_verify():
    for d in (snapshot_dir("calendar"), snapshot_dir("lists"), LISTS / "monthly"):
        assert verify_snapshot(d), d


def test_research_loader_refuses_sealed_dates(cal):
    from aise.data.loader import ResearchLoader

    ld = ResearchLoader(cal)
    with pytest.raises(SealedAccessError):
        ld.bars("AAPL", "daily", start="2024-01-01", end="2025-01-01")
    df = ld.bars("AAPL", "daily", start="2024-01-01", end="2024-10-31")
    assert len(df) > 0 and df["date"].max() < pd.Timestamp("2024-11-01")
    assert (df["available_at"] > df["t"]).all()


def test_sealed_partition_unreadable_and_gatekeeper_single_look(tmp_path):
    """Same mechanism as the real sealed/ folder, exercised on a copy so a running ingest is not disturbed."""
    sealed = tmp_path / "sealed"
    (sealed / "bars" / "daily").mkdir(parents=True)
    (sealed / "bars" / "daily" / "X.parquet").write_bytes(b"not really parquet")
    lock(sealed)
    assert is_locked(sealed)
    assert not os.access(sealed / "bars", os.R_OK)
    with pytest.raises(PermissionError):
        (sealed / "bars" / "daily" / "X.parquet").read_bytes()
    reg = Registry(root=tmp_path / "reg")
    gk = Gatekeeper(reg, max_looks=1, path=sealed)
    with pytest.raises(SealedAccessError):
        with gk.open_once("test", [], "no candidates"):
            pass
    with gk.open_once("test", ["rule_x"], "unit test of the single-look gatekeeper, no result read") as p:
        assert (p / "bars" / "daily" / "X.parquet").read_bytes() == b"not really parquet"
    assert is_locked(sealed)
    with pytest.raises(SealedAccessError):
        with gk.open_once("test", ["rule_x"], "a second look must be refused by the gatekeeper"):
            pass
    reg.close()
    from aise.data.sealed import _unlock

    _unlock(sealed)  # so pytest can clean tmp_path


def test_real_sealed_partition_state():
    """The real sealed/ folder exists once ingest has run; after `ingest_m1.py lock` it must be unreadable."""
    if not SEALED.exists():
        pytest.skip("no sealed partition yet")
    if (LISTS.parent.parent.parent / "logs" / "ingest_5min.log").exists() and not is_locked():
        pytest.skip("ingest still writing; lock step not run yet")
    assert is_locked()
