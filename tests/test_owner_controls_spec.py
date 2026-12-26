"""Owner controls on the live path (MASTER_PLAN §10d; scope in OWNER_CONTROLS_SCOPE.md). Nothing under src/aise/live/ is changed by this file.

PART 1 (runs and passes today): the behaviours the design leans on, pinned on the REAL event engine with a fake executor:
  - a gate object on `engine.breakers` can refuse a buy or a sell (this is how Pause works today),
  - the gate can tell a rule exit (EXIT_RULE) from a forced close (SESSION_CLOSE) by reading `engine.slots[s].last_reason`, so Hold needs no engine edit,
  - a refused entry never becomes a late entry once the refusal is lifted (Issue A), a refused exit is retried every bar,
  - the end-of-day flatten does not ask the gate. (The auditor-gap test that stood here was deleted when the auditor exception was built: tests/test_owner_live.py.)
PART 2 (expected failures until the pieces exist): the new behaviour, written against the proposed interface of `aise.live.owner` and
`aise.owner_calls`. Each test reports XFAIL while the module is missing and becomes a real test the day the module appears, so nothing needs
un-marking. The interface here is the one in the scope document; if building shows a better one, change both together.
"""
from __future__ import annotations

import importlib
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from aise import auditor
from aise.clock import SimClock
from aise.engine.event_engine import EventEngine
from aise.live.runner import _NoEntries, engine_positions, eod_flatten
from test_issue_a_fresh_trigger import OPEN, SCHED, FakeExecutor, bar_time, scripted

BAR = {"AAPL": (100.0, 100.1, 99.9, 100.0)}


class Gate:
    """A stand-in for the owner's gate: records what the engine asked and what the engine's own state said at that moment."""

    def __init__(self, eng_box, block=lambda sym, side, reason: False):
        self.eng_box, self.block, self.asked = eng_box, block, []

    def allow_order(self, symbol, price, now=None, qty=1.0, side="BUY"):
        reason = self.eng_box["eng"].slots[symbol].last_reason
        self.asked.append((symbol, side, reason))
        return not self.block(symbol, side, reason)


def run(script, n_bars, *, block=None, before_bar=None):
    """The real live engine, a scripted rule, a fake executor and a gate on engine.breakers. before_bar(i, gate) may change what the gate blocks."""
    ex, box = FakeExecutor(), {}
    clock = SimClock(OPEN.to_pydatetime())
    eng = EventEngine(scripted(script), track="5min", schedule=SCHED, clock=clock, executor=ex, live=True)
    box["eng"] = eng
    gate = Gate(box, block or (lambda *a: False))
    eng.breakers = gate
    for i in range(n_bars):
        if before_bar:
            before_bar(i, gate)
        t = bar_time(i)
        avail = t + pd.Timedelta(minutes=5, seconds=5)
        clock.advance_to(avail.to_pydatetime())
        eng.process_bar(avail, t, BAR)
    return eng, ex, gate


# ============================================================ PART 1: what the design stands on (passes today)
def test_pause_wrapper_refuses_every_buy_and_lets_sells_reach_the_inner_gate():
    inner = NS(state=NS(), allow_order=lambda sym, px, now=None, qty=1.0, side="BUY": f"inner:{side}")
    w = _NoEntries(inner)
    assert w.allow_order("AAPL", 100.0, side="BUY") is False and w.allow_order("AAPL", 100.0, side="SELL") == "inner:SELL"


def test_a_refused_entry_sends_no_order_and_lifting_the_refusal_does_not_buy_late():
    script = [0, 0, 1, 1, 1, 1, 1, 1]                                      # one fresh trigger at bar 2, then the rule stays long
    state = {"never": True}
    eng, ex, gate = run(script, 8, block=lambda s, side, r: side == "BUY" and state["never"], before_bar=lambda i, g: state.update(never=i < 5))
    assert ex.calls == [] and eng.slots["AAPL"].position == 0                # refused at the trigger; released from bar 5; still nothing
    assert [a for a in gate.asked if a[1] == "BUY"] == [("AAPL", "BUY", "SIGNAL")]      # the engine asked once, at the trigger, and never again (Issue A)


def test_a_refused_exit_leaves_the_position_alone_and_is_asked_again_every_bar_until_it_goes_through():
    script = [0, 1, 1, 0, 0, 0, 0, 0]                                      # long from bar 1, the rule says exit from bar 3 on
    hold = {"on": True}
    eng, ex, gate = run(script, 8, block=lambda s, side, r: side == "SELL" and hold["on"], before_bar=lambda i, g: hold.update(on=i < 6))
    sells = [a for a in gate.asked if a[1] == "SELL"]
    assert [a[2] for a in sells] == ["EXIT_RULE"] * 4 and len(sells) == 4     # bars 3,4,5 refused, bar 6 allowed
    assert [c[0] for c in ex.calls] == ["BUY", "SELL"] and ex.calls[1][2] == bar_time(6) and eng.slots["AAPL"].position == 0


