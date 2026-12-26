"""The auditor recomputes every decision's market/stock mood from daily bars (aise.regime, frozen definition ret20_pm2pct_v1) and flags
a label that was changed or never matched. Same method as test_auditor.py: a clean log from the real engine, then one planted mistake."""
import json
from datetime import timedelta

import pandas as pd
import pytest

from aise import regime as RG
from aise.auditor import audit_run
from aise.eventlog import read_log

from test_auditor import CLOSE, DAY, build_run, first, make_bars_fn, rewrite, session_fn


def daily_rows(trend):
    """~45 trading days ending the day BEFORE the run: AAPL up 0.5%/day (bullish), MSFT down 0.5%/day (bearish), SPY flat (sideways)."""
    days = pd.bdate_range(end=pd.Timestamp(DAY) - pd.Timedelta(days=1), periods=45)
    out = {}
    for s, g in trend.items():
        out[s] = [{"t": f"{d.date()}T05:00:00Z", "o": 100 * (1 + g) ** i, "h": 100 * (1 + g) ** i, "l": 100 * (1 + g) ** i, "c": 100 * (1 + g) ** i}
                  for i, d in enumerate(days)]
    return out


TREND = {"AAPL": 0.005, "MSFT": -0.005, "SPY": 0.0}


def daily_fn(symbols, start, end):
    return {s: r for s, r in daily_rows(TREND).items() if s in symbols}


@pytest.fixture(scope="module")
def mooded(tmp_path_factory):
    root = tmp_path_factory.mktemp("mood")
    book = RG.RegimeBook(RG.closes_from_rows(daily_rows(TREND)))
    run_id, broker = build_run(root, regime_book=book)
    return root, run_id, broker


def audit(root, run_id, broker, **kw):
    args = dict(root=root, bars_fn=make_bars_fn(), daily_fn=daily_fn, broker=broker, session_fn=session_fn, registry_db=root / "none.sqlite",
                now=CLOSE + timedelta(hours=1), write=False)
    args.update(kw)
    return audit_run(run_id, **args)


def tampered(mooded, tmp_path, edit):
    """Copy the run, apply `edit(decision_record)` to every decision of AAPL, re-chain the log so the hash chain still verifies."""
    root, run_id, broker = mooded
    d = tmp_path / run_id
    d.mkdir()
    recs = list(read_log(root / run_id / "events.jsonl"))
    for r in recs:
        if r["record_type"] == "decision" and r["payload"]["symbol"] == "AAPL":
            edit(r["payload"]["context"]["regime"])
    rewrite(d / "events.jsonl", recs)
    (tmp_path / "console").mkdir()
    (tmp_path / "console" / "events.jsonl").write_text((root / "console" / "events.jsonl").read_text())
    return tmp_path, run_id, broker


def test_decisions_carry_the_expected_moods(mooded):
    root, run_id, _ = mooded
    moods = {(r["payload"]["symbol"]): r["payload"]["context"]["regime"] for r in read_log(root / run_id / "events.jsonl") if r["record_type"] == "decision"}
    assert moods["AAPL"]["stock"] == "bullish" and moods["MSFT"]["stock"] == "bearish" and moods["AAPL"]["market"] == "sideways"


def test_clean_run_moods_are_recomputed_and_match(mooded):
    res = audit(*mooded)
    assert res["verdict"] == "PASS"
    c = res["checks"]["mood_matches_recompute"]
    assert c["tested"] > 100 and c["failed"] == 0 and res["checks"]["mood_label_matches_own_return"]["failed"] == 0


def test_planted_mistake_mood_label_changed_but_return_left_alone_is_caught_as_inconsistent(mooded, tmp_path):
    res = audit(*tampered(mooded, tmp_path, lambda m: m.update(stock="bearish")))       # AAPL really was bullish (ret20 +10%)
    assert any(f["check"] == "mood_label_matches_own_return" and f["severity"] == "high" for f in res["findings"])
    assert res["verdict"] == "REVIEW"


def test_planted_mistake_mood_and_return_both_rewritten_is_caught_by_the_recompute(mooded, tmp_path):
    res = audit(*tampered(mooded, tmp_path, lambda m: m.update(stock="bearish", stock_ret20=-0.05)))   # self-consistent lie
    assert not any(f["check"] == "mood_label_matches_own_return" for f in res["findings"])
    assert any(f["check"] == "mood_matches_recompute" and f["severity"] == "medium" for f in res["findings"])


def test_planted_mistake_wrong_as_of_day_is_caught(mooded, tmp_path):
    res = audit(*tampered(mooded, tmp_path, lambda m: m.update(as_of="2026-10-01")))
    assert any(f["check"] == "mood_matches_recompute" for f in res["findings"])


def test_daily_bars_unavailable_is_reported_not_hidden(mooded):
    def boom(*a):
        raise RuntimeError("daily bars down")

    res = audit(*mooded, daily_fn=boom)
    assert any(f["check"] == "mood_matches_recompute" and "NOT verified" in f["message"] for f in res["findings"])


def test_run_without_moods_is_skipped_quietly(tmp_path):
    run_id, broker = build_run(tmp_path)
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] == "PASS" and "skipped" in res["checks"]["mood_label_matches_own_return"]
