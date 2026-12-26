"""One switch (AISE_FEED, default iex) for the live-side market-data feed. With the setting at iex, behavior is exactly what it was."""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from aise import auditor, datafeed
from aise.paths import ROOT


def test_default_is_iex_and_env_switches_it(monkeypatch):
    monkeypatch.delenv("AISE_FEED", raising=False)
    assert datafeed.feed() == "iex"
    monkeypatch.setenv("AISE_FEED", " SIP ")
    assert datafeed.feed() == "sip"
    monkeypatch.setenv("AISE_FEED", "")
    assert datafeed.feed() == "iex"


def test_unknown_feed_is_refused_not_silently_replaced(monkeypatch):
    monkeypatch.setenv("AISE_FEED", "otc")
    with pytest.raises(ValueError):
        datafeed.feed()


def test_no_hard_coded_iex_feed_is_left_in_code():
    """The 10 places the hand-off listed are gone; a new `feed="iex"` literal would silently ignore the setting."""
    hits = []
    for base in ("src", "scripts"):
        for p in (ROOT / base).rglob("*.py"):
            for n, line in enumerate(p.read_text().splitlines(), 1):
                if re.search(r'feed\s*=\s*"iex"', line) or re.search(r'feed:\s*str\s*=\s*"iex"', line):
                    hits.append(f"{p.relative_to(ROOT)}:{n}")
    # only the auditor's explicit fallback for OLD runs (no feed recorded = IEX era) may name it
    assert len(hits) == 2 and all(h.startswith("src/aise/auditor.py:") for h in hits), hits


class Spy:
    def __init__(self):
        self.feeds = []

    def latest_quotes(self, symbols, feed=None):
        self.feeds.append(feed)
        return {s: {"bp": 99.99, "ap": 100.01, "t": "2026-11-05T15:00:00Z"} for s in symbols}

    def bars(self, symbols, tf, start, end, feed=None, adjustment=None):
        self.feeds.append(feed)
        return {}


@pytest.mark.parametrize("setting,expected", [(None, "iex"), ("sip", "sip")])
def test_live_call_sites_follow_the_setting(monkeypatch, setting, expected):
    from aise.live import watch
    from aise.regime import RegimeBook

    if setting:
        monkeypatch.setenv("AISE_FEED", setting)
    else:
        monkeypatch.delenv("AISE_FEED", raising=False)
    spy = Spy()
    watch.check_watchlist(["AAPL"], alpaca=spy)
    RegimeBook.from_alpaca(spy, ["AAPL"])
    assert spy.feeds == [expected, expected]


def test_alpaca_client_passes_the_feed_to_the_data_api(monkeypatch):
    from aise.alpaca import Alpaca

    seen = []
    a = Alpaca.__new__(Alpaca)
    a._get = lambda url, params=None: seen.append(params["feed"]) or {"quotes": {}, "bars": {}}
    monkeypatch.setenv("AISE_FEED", "sip")
    a.latest_quotes(["AAPL"])
    a.latest_bars(["AAPL"])
    a.latest_quotes(["AAPL"], feed="iex")           # an explicit choice still wins
    assert seen == ["sip", "sip", "iex"]


def test_auditor_refetches_with_the_feed_the_run_recorded_and_old_runs_are_iex(monkeypatch):
    got = []
    monkeypatch.setattr(auditor, "_default_daily", lambda s, a, b, feed="iex": got.append(feed) or {})
    for cfg_feed, want in ((None, "iex"), ("sip", "sip")):
        monkeypatch.setenv("AISE_FEED", "sip")      # today's environment must not change how an OLD run is audited
        a = SimpleNamespace(cfg={"feed": cfg_feed} if cfg_feed else {}, decisions=[], rep=SimpleNamespace(skip=lambda *x, **k: None), stats={})
        # one decision carrying a mood is enough to reach the fetch
        import pandas as pd
        d = SimpleNamespace(p={"symbol": "AAPL", "bar_time": "2026-11-05T15:00:00+00:00",
                               "context": {"regime": {"definition": "ret20_pm2pct_v1", "stock": "bullish", "market": "sideways", "stock_ret20": 0.05,
                                                      "market_ret20": 0.0, "as_of": "2026-11-04"}}}, seq=1)
        a.decisions = [d]
        a.rep = auditor.Report()
        auditor.Audit.check_moods(a, None)
        assert got[-1] == want
