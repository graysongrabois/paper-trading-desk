"""run_rehearsal(start_et=...): the engine's first live bar opens at or after that ET clock; the day's earlier bars are warm-up only (no
decisions logged), so a Scout that picked the names at that clock never saw a bar the engine trades."""
import pandas as pd
import pytest

from aise.eventlog import read_log
from aise.live.rehearsal import run_rehearsal

ET = "America/New_York"
DAY = pd.Timestamp("2026-03-10")


def _groups():
    g = {}
    for d in pd.bdate_range(DAY - pd.offsets.BDay(3), DAY):
        t0 = (pd.Timestamp(d.date()).tz_localize(ET) + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC")
        for i in range(78):
            px = 100.0 + (3.0 if 30 <= i < 50 else 0.0) * (d == DAY) + 0.001 * i
            g.setdefault(t0 + pd.Timedelta(minutes=5 * i), {}).update({"AAA": (px, px + 0.05, px - 0.05, px, 1000.0)})
    return g


def test_engine_starts_at_the_clock_and_earlier_bars_are_warm_up_only(tmp_path):
    rid = run_rehearsal(_groups(), ["AAA"], day=DAY, rule="ma_5_20", delay_s=0, problems=False, audit=False, root=tmp_path, run_id="rehearsal_late", start_et="09:40")
    decs = [r["payload"] for r in read_log(tmp_path / rid / "events.jsonl") if r["record_type"] == "decision"]
    ets = sorted(pd.Timestamp(p["bar_time"]).tz_convert(ET).strftime("%H:%M") for p in decs)
    assert ets[0] == "09:40" and ets[-1] == "15:55" and len(ets) == 76          # 09:30 and 09:35 were warm-up: seen, never decided
    full = run_rehearsal(_groups(), ["AAA"], day=DAY, rule="ma_5_20", delay_s=0, problems=False, audit=False, root=tmp_path, run_id="rehearsal_full")
    n_full = sum(1 for r in read_log(tmp_path / full / "events.jsonl") if r["record_type"] == "decision")
    assert n_full == 78


def test_a_clock_after_the_last_bar_is_an_error(tmp_path):
    with pytest.raises(ValueError):
        run_rehearsal(_groups(), ["AAA"], day=DAY, rule="ma_5_20", delay_s=0, problems=False, audit=False, root=tmp_path, run_id="rehearsal_x", start_et="16:30")
