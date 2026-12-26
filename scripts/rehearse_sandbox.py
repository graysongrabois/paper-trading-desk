"""Watchable rehearsal of the dry-run sandbox, using real past IEX bars (read-only data calls). Nothing is sent anywhere.

    .venv/bin/python scripts/rehearse_sandbox.py [--symbols AAPL,MSFT,JPM] [--rule ma_5_20] [--delay 4] [--clean]

Open the cockpit (./scripts/start_cockpit.sh) while it runs. --delay is seconds per 5-minute bar (78 bars in a day). --clean = no planted problems.
"""
import argparse
from datetime import datetime, timedelta, timezone

from aise.alpaca import Alpaca
from aise.live.rehearsal import group_bars, pick_day, run_rehearsal
from aise.datafeed import feed as data_feed
from aise.regime import RegimeBook

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", default="AAPL,MSFT,JPM")
ap.add_argument("--rule", default="ma_5_20")
ap.add_argument("--delay", type=float, default=4.0)
ap.add_argument("--clean", action="store_true")
a = ap.parse_args()
syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
now = datetime.now(timezone.utc)
raw = Alpaca().bars(syms, "5Min", (now - timedelta(days=14 if a.rule.startswith(("ml_", "ens_")) else 9)).isoformat().replace("+00:00", "Z"), (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"), feed=data_feed())
groups = group_bars(raw)
day = pick_day(groups, len(syms))
try:
    book = RegimeBook.from_alpaca(Alpaca(), syms, end=now, days=90)    # market mood for each decision (only closes before the decision day are used)
except Exception as e:  # noqa: BLE001
    print("market mood unavailable for this rehearsal:", str(e)[:100])
    book = None
print(f"rehearsing {day.date()} with {syms}, {a.delay}s per bar. Open the cockpit (./scripts/start_cockpit.sh) and pick the newest 'rehearsal_' run.", flush=True)
print("finished:", run_rehearsal(groups, syms, day=day, rule=a.rule, delay_s=a.delay, problems=not a.clean, audit=True, regime_book=book))
