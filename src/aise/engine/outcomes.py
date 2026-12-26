"""Outcomes for every decision point, including HOLDs (R16.3, R8.5).

After a replay or live run, read the run's decision records, look up the bars that followed,
and write one `outcome` record per decision per declared horizon: forward gross and net move
of a hypothetical entry at the next open (net of the modeled round-trip cost), plus the
buy-and-hold move over the same window. `available_at` is the horizon's end bar finalization
time, so no outcome is ever knowable before it happened.
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from ..clock import SimClock
from ..costs.schedule import CostSchedule
from ..eventlog import EventLog, read_log

HORIZONS = (1, 5, 20)


def write_outcomes(run_id: str, panel: dict[str, pd.DataFrame], schedule: CostSchedule, track: str, *, root, horizons=HORIZONS,
                   code_hash_value: str | None = None) -> int:
    """Append outcome records to logs/<run_id>/events.jsonl. Returns the number written."""
    path = root / run_id / "events.jsonl"
    decisions = [r for r in read_log(path) if r["record_type"] == "decision"]
    if not decisions:
        return 0
    # index bars per symbol by bar time
    idx = {s: df.reset_index(drop=True) for s, df in panel.items()}
    pos = {s: {pd.Timestamp(t): i for i, t in enumerate(df["t"])} for s, df in idx.items()}
    last_committed = max(pd.Timestamp(r["committed_at"]) for r in decisions)
    clock = SimClock(last_committed.to_pydatetime())
    log = EventLog(run_id, clock, root=root, code_hash_value=code_hash_value or decisions[-1]["code_hash"], fsync=False)
    n = 0
    pending = []
    for d in decisions:
        s = d["payload"]["symbol"]
        if s not in idx:
            continue
        df = idx[s]
        i = pos[s].get(pd.Timestamp(d["payload"]["bar_time"]))
        if i is None or i + 1 >= len(df):
            continue
        entry = float(df["o"].iloc[i + 1])
        cost_bp = float(schedule.per_bar_bp(np.array([entry]), pd.DatetimeIndex([df["t"].iloc[i + 1]]), track)[0])
        for h in horizons:
            j = i + 1 + h
            if j >= len(df):
                continue
            exit_px = float(df["o"].iloc[j])
            gross_bp = (exit_px / entry - 1) * 1e4
            avail = pd.Timestamp(df["available_at"].iloc[j]) if "available_at" in df.columns else pd.Timestamp(df["t"].iloc[j]) + timedelta(minutes=5)
            pending.append((avail, d, s, h, gross_bp, gross_bp - 2 * cost_bp, exit_px, entry))
    # outcomes are committed in order of when they became knowable
    for avail, d, s, h, gross_bp, net_bp, exit_px, entry in sorted(pending, key=lambda x: x[0]):
        if avail.to_pydatetime() > clock.now():
            clock.advance_to(avail.to_pydatetime())
        log.write("outcome", {"decision_id": d["record_id"], "symbol": s, "horizon_bars": h, "gross_bp": gross_bp, "net_bp": net_bp,
                              "baseline_bp": gross_bp, "entry_px": entry, "exit_px": exit_px, "action": d["payload"]["action"],
                              "signal": d["payload"]["signal"], "realized_at": str(avail)},
                  event_time=pd.Timestamp(d["payload"]["bar_time"]).to_pydatetime(), available_at=avail.to_pydatetime())
        n += 1
    log.close()
    return n


def outcomes_table(run_id: str, root) -> pd.DataFrame:
    rows = []
    for r in read_log(root / run_id / "events.jsonl"):
        if r["record_type"] == "outcome":
            p = r["payload"]
            rows.append({"decision_id": p["decision_id"], "symbol": p["symbol"], "h": p["horizon_bars"], "gross_bp": p["gross_bp"], "net_bp": p["net_bp"],
                         "action": p["action"], "signal": p["signal"], "available_at": r["available_at"]})
    return pd.DataFrame(rows)
