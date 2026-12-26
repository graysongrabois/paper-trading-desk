"""Overnight carry through the runner's REAL main loop (dry run, two "days"): the engine, guard, breakers, console files and event log run for
real; a fake Alpaca feeds bars and a controllable clock. Pins what the unit tests cannot:
  day 1  mode ASK + the owner's Approve: the stock is NOT sold at the close, its stop is placed first, the ledger is written, and Stop after
         the close keeps it (the runner exits without flattening);
  day 2  a new runner adopts it from the ledger (held again, on the list), and the rule's first exit sells it with the stop released first.
Also: with the console mode OFF (the default) the same day is today's behaviour exactly, and a halt sells a carried name and clears the ledger."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from aise.live import carry as CY
from aise.live import console as C
from aise.live import runner as R

LAG = 5
UP = [100.0] * 3 + [100.0 + 2 * i for i in range(1, 30)]          # flat, then a steady rise: the 5/20 rule goes long and stays long
DOWN = [100.0] * 25 + [100.0 - 2 * i for i in range(1, 15)]       # day 2: the rule wants out once the fall starts


class Stop(Exception):
    pass


class World:
    def __init__(self, tmp_path, plan, cycles, path):
        self.tmp, self.plan, self.cycles, self.path = tmp_path, plan, cycles, path
        self.k, self.released = 0, 0
        self.t0 = pd.Timestamp.now(tz="UTC").floor("5min") - pd.Timedelta(hours=3)
        self.px = path[0]
        self.close_in = timedelta(hours=3)          # wall time to the session close (the test moves it)
        self.open = True

    def bar(self, i):
        t = self.t0 + pd.Timedelta(minutes=5 * i)
        p = self.path[min(i, len(self.path)) - 1]
        return {"t": t.isoformat(), "o": p, "h": p + 0.05, "l": p - 0.05, "c": p, "v": 10000.0}

    def bars(self, symbols, tf, start, end, feed=None):
        s0, e0 = pd.Timestamp(start), pd.Timestamp(end)
        if e0 - s0 > pd.Timedelta(hours=1):
            hist = [{"t": (self.t0 - pd.Timedelta(minutes=5 * j)).isoformat(), "o": 100.0, "h": 100.05, "l": 99.95, "c": 100.0, "v": 10000.0} for j in range(40, 0, -1)]
            return {s: list(hist) for s in symbols}
        return {s: [self.bar(i) for i in range(1, self.released + 1)] for s in symbols}

    def clock(self):
        now = datetime.now(tz=timezone.utc)
        return {"is_open": self.open, "next_close": (now + self.close_in).isoformat(), "next_open": (now + timedelta(hours=17)).isoformat()}

    def sleep(self, s):
        self.plan(self)
        self.k += 1
        if self.k > self.cycles:
            raise Stop()
        if C.read_state().get("status") in ("RUNNING", "PAUSED") and self.open:
            self.released += 1
            self.px = self.bar(self.released)["c"]

    def events(self, run):
        return [json.loads(x) for x in (run / "events.jsonl").read_text().splitlines()]


def setup(tmp_path, monkeypatch):
    cdir = tmp_path / "console"
    for name, val in (("CONSOLE_DIR", cdir), ("STATE_FILE", cdir / "state.json"), ("HEARTBEAT_FILE", cdir / "heartbeat.json"), ("LOGS", tmp_path)):
        monkeypatch.setattr(C, name, val)
    for name, val in (("CONSOLE_DIR", cdir), ("LEDGER", cdir / "carry.json"), ("LEDGER_DRY", cdir / "carry_dry.json"), ("PLANS_DIR", cdir)):
        monkeypatch.setattr(CY, name, val)
    monkeypatch.setattr(R, "LOGS", tmp_path)


def go(tmp_path, monkeypatch, plan, *, path=UP, cycles=40, args=("--allow-carry",)):
    w = World(tmp_path, plan, cycles, path)
    now = lambda: datetime.now(tz=timezone.utc)      # noqa: E731
    fake_a = NS(creds=None, clock=w.clock, bars=w.bars, latest_quotes=lambda *a, **k: {})
    monkeypatch.setattr(R, "Alpaca", lambda: fake_a)
    monkeypatch.setattr(R, "assert_paper", lambda c: None)
    monkeypatch.setattr(R, "Registry", lambda: NS(add_run=lambda *a, **k: None, declaration_hash=lambda n: "d"))
    monkeypatch.setattr(R, "PaperBroker", lambda *a, **k: NS(quote_full=lambda s: (w.px - 0.01, w.px + 0.01, now())))
    monkeypatch.setattr(R, "in_regular_hours", lambda t: True)
    monkeypatch.setattr(R, "is_late", lambda *a, **k: False)
    monkeypatch.setattr(R, "auto_audit", lambda *a, **k: None)
    monkeypatch.setattr(R.time, "sleep", w.sleep)
    import aise.regime as RG

    monkeypatch.setattr(RG, "LiveRegime", lambda a: NS(ensure=lambda syms: False, context=lambda s, t: {}, last_error=None))
    before = {p.name for p in tmp_path.iterdir()}
    try:
        R.main(["--rule", "ma_5_20", "--dry-run", "--poll", "0.01", "--finalize-lag", str(LAG), *args])
        w.ended = "returned"
    except Stop:
        w.ended = "cycles"
    w.run = next(tmp_path / n for n in sorted({p.name for p in tmp_path.iterdir()} - before) if n.startswith("sandbox_dry_"))
    return w


def console(cmd, params=None):
    c = C.Console(who="owner")
    try:
        return c.command(cmd, params)
    finally:
        c.log.close()


def stages(w, stage):
    return [e["payload"] for e in w.events(w.run) if e["record_type"] == "health" and e["payload"].get("stage") == stage]


def execs(w):
    return [(e["payload"]["side"], e["payload"].get("reason")) for e in w.events(w.run) if e["record_type"] == "execution"]


def day1_plan(mode="ASK", approve=True):
    box = {}

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["AAA"], "checks": {}})
            console("CARRY_MODE", {"mode": mode})
            console("START")
        if "AAA" in (C.read_heartbeat().get("held") or []) and "held_at" not in box:
            box["held_at"] = w.k
            if approve:
                console("CARRY_CALL", {"call": "APPROVE", "symbol": "AAA"})
            w.close_in = timedelta(minutes=4)                       # inside the freeze window (5.5 min before the close)
        elif "held_at" in box and w.k == box["held_at"] + 2:
            w.close_in = timedelta(minutes=2)                       # the close sequence (3 min before the close)
        elif "held_at" in box and w.k == box["held_at"] + 4:
            w.open, w.close_in = False, timedelta(hours=17)         # after the bell
            console("STOP")
    return plan


def test_ask_and_approve_carries_the_stock_overnight_and_stop_after_the_close_keeps_it(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    w = go(tmp_path, monkeypatch, day1_plan())
    assert w.ended == "returned"                                                          # Stop after the close: the runner exits by itself
    assert execs(w) == [("BUY", "SIGNAL")]                                               # bought, never sold
    dec = stages(w, "carry_decision")
    assert [(d["symbol"], d["carry"], d["source"], d["mode"]) for d in dec] == [("AAA", True, "owner", "ASK")]
    placed = stages(w, "carry_stop_placed")
    assert len(placed) == 2 and {p["symbol"] for p in placed} == {"AAA"}        # the safety stop right after the buy, then the overnight stop
    assert stages(w, "carry_stop_released")[0]["order_id"] == placed[0]["id"]    # the safety stop made way for the overnight one
    seq = [e["payload"].get("stage") for e in w.events(w.run) if e["record_type"] == "health"]
    assert seq.index("carry_stop_placed") < seq.index("carry_decision")                  # the stop is in place before the name is kept
    assert stages(w, "stopped_keeping_carry") and not stages(w, "flatten_all") and not stages(w, "halted")
    led = json.loads((tmp_path / "console" / "carry_dry.json").read_text())
    assert list(led) == ["AAA"] and led["AAA"]["stop_id"] == placed[-1]["id"] and led["AAA"]["carried_on"] and led["AAA"]["intraday"] is False


def test_the_next_morning_adopts_the_carried_stock_and_its_exit_releases_the_stop_first(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    w1 = go(tmp_path, monkeypatch, day1_plan())
    w1.run.rename(w1.run.with_name(w1.run.name + "_day1"))                                 # run ids are per second: keep the two days apart
    console("WATCHLIST_SET", {"symbols": [], "checks": {}})                              # the next day's list does not even mention it

    def day2(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["BBB"], "checks": {}})
            console("START")
    w2 = go(tmp_path, monkeypatch, day2, path=DOWN, cycles=45)
    ad = stages(w2, "carry_adopted")
    assert len(ad) == 1 and list(ad[0]["slots"]) == ["AAA"] and ad[0]["slots"]["AAA"]["sessions_carried"] == 1
    assert "AAA" in C.read_state()["watchlist"]                                           # put back on the list (a logged runner_carry command)
    assert stages(w2, "carry_slots_rebuilt")[0]["symbols"] == ["AAA"]
    rel = stages(w2, "carry_stop_released")
    sells = [e["payload"] for e in w2.events(w2.run) if e["record_type"] == "execution" and e["payload"]["side"] == "SELL" and e["payload"]["symbol"] == "AAA"]
    assert rel and rel[0]["symbol"] == "AAA" and len(sells) == 1 and sells[0]["reason"] == "EXIT_RULE"
    first_aaa = [e["payload"] for e in w2.events(w2.run) if e["record_type"] == "decision" and e["payload"]["symbol"] == "AAA"][0]
    assert first_aaa["position_before"] == 1                                              # the engine knew it was held from the first bar


def test_mode_off_is_todays_close_exactly(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    w = go(tmp_path, monkeypatch, day1_plan(mode="OFF"))
    assert ("SELL", "EOD_FLATTEN") in execs(w) and not stages(w, "carry_decision")
    assert len(stages(w, "carry_stop_placed")) == 1 and stages(w, "carry_stop_released")          # the safety stop only, released before the close sale
    assert stages(w, "flatten_all") or stages(w, "halted")                                # Stop sold/cleared everything as before
    assert json.loads((tmp_path / "console" / "carry_dry.json").read_text() or "{}") == {} if (tmp_path / "console" / "carry_dry.json").exists() else True


def test_ask_without_an_answer_sells_at_the_close(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    w = go(tmp_path, monkeypatch, day1_plan(approve=False))
    dec = stages(w, "carry_decision")
    assert [(d["carry"], d["source"]) for d in dec] == [(False, "no_answer")] and ("SELL", "EOD_FLATTEN") in execs(w)


def test_without_the_runner_flag_the_console_mode_does_nothing(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    w = go(tmp_path, monkeypatch, day1_plan(), args=())
    assert ("SELL", "EOD_FLATTEN") in execs(w) and not stages(w, "carry_decision")


def test_an_emergency_stop_sells_the_carried_name_and_clears_the_ledger(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    base = day1_plan()

    def plan(w):
        if getattr(w, "estop", False):
            return
        base(w)
        if C.read_state().get("status") == "STOPPING":          # replace the plain Stop with an Emergency stop
            console("EMERGENCY_STOP")
            w.estop = True
    w = go(tmp_path, monkeypatch, plan)
    assert stages(w, "halted") and stages(w, "flatten_all")
    assert json.loads((tmp_path / "console" / "carry_dry.json").read_text()) == {}


def test_every_buy_gets_a_safety_stop_and_the_ledger_lists_it_during_the_day(tmp_path, monkeypatch):
    """A crash mid-day leaves the position protected at the broker and listed in the ledger, so the restart adopts it."""
    setup(tmp_path, monkeypatch)
    seen = {}

    def plan(w):
        if w.k == 0:
            console("WATCHLIST_SET", {"symbols": ["AAA"], "checks": {}})
            console("START")
        if "AAA" in (C.read_heartbeat().get("held") or []) and "led" not in seen and (tmp_path / "console" / "carry_dry.json").exists():
            seen["led"] = json.loads((tmp_path / "console" / "carry_dry.json").read_text())
    w = go(tmp_path, monkeypatch, plan, cycles=25)
    st = stages(w, "carry_stop_placed")
    assert st and st[0]["symbol"] == "AAA" and abs(st[0]["price"] - round([e for e in w.events(w.run) if e["record_type"] == "execution"][0]["payload"]["modeled_px"] * 0.97, 2)) < 0.02
    assert seen["led"]["AAA"]["intraday"] is True and seen["led"]["AAA"]["stop_id"] == st[0]["id"]
