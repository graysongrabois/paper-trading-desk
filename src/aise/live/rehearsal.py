"""Rehearsal: replay real past bars through the REAL dry-run pipeline (engine, guard, breakers, DryExecutor) at a watchable pace.

Purpose: let the operator see the dashboard working before a live test. It is labelled REHEARSAL everywhere, sends nothing anywhere,
never touches the console state, heartbeat or broker, and writes an ordinary hash-chained log under logs/rehearsal_<stamp>/.
Planted problems (on by default, each logged as `rehearsal_planted_problem`): a stale quote that blocks one order, a bar that arrives
late (decided, never traded), and a phantom position that trips the integrity breaker at the end.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from ..clock import SimClock
from ..costs.schedule import CostSchedule
from ..datafeed import feed as data_feed
from ..engine import rules as R
from ..engine.breakers import BreakerLimits, Breakers
from ..engine.event_engine import EventEngine
from ..eventlog import EventLog
from ..paths import LOGS
from .guard import GuardLimits, OrderGuard
from .runner import DEADLINE_S, DryExecutor, bar_tuple, engine_positions, in_regular_hours

ET = "America/New_York"


def group_bars(bars: dict[str, list[dict]]) -> dict[pd.Timestamp, dict]:
    g: dict[pd.Timestamp, dict] = {}
    for s, rows in bars.items():
        for r in rows:
            t = pd.Timestamp(r["t"])
            if in_regular_hours(t):
                g.setdefault(t, {})[s] = bar_tuple(r)
    return g


def pick_day(groups: dict, n_symbols: int) -> pd.Timestamp:
    """Latest ET date that has a nearly complete session (>= 70 distinct bars)."""
    days = {}
    for t in groups:
        days.setdefault(t.tz_convert(ET).date(), set()).add(t)
    full = sorted(d for d, ts in days.items() if len(ts) >= 70)
    if not full:
        raise RuntimeError("no complete past session in the fetched bars")
    return pd.Timestamp(full[-1])


def run_rehearsal(groups: dict[pd.Timestamp, dict], symbols: list[str], *, day: pd.Timestamp, rule: str = "ma_5_20", delay_s: float = 4.0,
                  problems: bool = True, audit: bool = False, root: Path = LOGS, run_id: Optional[str] = None, qty: float = 1.0,
                  rule_obj: Optional[R.Rule] = None, regime_book=None, start_et: Optional[str] = None) -> str:
    """`start_et` ("HH:MM"): the engine's first live bar of the day is the one that OPENS at or after this ET clock; the day's earlier bars are
    warm-up only (features, no actions). Used with a Scout that picks the names at that clock, so no bar the picker saw is traded (2026-11-08)."""
    run_id = run_id or "rehearsal_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    times = sorted(groups)
    live_ts = [t for t in times if t.tz_convert(ET).date() == day.date()]
    if start_et:
        hh, mm = (int(x) for x in start_et.split(":"))
        live_ts = [t for t in live_ts if (t.tz_convert(ET).hour, t.tz_convert(ET).minute) >= (hh, mm)]
        if not live_ts:
            raise ValueError(f"no bars on {day.date()} at or after {start_et} ET")
    warm_ts = [t for t in times if t < live_ts[0]]
    clock = SimClock(max(warm_ts[-1], live_ts[0] - pd.Timedelta(hours=1)).to_pydatetime() if warm_ts else (live_ts[0] - pd.Timedelta(hours=1)).to_pydatetime())
    log = EventLog(run_id, clock, root=root, fsync=False)
    br = Breakers(BreakerLimits(), clock)
    state = {"stale_next": False}
    px: dict[str, float] = {}

    def quote(s):
        age = timedelta(minutes=5) if state["stale_next"] else timedelta(seconds=1)
        return px[s] - 0.01, px[s] + 0.01, clock.now() - age

    ex = DryExecutor(br, log, qty, quote_fn=quote)
    ex.retry_wait_s = 0.0      # a rehearsal replays the past: do not really wait between looks at a bad quote
    br.on_trip = ex.on_trip
    guard = OrderGuard(log, clock, GuardLimits(), declared_qty=qty, watchlist=lambda: symbols, console_status=lambda: "RUNNING", book=ex.book,
                       broker=None, on_violation=lambda n, d: br.trip(n, "every critical check passes", d))
    ex.guard = guard
    eng = EventEngine(rule_obj or R.by_id(rule), track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, breakers=br, executor=ex, live=True)
    rule = rule_obj.rule_id if rule_obj else rule
    if regime_book is not None:
        eng.context_fn = regime_book.context     # market mood on every decision, as in the live runner
    saved = (eng.log, eng.executor, eng.breakers, eng.on_decision)
    eng.log = eng.executor = eng.breakers = eng.on_decision = None
    for t in warm_ts:
        clock.advance_to(max(clock.now(), (t + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()))
        eng.process_bar(t + pd.Timedelta(minutes=5, seconds=30), t, groups[t])
    eng.log, eng.executor, eng.breakers, eng.on_decision = saved
    clock.advance_to(max(clock.now(), live_ts[0].to_pydatetime()))      # with start_et the warm-up ends 30 s after the first live bar opens
    log.write("run", {"mode": "rehearsal", "track": "sandbox", "tag": "SANDBOX", "declaration_hash": "",
                      "config": {"rule": rule, "qty": qty, "dry_run": True, "feed": data_feed(), "deadline_s": DEADLINE_S, "limits": BreakerLimits().__dict__, "guard": GuardLimits().__dict__, "rehearsal_day": str(day.date()), "planted_problems": problems}})
    log.write("health", {"stage": "runner_started", "status": "STOPPED", "dry_run": True, "message": "rehearsal: real past bars, nothing is live"})
    log.write("health", {"stage": "operator_state", "status": "RUNNING", "watchlist": symbols})
    late_at, stale_at, halt_at = (len(live_ts) // 3, len(live_ts) // 5, len(live_ts) - 2) if problems else (-1, -1, -1)
    for i, t in enumerate(live_ts):
        avail = t + pd.Timedelta(minutes=5, seconds=30)
        clock.advance_to(max(clock.now(), (avail + pd.Timedelta(seconds=2)).to_pydatetime()))
        for s, bar in groups[t].items():
            px[s] = bar[3]
        late = i == late_at
        if late:
            clock.advance_to((avail + pd.Timedelta(seconds=DEADLINE_S + 50)).to_pydatetime())
            log.write("health", {"stage": "rehearsal_planted_problem", "what": "this bar reaches the runner 200 s late: it must be decided and logged but never traded"})
        state["stale_next"] = problems and i >= stale_at and not state.get("stale_done")
        if state["stale_next"]:
            log.write("health", {"stage": "rehearsal_planted_problem", "what": "the next order sees a 5-minute-old quote and must be skipped"})
        eng.orders_enabled = not late
        n_before = guard.stats["pre_block"]
        eng.process_bar(avail, t, groups[t])
        eng.orders_enabled = True
        if state["stale_next"] and (guard.stats["pre_block"] > n_before or i > stale_at + 30):
            state["stale_done"], state["stale_next"] = True, False
        log.write("health", {"stage": "bar_processed", "bar_time": str(t), "symbols": len(groups[t]), "latency_ms": 12.0, "deadline_missed": bool(late), "halted": br.state.halted})
        guard.reconcile(engine_positions(eng), context="after_bars")
        if i == halt_at and problems:
            log.write("health", {"stage": "rehearsal_planted_problem", "what": "a phantom position the books know nothing about: the integrity breaker must halt everything"})
            guard.reconcile({**engine_positions(eng), "PHANTOM": 1}, context="planted")
        if br.state.halted:
            log.write("health", {"stage": "halted", "reason": f"breaker:{br.state.halt_reason}"})
            break
        if delay_s:
            time.sleep(delay_s)
    log.write("operator", {"command": "rehearsal finished", "who": "rehearsal", "result": "ok"})
    log.close()
    if audit:   # the independent auditor re-fetches the real bars (network), so tests leave this off
        try:
            from ..auditor import audit_run

            audit_run(run_id, root=root, use_broker=False)
        except Exception as e:  # noqa: BLE001
            print("audit could not run:", str(e)[:120])
        from ..runexport import export_run

        print("run history:", export_run(run_id, root=root))
    return run_id
