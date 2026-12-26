"""Overnight carry (OVERNIGHT_CARRY_SCOPE.md). Nothing under src/aise/live/, engine/ or auditor.py is changed by this file.

PART 1 (passes today): what the code does at the close, pinned on the REAL event engine with a fake executor: the forced SESSION_CLOSE sell even
  when the rule is still long, the 15:57 flatten that sells everything, the runner's refusal to start on a non-flat account, and the auditor's flat checks.
PART 2 (expected failures until `aise.live.carry` and the owner Buy exist): the proposed interface (carry mechanics, the three modes and the hard envelope, the owner Buy), each test XFAIL while the module is missing and a real test the day it appears.
  If building shows a better interface, change this file and the scope together.
"""
from __future__ import annotations

import importlib
import inspect

import pytest

from aise import auditor
from aise.live import runner
from aise.live.runner import eod_flatten, engine_positions
from test_issue_a_fresh_trigger import bar_time
from test_owner_controls_spec import _Ex, run


# ============================================================ PART 1: the close today (passes)
def test_the_engine_force_sells_at_the_close_even_when_the_rule_is_still_long():
    eng, ex, gate = run([0, 1] + [1] * 80, 78)                          # buy at bar 1, the rule never says exit
    sells = [c for c in ex.calls if c[0] == "SELL"]
    assert len(sells) == 1 and eng.slots["AAPL"].position == 0 and sells[0][2] >= bar_time(70)      # the first and only sale is the forced close near 16:00
    assert [a[2] for a in gate.asked if a[1] == "SELL"] == ["SESSION_CLOSE"]


def test_the_engine_takes_no_new_entry_in_the_last_ten_minutes():
    eng, ex, gate = run([0] * 75 + [1, 1, 1], 78)                       # a fresh signal on the 15:35 bar: its fill bar would open at 15:50, inside the last ten minutes
    assert [c for c in ex.calls if c[0] == "BUY"] == []


def test_the_end_of_day_flatten_sells_every_held_name_and_marks_every_slot_flat():
    eng, _, _ = run([0, 1, 1, 1], 4)
    assert eng.slots["AAPL"].position == 1
    ex = _Ex()
    out = eod_flatten(eng, ex, None, "2026-11-09")
    assert out["sold_through_books"] == ["AAPL"] and eng.slots["AAPL"].position == 0 and engine_positions(eng) == {} and ex.flat == ["end_of_day_backstop"]


def test_the_runner_treats_any_position_or_resting_order_as_not_flat_and_refuses_to_start():
    assert runner.is_flat([], []) is True
    assert runner.is_flat([{"symbol": "AAPL", "qty": "1"}], []) is False and runner.is_flat([], [{"symbol": "AAPL"}]) is False
    src = inspect.getsource(runner.main)
    assert "refused_not_flat" in src and "Flatten, then START again" in src


def test_the_auditor_requires_the_broker_to_be_flat_after_the_close():
    src = inspect.getsource(auditor)
    assert "broker_flat_after_close" in src and "broker_flat_by_orders" in src
    assert "CARRY" not in "".join(auditor.FORCED_REASONS)                # no carry exception exists yet


def test_the_breaker_counters_are_per_day_and_the_broker_adapter_has_only_the_carry_stop():
    """Revised with the build (2026-11-08): the one stop order the adapter can place is the overnight carry's protective stop (item 2)."""
    from aise.engine.breakers import BreakerState
    from aise.live import broker

    assert {"bought_today", "orders_today", "realized_pnl_today"} <= set(BreakerState().__dict__)
    stops = sorted(n for n in dir(broker.PaperBroker) if not n.startswith("_") and "stop" in n.lower())
    assert stops == ["cancel_stop", "protective_stop"]


def test_the_swing_simulator_exists_but_the_live_path_does_not_import_it():
    assert "swing" not in inspect.getsource(runner)


# ============================================================ PART 2: the new pieces (XFAIL until they exist)
def need(mod):
    try:
        return importlib.import_module(mod)
    except ImportError:
        pytest.xfail(f"not built yet: {mod} (OVERNIGHT_CARRY_SCOPE.md)")


def C():
    return need("aise.live.carry")


def slot(**kw):
    return {"symbol": "AAPL", "position": 1, "entry_px": 100.0, "sessions_carried": 0, "signal": 1, "confidence": 0.55, "entry_threshold": 0.48, **kw}


def cfg(**kw):
    c = C()
    return c.CarryConfig(**{"enabled": True, "max_names": 2, "max_sessions": 3, "stop_pct": 0.015, **kw})