def test_the_gate_can_tell_a_rule_exit_from_the_forced_close_by_the_engines_own_reason():
    """The fact that lets Hold work without touching event_engine.py: at the moment allow_order is called, slots[s].last_reason is the reason code."""
    script = [0, 1] + [1] * 80                                              # buy at bar 1, never exit by rule: only the session close can sell
    eng, ex, gate = run(script, 78)
    sells = [a for a in gate.asked if a[1] == "SELL"]
    assert sells and {a[2] for a in sells} == {"SESSION_CLOSE"} and eng.slots["AAPL"].position == 0
    script = [0, 1, 1, 0] + [0] * 80
    _, _, gate2 = run(script, 78)
    assert [a[2] for a in gate2.asked if a[1] == "SELL"][0] == "EXIT_RULE"


def test_a_hold_that_blocks_only_rule_exits_still_lets_the_session_close_sell():
    script = [0, 1, 1, 0] + [0] * 80                                        # the rule wants out at bar 3; Hold refuses rule exits all day
    eng, ex, gate = run(script, 78, block=lambda s, side, r: side == "SELL" and r == "EXIT_RULE")
    sells = [c for c in ex.calls if c[0] == "SELL"]
    assert len(sells) == 1 and eng.slots["AAPL"].position == 0 and sells[0][2] >= bar_time(70)       # the first sale is the forced close, near 16:00


class _Ex(FakeExecutor):
    def __init__(self):
        super().__init__()
        self.held_qty, self.entry_px, self.flat = {"AAPL": 1.0}, {"AAPL": 100.0}, []

    def set_context(self, **kw):
        self.ctx = kw

    def flatten_all(self, why):
        self.flat.append(why)
        return {"cancelled": 0}


def test_the_end_of_day_flatten_sells_through_the_executor_and_never_asks_the_gate():
    eng, _, gate = run([0, 1, 1, 1], 4)
    assert eng.slots["AAPL"].position == 1
    ex = _Ex()
    asked_before = len(gate.asked)
    out = eod_flatten(eng, ex, None, "2026-11-06")
    assert out["sold_through_books"] == ["AAPL"] and eng.slots["AAPL"].position == 0 and len(gate.asked) == asked_before     # a Hold cannot stop it
    assert ex.ctx["reason"] == "EOD_FLATTEN" and ex.flat == ["end_of_day_backstop"]


# ============================================================ PART 2: the new pieces (XFAIL until they exist)
def need(mod):
    try:
        return importlib.import_module(mod)
    except ImportError:
        pytest.xfail(f"not built yet: {mod} (OWNER_CONTROLS_SCOPE.md)")


def O():
    return need("aise.live.owner")


def state(**kw):
    return {"hold": {}, "never_buy": {}, "sell_now": [], **kw}


def call(i, sym, who="owner"):
    return {"id": i, "symbol": sym, "at": "2026-11-10T14:00:00Z", "who": who}


def make_gate(owner_dict, *, no_new_buys=False, inner_ok=True, last_reason="EXIT_RULE", log=None):
    o = O()
    eng = NS(slots={"AAPL": NS(last_reason=last_reason, position=1), "MSFT": NS(last_reason=last_reason, position=1)})
    inner = NS(allow_order=lambda sym, px, now=None, qty=1.0, side="BUY": inner_ok)
    return o.OwnerGate(inner, eng, lambda: o.owner_state({"owner": owner_dict}), no_new_buys=no_new_buys, log=log), eng


def test_owner_state_reads_what_the_console_wrote_and_treats_missing_as_empty():
    o = O()
    s = o.owner_state({"owner": state(hold={"AAPL": call("h1", "AAPL")}, never_buy={"MSFT": call("n1", "MSFT")}, sell_now=[call("s1", "AAPL")])})
    assert s.hold == {"AAPL"} and s.never_buy == {"MSFT"} and [r["id"] for r in s.sell_now] == ["s1"] and s.corrupt is False
    e = o.owner_state({})
    assert e.hold == set() and e.never_buy == set() and e.sell_now == [] and e.corrupt is False


@pytest.mark.parametrize("bad", [{"owner": "nope"}, {"owner": {"hold": 5}}, {"owner": {"never_buy": ["AAPL"]}}, {"owner": {"sell_now": "x"}}, {"owner": {"hold": {"AAPL": 3}}}])
def test_a_damaged_owner_record_never_raises_and_is_flagged(bad):
    s = O().owner_state(bad)
    assert s.corrupt is True


