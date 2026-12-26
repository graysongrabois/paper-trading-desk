"""Market mood in the live path: stored with every decision, carried to closed trades, narrated, exported, ledgered; never changes a decision."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from aise import regime as RG  # noqa: E402
from aise import regime_report as RR  # noqa: E402
from aise import runexport  # noqa: E402
from aise.eventlog import read_log  # noqa: E402
from aise.live.rehearsal import run_rehearsal  # noqa: E402
from aise.viewer import narrate, smallville  # noqa: E402

ET = "America/New_York"
DAY = pd.Timestamp("2026-03-10")


def _groups():
    """Two stocks over 4 days of 5-minute bars: price steps up then down inside the last day so the MA rule buys and sells."""
    g = {}
    for k, d in enumerate(pd.bdate_range(DAY - pd.offsets.BDay(3), DAY)):
        t0 = (pd.Timestamp(d.date()).tz_localize(ET) + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC")
        for i in range(78):
            px = 100.0 + (3.0 if 30 <= i < 50 else 0.0) * (d == DAY) + 0.001 * i
            g.setdefault(t0 + pd.Timedelta(minutes=5 * i), {}).update({s: (px, px + 0.05, px - 0.05, px, 1000.0) for s in ("AAA", "BBB")})
    return g


def _book():
    closes = pd.Series(np.linspace(100, 90, 60), index=pd.bdate_range(DAY - pd.offsets.BDay(70), periods=60))   # falling: bearish
    up = pd.Series(np.linspace(100, 120, 60), index=closes.index)                                               # rising: bullish
    return RG.RegimeBook({"AAA": up, "BBB": closes, "SPY": closes})


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("mood_logs")
    rid = run_rehearsal(_groups(), ["AAA", "BBB"], day=DAY, rule="ma_5_20", delay_s=0, problems=False, audit=False, root=root, run_id="rehearsal_mood", regime_book=_book())
    return root, rid


def test_every_decision_carries_a_consistent_mood(run):
    root, rid = run
    decs = [r["payload"] for r in read_log(root / rid / "events.jsonl") if r["record_type"] == "decision"]
    assert decs
    for p in decs:
        g = p["context"]["regime"]
        assert g["definition"] == RG.DEFINITION_ID and RG.check_consistent(g)
        assert g["market"] == "bearish"
        assert g["stock"] == ("bullish" if p["symbol"] == "AAA" else "bearish")
        assert pd.Timestamp(g["as_of"]) < pd.Timestamp(p["bar_time"]).tz_convert(ET).tz_localize(None).normalize()   # yesterday or earlier, never today


def test_mood_does_not_change_any_decision(run, tmp_path):
    root, rid = run
    rid2 = run_rehearsal(_groups(), ["AAA", "BBB"], day=DAY, rule="ma_5_20", delay_s=0, problems=False, audit=False, root=tmp_path, run_id="rehearsal_nomood")
    sig = lambda r, root_: [(p["payload"]["symbol"], p["payload"]["bar_time"], p["payload"]["signal"], p["payload"]["action"])  # noqa: E731
                            for p in read_log(root_ / r / "events.jsonl") if p["record_type"] == "decision"]
    assert sig(rid, root) == sig(rid2, tmp_path)


def test_narration_smallville_event_and_trade_carry_the_mood(run):
    root, rid = run
    p = next(r["payload"] for r in read_log(root / rid / "events.jsonl") if r["record_type"] == "decision" and r["payload"]["symbol"] == "AAA")
    text, _ = narrate.decision_text(p)
    assert "mood: market bearish, AAA bullish" in text
    assert narrate.mood_phrase({"symbol": "X"}) == ""
    snap = smallville.snapshot(rid, root)
    assert all(e["regime"]["market"] == "bearish" for e in snap["events"] if e["kind"] == "decision")
    trades = [e for e in snap["events"] if e["kind"] == "trade"]
    assert trades and all(t["regime"] and t["regime"]["market"] == "bearish" for t in trades)


def test_export_ledger_is_idempotent_and_report_has_the_guards(run, tmp_path):
    root, rid = run
    doc = runexport.build(rid, root)
    assert doc["learned"]["by_market_mood"]["bearish"]["trades"] == len(doc["trades"]) > 0
    led = tmp_path / "ledger.jsonl"
    n1 = RR.update_ledger(doc, led)
    n2 = RR.update_ledger(doc, led)
    rows = [json.loads(l) for l in led.read_text().splitlines()]
    assert n1 == n2 == len(rows) == len(doc["trades"]) and all(r["mood_consistent"] for r in rows)
    out = RR.write_report(led, tmp_path / "REPORT.md", backtest={"n_cells": 0, "expected_false_hits_at_5pct": 0, "cells_p_below_0.05": 0, "candidates": [],
                                                                "market_by_mood": {m: {"mean_bp": None, "days": 0} for m in RR.MOODS}, "cells": []}, write_json=False)
    txt = out.read_text()
    low = txt.lower()
    assert "too few (<30), ignore" in txt, txt           # a handful of trades is never presented as a finding
    assert "description, not evidence" in low and "declaration" in low and "counts toward k" in low


def test_unknown_mood_is_none_not_a_crash_in_the_engine():
    class Boom:
        def context(self, *a):
            raise RuntimeError("daily bars unreachable")
    from datetime import datetime, timezone
    from aise.clock import SimClock
    from aise.costs.schedule import CostSchedule
    from aise.engine import rules as R
    from aise.engine.event_engine import EventEngine
    clock = SimClock(datetime(2026, 3, 10, 15, tzinfo=timezone.utc))
    eng = EventEngine(R.by_id("ma_5_20"), track="5min", schedule=CostSchedule.flat(3.0), clock=clock)
    eng.context_fn = Boom().context
    assert "error" in eng._extra_context("AAA", pd.Timestamp("2026-03-10 15:00", tz="UTC"))
