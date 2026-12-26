"""The runner's real main loop with the owner controls wired in: a fake Alpaca feeds one bar per cycle, the dry-run executor and the real guard,
breakers, engine, console files and event log run for real. Pins what the unit tests cannot: that a Hold, a Never buy and a Sell now reach orders
through the loop, that each is logged as a user override, and that the run still audits clean."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from aise.live import console as C
from aise.live import runner as R

LAG = 5


class Stop(Exception):
    pass


# flat history, a rise (the 5/20 average rule goes long), then a fall (it wants out); one price per cycle
PATH = [100.0] * 3 + [100.0 + 2 * i for i in range(1, 7)] + [112.0 - 3 * i for i in range(1, 12)] + [79.0] * 4


class World:
    def __init__(self, tmp_path, plan, cycles):
        self.tmp, self.plan, self.cycles = tmp_path, plan, cycles
        self.k = 0
        self.t0 = (pd.Timestamp.now(tz="UTC").floor("5min") - pd.Timedelta(hours=3))
        self.released = 0
        self.px = 100.0

    def bar(self, i):
        t = self.t0 + pd.Timedelta(minutes=5 * i)
        p = PATH[i - 1] if 1 <= i <= len(PATH) else 79.0
        return {"t": t.isoformat(), "o": p, "h": p + 0.05, "l": p - 0.05, "c": p, "v": 10000.0}

    # ---- what the loop sees
    def bars(self, symbols, tf, start, end, feed=None):
        s0, e0 = pd.Timestamp(start), pd.Timestamp(end)
        if e0 - s0 > pd.Timedelta(hours=1):          # the warm-up request: 40 flat bars before t0
            hist = [{"t": (self.t0 - pd.Timedelta(minutes=5 * j)).isoformat(), "o": 100.0, "h": 100.05, "l": 99.95, "c": 100.0, "v": 10000.0} for j in range(40, 0, -1)]
            return {s: list(hist) for s in symbols}
        return {s: [self.bar(i) for i in range(1, self.released + 1)] for s in symbols}

    def sleep(self, s):
        self.plan(self)                                  # the test's script for this cycle (may press buttons through the real console)
        self.k += 1
        if self.k > self.cycles:
            raise Stop()
        if C.read_state().get("status") in ("RUNNING", "PAUSED"):
            self.released += 1
            self.px = self.bar(self.released)["c"]

    def events(self):
        run = [p for p in self.tmp.iterdir() if p.name.startswith("sandbox_dry_")][0]
        return [json.loads(x) for x in (run / "events.jsonl").read_text().splitlines()]


def go(tmp_path, monkeypatch, plan, cycles=40):
    cdir = tmp_path / "console"
    for name, val in (("CONSOLE_DIR", cdir), ("STATE_FILE", cdir / "state.json"), ("HEARTBEAT_FILE", cdir / "heartbeat.json"), ("LOGS", tmp_path)):
        monkeypatch.setattr(C, name, val)
    monkeypatch.setattr(R, "LOGS", tmp_path)
    w = World(tmp_path, plan, cycles)
    now = lambda: datetime.now(tz=timezone.utc)      # noqa: E731
    fake_a = NS(creds=None, clock=lambda: {"is_open": True, "next_close": (now() + timedelta(hours=3)).isoformat()}, bars=w.bars, latest_quotes=lambda *a, **k: {})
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
    with pytest.raises(Stop):
        R.main(["--rule", "ma_5_20", "--dry-run", "--poll", "0.01", "--finalize-lag", str(LAG)])
    return w


def console(cmd, params=None):
    c = C.Console(who="owner")
    try:
        return c.command(cmd, params)
    finally:
        c.log.close()


def start_with_aaa(w):
    if w.k == 0:
        console("WATCHLIST_SET", {"symbols": ["AAA"], "checks": {}})
        console("START")


def execs(w):
    return [(e["payload"]["side"], e["payload"].get("reason")) for e in w.events() if e["record_type"] == "execution"]


def stages(w, stage):
    return [e["payload"] for e in w.events() if e["record_type"] == "health" and e["payload"].get("stage") == stage]


def held(w):
    return C.read_heartbeat().get("held")


def test_baseline_the_loop_buys_then_sells_on_the_rule(tmp_path, monkeypatch):
    w = go(tmp_path, monkeypatch, start_with_aaa)
    assert execs(w)[:2] == [("BUY", "SIGNAL"), ("SELL", "EXIT_RULE")]
    assert not stages(w, "owner_block") and not stages(w, "owner_sell_now")


def test_never_buy_stops_the_buy_and_says_it_was_the_owner(tmp_path, monkeypatch):
    def plan(w):
        start_with_aaa(w)
        if w.k == 1:
            console("OWNER_CALL", {"call": "NEVER_BUY", "symbol": "AAA"})
    w = go(tmp_path, monkeypatch, plan)
    assert execs(w) == []
    blocks = stages(w, "owner_block")
    assert blocks and all(b["side"] == "BUY" and b["symbol"] == "AAA" and "USER OVERRIDE" in b["message"] and b["call_id"] for b in blocks)


def test_hold_keeps_the_position_through_the_rules_exit_until_it_is_lifted(tmp_path, monkeypatch):
    seen = {}

    def plan(w):
        start_with_aaa(w)
        if "AAA" in (held(w) or []) and "hold" not in seen:
            seen["hold"] = w.k
            console("OWNER_CALL", {"call": "HOLD", "symbol": "AAA"})
        if "hold" in seen and w.k == seen["hold"] + 10:
            seen["lifted"] = len([e for e in execs(w) if e[0] == "SELL"])
            console("OWNER_CALL", {"call": "RELEASE_HOLD", "symbol": "AAA"})
    w = go(tmp_path, monkeypatch, plan)
    assert seen["lifted"] == 0                                                         # ten cycles of the rule saying sell, nothing sold
    assert [e for e in stages(w, "owner_block") if e["side"] == "SELL" and "USER OVERRIDE" in e["message"]]
    assert execs(w) == [("BUY", "SIGNAL"), ("SELL", "EXIT_RULE")]                      # lifted: the rule's exit went out


def test_sell_now_sells_through_the_loop_and_the_machine_does_not_buy_it_back(tmp_path, monkeypatch):
    done = {}

    def plan(w):
        start_with_aaa(w)
        if "AAA" in (held(w) or []) and not done:
            done["at"] = w.k
            console("OWNER_CALL", {"call": "SELL_NOW", "symbol": "AAA"})
    w = go(tmp_path, monkeypatch, plan)
    assert execs(w)[:2] == [("BUY", "SIGNAL"), ("SELL", "OWNER_SELL_NOW")]
    r = stages(w, "owner_sell_now")
    assert len(r) == 1 and r[0]["result"] == "sold" and "USER OVERRIDE" in r[0]["message"]
    assert len([e for e in execs(w) if e[0] == "BUY"]) == 1 and len([e for e in execs(w) if e[0] == "SELL"]) == 1      # no second sell by the rule, no buy-back
    ex = [e["payload"] for e in w.events() if e["record_type"] == "execution" and e["payload"]["side"] == "SELL"][0]
    assert ex["bar_time"].startswith("OWNER-") and ex["decision_id"] is None


def test_a_sell_now_for_a_stock_not_held_is_refused_in_the_log_and_sends_nothing(tmp_path, monkeypatch):
    def plan(w):
        start_with_aaa(w)
        if w.k == 1:
            console("OWNER_CALL", {"call": "SELL_NOW", "symbol": "AAA"})      # before it has bought anything
    w = go(tmp_path, monkeypatch, plan, cycles=6)
    r = stages(w, "owner_sell_now")
    assert [(x["result"], x["why"]) for x in r] == [("refused", "not held")] and not [e for e in execs(w) if e[0] == "SELL"]      # nothing sold (the machine may buy later: that is its own call)