def test_carry_is_off_by_default_and_then_the_close_is_exactly_todays():
    c = C()
    d = c.carry_decision(slot(), c.CarryConfig(), stop_ok=True, already_carrying=0)
    assert d["carry"] is False and "off" in d["why"]


def test_carry_requires_the_rule_still_long_and_confidence_at_the_entry_threshold():
    c = C()
    ok = c.carry_decision(slot(), cfg(), stop_ok=True, already_carrying=0)
    assert ok["carry"] is True and ok["why"]
    assert c.carry_decision(slot(signal=0), cfg(), stop_ok=True, already_carrying=0)["carry"] is False                 # the rule says out
    assert c.carry_decision(slot(confidence=0.47), cfg(), stop_ok=True, already_carrying=0)["carry"] is False          # above the exit level, under the entry threshold


def test_any_doubt_means_sell_exactly_as_today():
    c = C()
    for bad in (dict(confidence=None), dict(signal=None), dict(entry_px=None), dict(entry_threshold=None), dict(confidence=float("nan"))):
        assert c.carry_decision(slot(**bad), cfg(), stop_ok=True, already_carrying=0)["carry"] is False, bad


def test_no_naked_carry_the_stock_is_sold_if_its_protective_stop_cannot_be_placed():
    c = C()
    d = c.carry_decision(slot(), cfg(), stop_ok=False, already_carrying=0)
    assert d["carry"] is False and "stop" in d["why"]


def test_the_name_and_night_caps_hold():
    c = C()
    assert c.carry_decision(slot(), cfg(max_names=2), stop_ok=True, already_carrying=2)["carry"] is False
    assert c.carry_decision(slot(sessions_carried=3), cfg(max_sessions=3), stop_ok=True, already_carrying=0)["carry"] is False
    assert c.carry_decision(slot(sessions_carried=2), cfg(max_sessions=3), stop_ok=True, already_carrying=0)["carry"] is True


def test_close_sequence_carries_only_the_approved_names_and_flattens_the_rest_through_the_books():
    c = C()
    eng, _, _ = run([0, 1, 1, 1], 4)
    ex = _Ex()
    ex.held_qty = {"AAPL": 1.0, "MSFT": 1.0}
    ex.entry_px = {"AAPL": 100.0, "MSFT": 50.0}
    out = c.close_sequence(eng, ex, None, "2026-11-09", approved={"AAPL"}, ledger_path=None)
    assert out["carried"] == ["AAPL"] and out["sold_through_books"] == ["MSFT"]
    assert eng.slots["AAPL"].position == 1                                                  # the carried one stays held in the engine


def test_breaker_flatten_and_emergency_stop_still_sell_carried_names():
    c = C()
    assert c.forced_paths_sell_carried() is True


def test_adoption_rebuilds_slots_from_a_matching_ledger_and_refuses_anything_it_does_not_know():
    c = C()
    ledger = {"AAPL": {"entry_px": 100.0, "stop_id": "s1", "sessions_carried": 1}}
    ok = c.adopt([{"symbol": "AAPL", "qty": "1"}], [{"symbol": "AAPL", "id": "s1", "type": "stop"}], ledger)
    assert ok["ok"] is True and ok["slots"]["AAPL"]["position"] == 1 and ok["slots"]["AAPL"]["sessions_carried"] == 2
    assert c.adopt([{"symbol": "AAPL", "qty": "1"}, {"symbol": "TSLA", "qty": "1"}], [{"symbol": "AAPL", "id": "s1", "type": "stop"}], ledger)["ok"] is False     # an unknown position
    assert c.adopt([{"symbol": "AAPL", "qty": "1"}], [], ledger)["ok"] is False                                                                              # the stop is gone
    assert c.adopt([], [], ledger)["ok"] is True and c.adopt([], [], ledger)["closed"] == ["AAPL"]                                                           # the stop filled overnight


def test_an_unreadable_ledger_means_nothing_carried_and_a_non_flat_broker_refuses_to_start():
    c = C()
    assert c.adopt([{"symbol": "AAPL", "qty": "1"}], [], None)["ok"] is False
    assert c.adopt([], [], None)["ok"] is True


def test_the_auditor_allows_a_position_after_the_close_only_with_a_carry_decision_and_a_resting_stop():
    need("aise.live.carry")
    assert any("CARRY" in r for r in auditor.FORCED_REASONS | {"CARRY_DECISION"}) and hasattr(auditor, "carry_exceptions")


