"""T16: outcomes for every decision incl. HOLDs are written after the fact with available_at = horizon end;
the diagnostics pack reads them."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.data.calendar import TradingCalendar
from aise.data.loader import ResearchLoader
from aise.data.store import snapshot_dir
from aise.engine import rules as R
from aise.engine.event_engine import EventEngine, ReplayFeed
from aise.engine.outcomes import outcomes_table, write_outcomes
from aise.eventlog import EventLog, read_log, verify_chain
from aise.stats.diagnostics import pack

HAVE = (snapshot_dir("calendar") / "calendar.parquet").exists()
pytestmark = pytest.mark.skipif(not HAVE, reason="run scripts/ingest_m1.py daily first")


def test_outcomes_for_every_decision_and_pack(tmp_path):
    ld = ResearchLoader(TradingCalendar())
    panel = {"AAPL": ld.bars("AAPL", "daily", start="2023-01-01", end="2023-06-30", split_adjusted=True)}
    clock = SimClock(datetime(2022, 12, 31, tzinfo=timezone.utc))
    log = EventLog("r", clock, root=tmp_path, code_hash_value="x", fsync=False)
    eng = EventEngine(R.ma_cross(5, 20), track="daily", schedule=CostSchedule.flat(3.0), clock=clock, log=log)
    eng.run_replay(ReplayFeed(panel))
    log.close()
    n = write_outcomes("r", panel, CostSchedule.flat(3.0), "daily", root=tmp_path)
    assert n > 0
    verify_chain(tmp_path / "r" / "events.jsonl")
    recs = list(read_log(tmp_path / "r" / "events.jsonl"))
    dec_ids = {r["record_id"] for r in recs if r["record_type"] == "decision"}
    outs = [r for r in recs if r["record_type"] == "outcome"]
    covered = {r["payload"]["decision_id"] for r in outs}
    # every decision with at least 21 later bars has outcomes at all three horizons, HOLDs included
    assert len(covered) >= len(dec_ids) - 21
    holds = [r for r in outs if r["payload"]["action"] == "HOLD"]
    assert holds, "HOLD decisions must get outcomes too (R16.3)"
    for r in outs:
        assert r["available_at"] <= r["committed_at"]
        assert r["available_at"] > r["event_time"]  # knowable only after the decision bar
    t = outcomes_table("r", tmp_path)
    assert set(t["h"]) == {1, 5, 20}
    p = pack("r", tmp_path, daily_net=eng.daily_net(1))
    assert p["holds_vs_trades"] and "cost_waterfall" in p