def test_damaged_owner_state_fails_closed_for_buys_and_open_for_exits():
    """An exit that cannot be read about must still go; an entry that cannot be read about must not."""
    g, _ = make_gate({"hold": 5})
    assert g.allow_order("AAPL", 100.0, side="BUY") is False and g.allow_order("AAPL", 100.0, side="SELL") is True


def test_never_buy_refuses_buys_of_that_stock_only_and_never_touches_exits():
    g, _ = make_gate(state(never_buy={"MSFT": call("n1", "MSFT")}))
    assert g.allow_order("MSFT", 100.0, side="BUY") is False and g.allow_order("AAPL", 100.0, side="BUY") is True and g.allow_order("MSFT", 100.0, side="SELL") is True


def test_hold_refuses_rule_exits_of_that_stock_only_and_lets_the_forced_close_through():
    g, eng = make_gate(state(hold={"AAPL": call("h1", "AAPL")}))
    assert g.allow_order("AAPL", 100.0, side="SELL") is False and g.allow_order("MSFT", 100.0, side="SELL") is True and g.allow_order("AAPL", 100.0, side="BUY") is True
    eng.slots["AAPL"].last_reason = "SESSION_CLOSE"
    assert g.allow_order("AAPL", 100.0, side="SELL") is True


def test_no_new_buys_refuses_every_buy_and_no_exit():
    g, _ = make_gate(state(), no_new_buys=True)
    assert g.allow_order("AAPL", 100.0, side="BUY") is False and g.allow_order("MSFT", 100.0, side="BUY") is False and g.allow_order("AAPL", 100.0, side="SELL") is True


def test_the_gate_can_only_add_refusals_the_breakers_still_have_the_last_word():
    g, _ = make_gate(state(), inner_ok=False)
    assert g.allow_order("AAPL", 100.0, side="BUY") is False and g.allow_order("AAPL", 100.0, side="SELL") is False


def test_every_refusal_by_the_owners_call_is_logged_once_with_the_call_id_and_the_price():
    logged = []
    log = NS(write=lambda rtype, payload: logged.append((rtype, payload)))
    g, _ = make_gate(state(hold={"AAPL": call("h1", "AAPL")}, never_buy={"MSFT": call("n1", "MSFT")}), log=log)
    g.allow_order("AAPL", 101.5, side="SELL")
    g.allow_order("MSFT", 55.0, side="BUY")
    g.allow_order("AAPL", 101.5, side="BUY")                                # allowed: nothing logged
    assert [(t, p["call_id"], p["symbol"], p["side"], p["price"]) for t, p in logged] == [("health", "h1", "AAPL", "SELL", 101.5), ("health", "n1", "MSFT", "BUY", 55.0)]
    assert all(p["stage"] == "owner_block" for _, p in logged)


def test_on_the_real_engine_hold_keeps_the_position_through_rule_exits_and_releases_cleanly():
    o = O()
    owner = {"on": True}
    box = {}

    def block(sym, side, reason):                                           # exactly the rule OwnerGate applies, driven through the real engine
        return owner["on"] and side == "SELL" and reason == "EXIT_RULE"

    eng, ex, _ = run([0, 1, 1, 0, 0, 0, 0, 0], 8, block=block, before_bar=lambda i, g: owner.update(on=i < 5))
    assert [c[0] for c in ex.calls] == ["BUY", "SELL"] and ex.calls[1][2] == bar_time(5) and eng.slots["AAPL"].position == 0
    assert hasattr(o, "OwnerGate")


def _sell_now_world(held=True, fill=True):
    o = O()
    ex = _Ex()
    ex.held_qty = {"AAPL": 1.0} if held else {}
    if not fill:
        ex.fail_sell = 99
    eng = NS(slots={"AAPL": NS(position=1 if held else 0, last_close=100.0, last_reason="SIGNAL"), "MSFT": NS(position=0, last_close=50.0, last_reason="")}, rule=NS(rule_id="r"))
    guard = NS(reconciled=[], reconcile=lambda pos, context="": guard.reconciled.append((dict(pos), context)) or True)
    return o, ex, eng, guard


def test_sell_now_goes_through_the_executor_marks_the_engine_flat_and_reconciles():
    o, ex, eng, guard = _sell_now_world()
    out = o.run_sell_now([call("s1", "AAPL")], eng, ex, guard, done_ids=set(), market_open=True, day="2026-11-10")
    assert [(r["id"], r["result"]) for r in out] == [("s1", "sold")] and out[0]["fill_price"] == 100.0
    assert ex.calls and ex.calls[0][:2] == ("SELL", "AAPL") and ex.ctx["reason"] == "OWNER_SELL_NOW" and ex.ctx["bar_time"] == "OWNER-s1"
    assert eng.slots["AAPL"].position == 0 and guard.reconciled and guard.reconciled[-1][0] == {} and guard.reconciled[-1][1] == "owner_sell_now"