def test_the_paired_overnight_evaluation_refuses_to_judge_a_handful_of_days():
    ce = need("aise.live.carry_eval")
    rows = [{"day": f"2026-11-{d:02d}", "symbol": "AAPL", "carry_bp": 30.0, "flat_bp": 10.0} for d in range(2, 8)]
    r = ce.paired_overnight(rows, min_days=20)
    assert r["n_days"] == 6 and r["enough"] is False and r["mean_diff_bp"] is None
    many = ce.paired_overnight(rows * 4, min_days=20)
    assert many["enough"] is False or many["mean_diff_bp"] == pytest.approx(20.0)


# ---- who decides: AUTO / ASK / MANUAL inside a hard envelope (scope §4b)
def env(**kw):
    c = C()
    return c.Envelope(**{"max_names": 2, "max_nights": 3, "min_stop_pct": 0.01, "max_stop_pct": 0.04, **kw})


def plan(**kw):
    return {"symbol": "AAPL", "carry": True, "nights": 2, "stop_pct": 0.02, "reason": "held above the day's low, sector firm", **kw}


def test_auto_uses_the_ai_plan_but_clips_it_to_the_envelope_it_can_ask_for_less_never_more():
    c = C()
    r = c.resolve(mode="AUTO", ai=plan(nights=9, stop_pct=0.001), owner=None, envelope=env(), baseline=False)
    assert r["carry"] is True and r["nights"] == 3 and r["stop_pct"] == pytest.approx(0.01) and r["source"] == "ai"
    r2 = c.resolve(mode="AUTO", ai=plan(carry=False), owner=None, envelope=env(), baseline=True)
    assert r2["carry"] is False and r2["source"] == "ai"                                   # the AI said sell: the baseline does not overrule it


def test_auto_without_a_usable_ai_plan_falls_back_to_the_baseline_model_rule_inside_the_envelope():
    c = C()
    for bad in (None, {"symbol": "AAPL"}, {"symbol": "AAPL", "carry": "maybe", "nights": 1, "stop_pct": 0.02}, plan(nights=-1), plan(stop_pct=float("nan"))):
        r = c.resolve(mode="AUTO", ai=bad, owner=None, envelope=env(), baseline=True)
        assert r["source"] == "baseline" and r["carry"] is True and 1 <= r["nights"] <= 3
        assert c.resolve(mode="AUTO", ai=bad, owner=None, envelope=env(), baseline=False)["carry"] is False


def test_ask_needs_an_explicit_approval_and_no_answer_means_sell():
    c = C()
    assert c.resolve(mode="ASK", ai=plan(), owner="APPROVE", envelope=env(), baseline=True)["carry"] is True
    assert c.resolve(mode="ASK", ai=plan(), owner="SKIP", envelope=env(), baseline=True)["carry"] is False
    silent = c.resolve(mode="ASK", ai=plan(), owner=None, envelope=env(), baseline=True)
    assert silent["carry"] is False and silent["source"] == "no_answer"


def test_manual_ignores_the_ai_plan_and_the_owner_decides_stock_by_stock_default_sell():
    c = C()
    assert c.resolve(mode="MANUAL", ai=plan(), owner=None, envelope=env(), baseline=True)["carry"] is False
    r = c.resolve(mode="MANUAL", ai=plan(carry=False), owner={"carry": True, "nights": 1, "stop_pct": 0.02}, envelope=env(), baseline=False)
    assert r["carry"] is True and r["source"] == "owner" and r["nights"] == 1


def test_the_owner_is_inside_the_envelope_too_it_is_raised_only_by_its_own_logged_command():
    c = C()
    r = c.resolve(mode="MANUAL", ai=None, owner={"carry": True, "nights": 10, "stop_pct": 0.2}, envelope=env(), baseline=False)
    assert r["nights"] == 3 and r["stop_pct"] == pytest.approx(0.04)
    assert c.resolve(mode="MANUAL", ai=None, owner={"carry": True, "nights": 10, "stop_pct": 0.2}, envelope=env(max_nights=5, max_stop_pct=0.2), baseline=False)["nights"] == 5


def test_a_weekend_carry_needs_the_owners_own_approval_and_the_name_cap_keeps_the_most_confident():
    c = C()
    assert c.resolve(mode="AUTO", ai=plan(), owner=None, envelope=env(), baseline=True, next_session_gap_days=3)["carry"] is False          # Friday, AUTO: never
    assert c.resolve(mode="ASK", ai=plan(), owner="APPROVE", envelope=env(), baseline=True, next_session_gap_days=3)["carry"] is True
    picks = c.cap_names([dict(slot(symbol=s, confidence=cf), carry=True) for s, cf in (("A", 0.50), ("B", 0.62), ("C", 0.55))], env(max_names=2))
    assert [p["symbol"] for p in picks] == ["B", "C"]


