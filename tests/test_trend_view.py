"""Trend labels for the console: bullish / sideways / bearish from completed sessions only, cached per day, failing soft."""
import pandas as pd

from aise.viewer.trendview import TrendView


class FakeSource:
    def __init__(self):
        self.calls = 0

    def daily(self, symbols, start_day, end_day):
        self.calls += 1
        days = pd.bdate_range(end="2026-11-07", periods=60)                      # includes "today" 2026-11-07: must be cut
        out = {}
        for s in symbols:
            drift = {"UP": 0.004, "DOWN": -0.004}.get(s, 0.0)
            c = [100.0 * (1 + drift) ** i * (1 + 0.002 * (-1) ** i) for i in range(len(days))]
            out[s] = pd.DataFrame({"date": days, "o": c, "h": c, "l": c, "c": c, "v": 1000.0})
        return out


def test_labels_use_completed_sessions_and_cache_per_day():
    src = FakeSource()
    tv = TrendView(source_factory=lambda: src, today_fn=lambda: "2026-11-06")   # a Friday: its own bar is in the feed and must be cut
    r = tv.labels(["UP", "DOWN", "FLAT", "bad ticker!!"])
    assert r["labels"]["UP"]["trend"] == "bullish" and r["labels"]["DOWN"]["trend"] == "bearish" and r["labels"]["FLAT"]["trend"] == "sideways"
    assert r["labels"]["UP"]["sessions"] == 59 and "BAD TICKER!!" not in r["labels"]      # today's bar cut; junk ignored
    tv.labels(["UP", "DOWN"])
    assert src.calls == 1                                                                   # cached


def test_a_data_failure_is_reported_not_raised():
    class Broken:
        def daily(self, *a):
            raise ConnectionError("no network")
    tv = TrendView(source_factory=Broken, today_fn=lambda: "2026-11-07")
    r = tv.labels(["AAPL"])
    assert "error" in r and r["labels"]["AAPL"] is None
