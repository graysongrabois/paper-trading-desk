"""As-it-was-known recorder (R16.11): a daily snapshot of what was available today.

Captures, for a symbol list: the latest IEX bars and quotes right now (with the
local receipt time), the day's SIP 5-minute bars ending ≥ 16 minutes ago, the
calendar row, and hashes everything. Each day's capture is its own snapshot dir
under data/raw/recorder/<date>/ so later revisions can be compared (R15.5).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from ..paths import RAW
from ..datafeed import feed as data_feed
from ..registry import Registry
from .store import finalize_snapshot, write_parquet


def record_day(alpaca, symbols: list[str], registry: Optional[Registry] = None, when: Optional[datetime] = None) -> Path:
    now = when or datetime.now(tz=timezone.utc)  # receipt clock, not a decision clock
    day = now.astimezone(timezone(timedelta(hours=-5))).date().isoformat() if False else now.date().isoformat()
    d = RAW / "recorder" / day
    d.mkdir(parents=True, exist_ok=True)
    received = now.isoformat().replace("+00:00", "Z")

    lb = alpaca.latest_bars(symbols, feed=data_feed())
    rows = [{"symbol": s, "received_at": received, **b} for s, b in lb.items()]
    write_parquet(pd.DataFrame(rows), d / f"latest_bars_{data_feed()}.parquet")

    lq = alpaca.latest_quotes(symbols, feed=data_feed())
    rows = [{"symbol": s, "received_at": received, **q} for s, q in lq.items()]
    write_parquet(pd.DataFrame(rows), d / f"latest_quotes_{data_feed()}.parquet")

    end = (now - timedelta(minutes=16)).isoformat().replace("+00:00", "Z")
    start = (now - timedelta(hours=8)).isoformat().replace("+00:00", "Z")
    bars = alpaca.bars(symbols, "5Min", start, end, adjustment="raw")
    rows = []
    for s, bs in bars.items():
        for b in bs:
            rows.append({"symbol": s, "received_at": received, **b})
    write_parquet(pd.DataFrame(rows), d / "bars_5min_sip.parquet")

    cal = alpaca.calendar(day, day)
    (d / "calendar.json").write_text(json.dumps(cal))
    (d / "clock.json").write_text(json.dumps({"received_at": received, **alpaca.clock()}))
    finalize_snapshot(d, name=f"recorder_{day}", vendor="alpaca iex latest + sip 5min (>=16 min old)",
                      params={"symbols": symbols, "received_at": received}, filters={}, rows=len(rows), registry=registry)
    return d
