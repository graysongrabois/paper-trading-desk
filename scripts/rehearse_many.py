"""Rehearse the last N complete trading days, one after another, with the desk reviewing each day afterwards (MASTER_PLAN §10b).

Usage:  .venv/bin/python scripts/rehearse_many.py [--symbols A,B,C] [--days 10] [--rule ml_gbt_q10] [--max-sessions 12] [--max-usd 1.0]
        .venv/bin/python scripts/rehearse_many.py --scout [--universe A,B,C|path.json] [--picks 6] [--scout-asof 09:25] [--no-control] ...

Real past bars (read-only), the real dry-run pipeline, no planted problems, audit on, nothing sent anywhere. After each day the desk
runs once over that day's log in shadow mode (names and dates masked, the rehearsal default) under the per-day caps, then the
scoreboard is rebuilt. Days are numbered oldest first; the first half are PRACTICE days (tweak freely), the second half EXAM days
(look once, after tweaking stops). This is a mechanism check with 50-100 reviewed trades, not a verdict (EXPERIMENT_08).

--scout: instead of a fixed list, the Scout picks each day's names as of --scout-asof ET that morning (bars finished by then only;
on the free IEX feed most names have no pre-open bars, so 09:40 is the useful clock: every stock then has its real open and ten minutes
of volume; the engine then starts at that same clock, so the picker never saw a bar the engine trades;
MASTER_PLAN §3, §10c "same stocks every time"). The picked day runs as usual (desk on). Then the SAME day runs again on a control
sample of the eligible names the Scout did not pick (engine only, no desk sessions, so it costs nothing), and the two run ids are
recorded in logs/scout/pairs.jsonl for the Scout scoreboard (run_history/SCOUT_SCOREBOARD.md: picked vs unpicked, paired by day,
"not enough data" until 20 paired days). --no-control skips the second run.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.datafeed import feed as data_feed  # noqa: E402
from aise.live.rehearsal import group_bars, run_rehearsal  # noqa: E402
from aise.regime import RegimeBook  # noqa: E402

ET = "America/New_York"
PY = str(ROOT / ".venv" / "bin" / "python")
WARMUP_CAL_DAYS = 14          # calendar days of 5-minute bars before a rehearsed day (ML warm-up needs 400 bars)


def complete_days(groups: dict, n_symbols: int, min_bars: int = 70) -> list[pd.Timestamp]:
    days: dict = {}
    for t, bars in groups.items():
        d = t.tz_convert(ET).normalize()
        days.setdefault(d, set()).add(t)
    full = [d for d, ts in days.items() if len(ts) >= min_bars]
    return sorted(full)


def _iso(dt) -> str:
    """RFC 3339 in UTC for the data host, from a datetime or a pandas Timestamp in any zone (the rehearsal days are ET midnights)."""
    t = pd.Timestamp(dt)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_universe(arg):
    from aise.scout.scout import default_universe

    if not arg:
        return default_universe()
    p = Path(arg)
    if p.exists():
        js = json.loads(p.read_text())
        return sorted({str(s).upper() for s in (js.get("symbols") if isinstance(js, dict) else js)})
    return sorted({s.strip().upper() for s in arg.split(",") if s.strip()})


def run_desk(run_id: str, a) -> int:
    if getattr(a, "no_desk", False):
        print("desk skipped (--no-desk)", flush=True)
        return 0
    r = subprocess.run([PY, str(ROOT / "scripts" / "run_desk.py"), "--run", run_id, "--from-start", "--once",
                        "--max-sessions", str(a.max_sessions), "--max-usd", str(a.max_usd)], cwd=ROOT)
    print("desk exit code:", r.returncode, flush=True)
    return r.returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="GOOGL,NEE,ENPH,BEP,ETN,AAPL,MSFT,JPM")
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--rule", default="ml_gbt_q10")
    ap.add_argument("--max-sessions", type=int, default=12)
    ap.add_argument("--max-usd", type=float, default=1.0)
    ap.add_argument("--delay", type=float, default=0.02, help="seconds per bar (wall clock); the sim clock is what the engine sees")
    ap.add_argument("--scout", action="store_true", help="the Scout picks each day's names (see the module docstring)")
    ap.add_argument("--universe", default=None, help="with --scout: comma list or a JSON file; default frozen blue chips + hand-picked names")
    ap.add_argument("--picks", type=int, default=6, help="with --scout: names per day (clipped to 5-8)")
    ap.add_argument("--scout-asof", default="09:25", help="with --scout: ET clock the Scout runs at on each day")
    ap.add_argument("--no-control", action="store_true", help="with --scout: skip the control run (engine only) on the unpicked sample")
    ap.add_argument("--allow-bearish", action="store_true", help="with --scout: let names labelled bearish (down >2%% over 20 sessions) be picked (v2 default: excluded)")
    ap.add_argument("--no-desk", action="store_true", help="engine only, no analyst sessions: costs nothing (use it to score the Scout's picks against its control)")
    ap.add_argument("--engine-start", default=None, help="with --scout: ET clock of the engine's first live bar (default: the Scout's clock when that is at or after 09:30); e.g. 10:30 to skip the first hour")
    ap.add_argument("--weights", default=None, help="with --scout: override the rank weights, e.g. gap=0,relvol=0.2,sector=0.2,spread=0.2,trend=0.4 (recorded with every run)")
    ap.add_argument("--end-day", default=None, help="with --scout: last day to rehearse (YYYY-MM-DD); the --days sessions end there (default: the latest complete day)")
    ap.add_argument("--bearish-set", action="store_true", help="with --scout: also run the engine on a seeded sample of the names excluded as bearish (third set; tests the ban itself; free)")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    lookback = a.days * 2 + WARMUP_CAL_DAYS
    api = Alpaca()
    end_iso = _iso(now - timedelta(hours=1))
    if a.scout:
        return main_scout(a, api, now, lookback, end_iso)
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    raw = api.bars(syms, "5Min", _iso(now - timedelta(days=lookback)), end_iso, feed=data_feed())
    groups = group_bars(raw)
    days = complete_days(groups, len(syms))[-a.days:]
    if len(days) < a.days:
        print(f"only {len(days)} complete days available; rehearsing those", flush=True)
    try:
        book = RegimeBook.from_alpaca(api, syms, end=now, days=90)
    except Exception as e:  # noqa: BLE001
        print("market mood unavailable:", str(e)[:100], flush=True)
        book = None
    half = len(days) // 2
    done = []
    for i, day in enumerate(days, 1):
        kind = "PRACTICE" if i <= half else "EXAM"
        print(f"\n=== day {i}/{len(days)} {day.date()} ({kind}) ===", flush=True)
        run_id = run_rehearsal(groups, syms, day=day, rule=a.rule, delay_s=a.delay, problems=False, audit=True, regime_book=book)
        print("rehearsal finished:", run_id, flush=True)
        run_desk(run_id, a)
        done.append((i, kind, str(day.date()), run_id))
        subprocess.run([PY, str(ROOT / "scripts" / "desk_scoreboard.py")], cwd=ROOT)   # scores from Alpaca bars (no stored research bars on the server)
    print("\nDAYS RUN (number, kind, date, run id):", flush=True)
    for row in done:
        print("  ", *row, flush=True)
    print("scoreboard: run_history/DESK_SCOREBOARD.md", flush=True)
    return 0


def main_scout(a, api, now: datetime, lookback: int, end_iso: str) -> int:
    from aise.costs.schedule import CostSchedule
    from aise.desk.watch import DataOnly
    from aise.paths import RAW
    from aise.scout.scout import SCOUT_DIR, Scout, write_pair
    from aise.scout.sources import AlpacaSource

    universe = _parse_universe(a.universe)
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    kw = {}
    if a.weights:
        kw["weights"] = {k.strip(): float(v) for k, v in (x.split("=") for x in a.weights.split(","))}
        print("Scout rank weights:", kw["weights"], flush=True)
    scout = Scout(AlpacaSource(DataOnly(Alpaca(), 60)), schedule, n_picks=a.picks, allow_bearish=a.allow_bearish, **kw)
    hh, mm = (int(x) for x in a.scout_asof.split(":"))
    # the trading days come from the market fund's own bars (the picks differ by day, so no fixed list can define "complete")
    if a.end_day:                                                      # a window that ends earlier (a fresh sample of days)
        lookback += max(0, (now.date() - pd.Timestamp(a.end_day).date()).days)
    spy = group_bars(api.bars(["SPY"], "5Min", _iso(now - timedelta(days=lookback)), end_iso, feed=data_feed()))
    days = complete_days(spy, 1)
    if a.end_day:
        days = [d for d in days if d.tz_convert("America/New_York").date() <= pd.Timestamp(a.end_day).date()]
    days = days[-a.days:]
    if len(days) < a.days:
        print(f"only {len(days)} complete days available; rehearsing those", flush=True)
    batch = "scout_" + now.strftime("%Y%m%dT%H%M%SZ")
    half = len(days) // 2
    done = []
    for i, day in enumerate(days, 1):
        kind = "PRACTICE" if i <= half else "EXAM"
        asof = (day + pd.Timedelta(hours=hh, minutes=mm)).tz_convert("UTC")
        res = scout.run(asof, universe)
        res.write(SCOUT_DIR)
        picked, control = res.symbols(), ([] if a.no_control else res.control_symbols())
        print(f"\n=== day {i}/{len(days)} {day.date()} ({kind}) Scout as of {res.meta['asof_et']} ET: {len(picked)} picks ===", flush=True)
        for p in res.picks:
            print("  ", p["sentence"], flush=True)
        for n in res.notes:
            print("  note:", n, flush=True)
        if not picked:
            print("  no eligible names: day skipped", flush=True)
            continue
        start = a.engine_start or (a.scout_asof if (hh, mm) >= (9, 30) else None)     # the engine starts at the Scout's clock (or later), so no bar the Scout saw is traded
        bear = res.bearish_sample() if a.bearish_set else []
        raw = api.bars(sorted(set(picked) | set(control) | set(bear)), "5Min", _iso(day - pd.Timedelta(days=WARMUP_CAL_DAYS)), _iso(day + pd.Timedelta(hours=23)), feed=data_feed())
        groups_p = group_bars({s: raw.get(s, []) for s in picked})
        groups_c = group_bars({s: raw.get(s, []) for s in control}) if control else {}
        groups_b = group_bars({s: raw.get(s, []) for s in bear}) if bear else {}
        if bear and not any(t.tz_convert(ET).normalize() == day for t in groups_b):
            print("  no bars for the bearish set on this day: bearish run skipped", flush=True)
            bear, groups_b = [], {}
        if not any(t.tz_convert(ET).normalize() == day for t in groups_p):
            print("  no regular-hours bars for the picked names on this day: day skipped", flush=True)
            continue
        if control and not any(t.tz_convert(ET).normalize() == day for t in groups_c):
            print("  no bars for the control names on this day: control run skipped", flush=True)
            control, groups_c = [], {}
        try:
            book = RegimeBook.from_alpaca(api, picked + control + bear, end=now, days=90)
        except Exception as e:  # noqa: BLE001
            print("market mood unavailable:", str(e)[:100], flush=True)
            book = None
        run_p = run_rehearsal(groups_p, picked, day=day, rule=a.rule, delay_s=a.delay, problems=False, audit=True, regime_book=book, start_et=start)
        print("rehearsal (picked) finished:", run_p, flush=True)
        run_desk(run_p, a)
        run_c = None
        if control:
            run_c = run_rehearsal(groups_c, control, day=day, rule=a.rule, delay_s=a.delay, problems=False, audit=True, regime_book=book, start_et=start)
            print("rehearsal (control, engine only) finished:", run_c, flush=True)
        run_b = None
        if bear:
            run_b = run_rehearsal(groups_b, bear, day=day, rule=a.rule, delay_s=a.delay, problems=False, audit=True, regime_book=book, start_et=start)
            print("rehearsal (bearish set, engine only) finished:", run_b, ",".join(bear), flush=True)
        write_pair(res.day, batch=batch, rule=a.rule, scout_stamp=res.meta["stamp"], picked_run=run_p, control_run=run_c, picked=picked, control=control,
                   bearish_run=run_b, bearish=bear, engine_start_et=start)
        done.append((i, kind, str(day.date()), run_p, run_c or "-", ",".join(picked)))
        subprocess.run([PY, str(ROOT / "scripts" / "desk_scoreboard.py")], cwd=ROOT)
        subprocess.run([PY, str(ROOT / "scripts" / "scout_scoreboard.py")], cwd=ROOT)
    print("\nDAYS RUN (number, kind, date, picked run, control run, picks):", flush=True)
    for row in done:
        print("  ", *row, flush=True)
    print("scoreboards: run_history/DESK_SCOREBOARD.md and run_history/SCOUT_SCOREBOARD.md", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