def test_sell_now_is_once_only_by_id_even_if_the_request_is_seen_again():
    o, ex, eng, guard = _sell_now_world()
    done = set()
    o.run_sell_now([call("s1", "AAPL")], eng, ex, guard, done_ids=done, market_open=True, day="d")
    again = o.run_sell_now([call("s1", "AAPL")], eng, ex, guard, done_ids=done, market_open=True, day="d")
    assert len([c for c in ex.calls if c[0] == "SELL"]) == 1 and again == [] and "s1" in done


def test_sell_now_refuses_what_it_cannot_do_and_says_why_without_sending_an_order():
    o, ex, eng, guard = _sell_now_world(held=False)
    nothing = o.run_sell_now([call("s1", "AAPL")], eng, ex, guard, done_ids=set(), market_open=True, day="d")
    assert nothing[0]["result"] == "refused" and "not held" in nothing[0]["why"] and not ex.calls
    o, ex, eng, guard = _sell_now_world()
    closed = o.run_sell_now([call("s2", "AAPL")], eng, ex, guard, done_ids=set(), market_open=False, day="d")
    assert closed[0]["result"] == "refused" and "market" in closed[0]["why"] and not ex.calls and eng.slots["AAPL"].position == 1


def test_a_sale_that_does_not_fill_leaves_the_book_alone_and_the_request_open_for_the_next_cycle_then_gives_up_after_three_tries():
    o, ex, eng, guard = _sell_now_world(fill=False)
    done, tries = set(), {}
    outs = [o.run_sell_now([call("s1", "AAPL")], eng, ex, guard, done_ids=done, market_open=True, day="d", tries=tries)[0] for _ in range(3)]
    assert [r["result"] for r in outs] == ["not_filled", "not_filled", "refused"] and "3" in outs[2]["why"] and "s1" in done
    assert eng.slots["AAPL"].position == 1 and not guard.reconciled


def test_two_requests_in_one_cycle_are_both_handled_and_one_failure_does_not_stop_the_other():
    o, ex, eng, guard = _sell_now_world()
    eng.slots["MSFT"].position = 1
    ex.held_qty["MSFT"] = 1.0
    out = o.run_sell_now([call("s1", "AAPL"), call("s2", "NVDA"), call("s3", "MSFT")], eng, ex, guard, done_ids=set(), market_open=True, day="d")
    assert [(r["id"], r["result"]) for r in out] == [("s1", "sold"), ("s2", "refused"), ("s3", "sold")]


def test_launch_clears_every_owner_call_and_keeps_the_watchlist():
    o = O()
    cleared = o.clear_on_launch({"status": "RUNNING", "watchlist": ["AAPL"], "owner": state(hold={"AAPL": call("h1", "AAPL")}, sell_now=[call("s1", "AAPL")])})
    assert cleared["watchlist"] == ["AAPL"] and cleared.get("owner", state()) == state()


def test_the_auditor_names_the_owner_sell_as_an_expected_order():
    need("aise.live.owner")
    assert "OWNER_SELL_NOW" in auditor.FORCED_REASONS


# ---- the owner_calls book: what your calls cost or saved, against what the machine would have done (basis points of the price at the call)
def test_scoring_signs_sell_now_hold_and_never_buy_and_refuses_to_judge_a_handful():
    oc = need("aise.owner_calls")
    calls = [  # SELL_NOW: you sold at 100; the machine would have ended at 98: you saved 2 of 100 = +200 bp
             {"call": "SELL_NOW", "symbol": "AAA", "price_at_call": 100.0, "counterfactual_px": 98.0},
             # HOLD: the rule wanted out at 51, the hold ended at 49: the hold cost 2 of a price of 50 = -400 bp
             {"call": "HOLD", "symbol": "BBB", "price_at_call": 50.0, "counterfactual_px": 51.0, "final_px": 49.0},
             # NEVER_BUY: the machine would have bought at 20 and ended at 19; you avoided a 1 of 20 loss = +500 bp
             {"call": "NEVER_BUY", "symbol": "CCC", "price_at_call": 20.0, "counterfactual_px": 20.0, "final_px": 19.0}]
    r = oc.score_calls(calls, min_calls=20)
    assert {x["symbol"]: x["bp"] for x in r["calls"]} == {"AAA": 200.0, "BBB": -400.0, "CCC": 500.0}
    assert r["n"] == 3 and r["enough"] is False and r["mean_bp"] is None                      # three calls prove nothing, so no average is shown
    many = oc.score_calls(calls * 7, min_calls=20)
    assert many["enough"] is True and many["mean_bp"] == pytest.approx(100.0)