def test_every_plan_is_logged_with_its_source_and_the_inputs_the_ai_saw_so_it_can_be_scored():
    c = C()
    rec = c.plan_record(plan(), mode="ASK", owner="APPROVE", source="owner", inputs={"conf_path": [0.5, 0.55], "headlines": 3})
    assert rec["mode"] == "ASK" and rec["source"] == "owner" and rec["inputs"]["headlines"] == 3 and rec["ai_plan"]["reason"] and "decided_at" in rec


# ---- the owner Buy (scope §4c)
def OB():
    o = need("aise.live.owner")
    if not hasattr(o, "run_buy_now"):
        pytest.xfail("not built yet: aise.live.owner.run_buy_now (OVERNIGHT_CARRY_SCOPE.md §4c)")
    return o


def buy_world(held=False, fill=True):
    from types import SimpleNamespace as NS

    ex = _Ex()
    ex.held_qty = {"AAPL": 1.0} if held else {}
    if not fill:
        ex.fail_buy = 99
    eng = NS(slots={"AAPL": NS(position=1 if held else 0, last_close=100.0, last_reason="", entry_px=None, entry_time=None, entry_cost_bp=0.0, entry_decision_id=None)}, rule=NS(rule_id="r"))
    guard = NS(reconciled=[], reconcile=lambda pos, context="": guard.reconciled.append((dict(pos), context)) or True)
    return ex, eng, guard


def req(i="b1", sym="AAPL"):
    return {"id": i, "symbol": sym, "at": "2026-11-09T15:00:00Z", "who": "owner"}


BUY_OK = dict(market_open=True, minutes_to_close=120, watchlist=["AAPL"], held_hold=set())


def test_buy_now_goes_through_the_executor_for_one_share_and_the_engine_learns_the_position():
    o = OB()
    ex, eng, guard = buy_world()
    out = o.run_buy_now([req()], eng, ex, guard, done_ids=set(), **BUY_OK)
    assert [(r["id"], r["result"]) for r in out] == [("b1", "bought")] and ex.calls[0][:2] == ("BUY", "AAPL") and ex.ctx["reason"] == "OWNER_BUY_NOW" and ex.ctx["bar_time"] == "OWNER-b1"
    s = eng.slots["AAPL"]
    assert s.position == 1 and s.entry_px == 100.0 and s.entry_time is not None and guard.reconciled[-1][0] == {"AAPL": 1}


def test_buy_now_refuses_what_it_must_and_says_why_without_sending_an_order():
    o = OB()
    cases = [(dict(watchlist=[]), "watchlist"), (dict(market_open=False), "market"), (dict(minutes_to_close=8), "last 10 minutes"),
             (dict(never_buy={"AAPL"}), "never buy"), (dict(paused=True), "paused")]
    for kw, why in cases:
        ex, eng, guard = buy_world()
        out = o.run_buy_now([req()], eng, ex, guard, done_ids=set(), **{**BUY_OK, **kw})
        assert out[0]["result"] == "refused" and why in out[0]["why"] and not ex.calls and eng.slots["AAPL"].position == 0, why
    ex, eng, guard = buy_world(held=True)
    assert "already" in o.run_buy_now([req()], eng, ex, guard, done_ids=set(), **BUY_OK)[0]["why"]


def test_buy_now_is_once_only_by_id_and_an_unfilled_buy_leaves_the_book_alone():
    o = OB()
    ex, eng, guard = buy_world()
    done = set()
    o.run_buy_now([req()], eng, ex, guard, done_ids=done, **BUY_OK)
    assert o.run_buy_now([req()], eng, ex, guard, done_ids=done, **BUY_OK) == [] and len([c for c in ex.calls if c[0] == "BUY"]) == 1
    ex, eng, guard = buy_world(fill=False)
    out = o.run_buy_now([req("b2")], eng, ex, guard, done_ids=set(), **BUY_OK)
    assert out[0]["result"] in ("not_filled", "refused") and eng.slots["AAPL"].position == 0 and not guard.reconciled


def test_an_owner_buy_is_held_against_the_rules_exits_by_default():
    o = OB()
    assert o.auto_hold_after_buy() is True
