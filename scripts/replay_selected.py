"""M5: replay selected trades through the event-clock engine with full tier-2 logging (decisions incl.
HOLD, predictions, executions, outcomes) so the viewer can show "why this decision was made".

Usage: python scripts/replay_selected.py [rule_id] [track] [symbols] [start] [end]
Example: python scripts/replay_selected.py ma_5_20 daily AAPL,MSFT,JPM 2023-01-01 2023-12-31
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.clock import SimClock  # noqa: E402
from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data.calendar import TradingCalendar  # noqa: E402
from aise.data.loader import ResearchLoader  # noqa: E402
from aise.engine.event_engine import EventEngine, ReplayFeed  # noqa: E402
from aise.engine.outcomes import write_outcomes  # noqa: E402
from aise.engine.rules import by_id  # noqa: E402
from aise.engine.vectorized import simulate_portfolio  # noqa: E402
from aise.eventlog import EventLog, verify_chain  # noqa: E402
from aise.hashing import code_hash  # noqa: E402
from aise.paths import LOGS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402


def main(rule_id="ma_5_20", track="daily", symbols="AAPL,MSFT,JPM", start="2023-01-01", end="2023-12-31"):
    cal = TradingCalendar()
    ld = ResearchLoader(cal)
    syms = symbols.split(",")
    panel = {s: ld.bars(s, track, start=start, end=end, split_adjusted=(track == "daily")) for s in syms}
    panel = {s: df for s, df in panel.items() if len(df)}
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    run_id = f"replay_{rule_id}_{track}_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    clock = SimClock(datetime(2015, 1, 1, tzinfo=timezone.utc))
    reg = Registry()
    log = EventLog(run_id, clock, root=LOGS, code_hash_value=code_hash())
    reg.add_run(run_id, mode="replay", track=track, tag="exploratory", code_hash=log.code_hash,
                config={"rule": rule_id, "symbols": syms, "window": [start, end], "schedule": schedule.name},
                declaration_hash=reg.declaration_hash("EXPERIMENT_01.md"), note="tier-2 replay for the viewer; exploratory (counts as a look at this slice)")
    reg.ledger_add("build-session", f"replay {rule_id} on {syms}", periods=f"{start}..{end}", symbols=symbols, slices="decision-level view", counts_as_trial=False)
    log.write("run", {"mode": "replay", "track": track, "config": {"rule": rule_id, "symbols": syms}, "declaration_hash": reg.declaration_hash("EXPERIMENT_01.md"), "tag": "exploratory"})
    eng = EventEngine(by_id(rule_id), track=track, schedule=schedule, clock=clock, log=log)
    eng.run_replay(ReplayFeed(panel))
    log.close()
    n_out = write_outcomes(run_id, panel, schedule, track, root=LOGS, code_hash_value=log.code_hash)
    n = verify_chain(LOGS / run_id / "events.jsonl")
    vec = simulate_portfolio(panel, by_id(rule_id), track=track, schedule=schedule, n_slots=len(panel))
    ev = eng.daily_net(len(panel)).reindex(vec.daily_net.index).fillna(0.0)
    gap = float((ev - vec.daily_net).abs().max())
    print(f"{run_id}: {eng.decisions} decisions, {len(eng.trades)} trades, {n_out} outcomes, {n} records verified; parity gap {gap:.2e}")


if __name__ == "__main__":
    main(*sys.argv[1:])
