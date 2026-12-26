"""The independent auditor (src/aise/auditor.py), tested the way the engine was: build a clean log with the REAL engine,
guard and executor (fake broker, no network), then plant one mistake at a time and require the auditor to flag it.

Planted-mistake detection rate is reported by `scripts/integrity_snapshot.py` (tests named *planted_mistake*)."""
import copy
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from aise import auditor
from aise.auditor import audit_run, expected_decision
from aise.clock import SimClock
from aise.costs.schedule import CostSchedule
from aise.engine import rules as R
from aise.engine.breakers import BreakerLimits, Breakers
from aise.engine.event_engine import EventEngine
from aise.engine.rules import Rule
from aise.engine.vectorized import ENTRY_CUTOFF_BEFORE_CLOSE, FORCED_EXIT_BEFORE_CLOSE
from aise.eventlog import EventLog, read_log
from aise.hashing import canonical_json, sha256_json
from aise.live.guard import GuardLimits, OrderGuard
from aise.live.runner import DEADLINE_S, LiveExecutor, DryExecutor, engine_positions, eod_flatten

ET = "America/New_York"
DAY = date(2026, 11, 5)
WATCH = ["AAPL", "MSFT"]


def utc(s):
    return pd.Timestamp(s, tz="UTC") if isinstance(s, str) else s


def session_fn(day):
    base = pd.Timestamp(day).tz_localize(ET)
    return base.replace(hour=9, minute=30).tz_convert("UTC"), base.replace(hour=16).tz_convert("UTC")


OPEN, CLOSE = session_fn(DAY)


def price(sym, i):
    """Day bar i (0..77). AAPL jumps up at 25 and down at 40 (buy then sell); MSFT jumps up at 70 (buys late, held into the end-of-day flatten)."""
    if sym == "AAPL":
        return 100.0 if i < 25 else (105.0 if i < 40 else 95.0)
    return 200.0 if i < 70 else 205.0


def day_rows(sym, day):
    o, _ = session_fn(day)
    rows = []
    for i in range(78):
        p = price(sym, i) if day == DAY else (100.0 if sym == "AAPL" else 200.0)
        t = o + pd.Timedelta(minutes=5 * i)
        rows.append({"t": t.isoformat().replace("+00:00", "Z"), "o": p, "h": p + 0.1, "l": p - 0.1, "c": p})
    return rows


def make_bars_fn(revise=None):
    def fn(symbols, start, end):
        out = {}
        for s in symbols:
            rows = day_rows(s, DAY - timedelta(days=1)) + day_rows(s, DAY)
            if revise:
                rows = revise(s, rows)
            out[s] = [r for r in rows if pd.Timestamp(start) <= pd.Timestamp(r["t"]) <= pd.Timestamp(end)]
        return out
    return fn


class FakeBroker:
    """Broker that keeps a real order book, so the auditor's cross-check has something to compare to."""

    def __init__(self, clock, run_id):
        self.clock, self.run_id, self.book, self.pos, self.n = clock, run_id, [], {}, 0
        self.px: dict = {}
        self.a = SimpleNamespace(cancel_order=lambda oid: None, get_order=lambda oid: {"status": "canceled"})

    def quote_full(self, s):
        return self.px[s] - 0.01, self.px[s] + 0.01, self.clock.now()

    def positions(self):
        return [{"symbol": s, "qty": str(q)} for s, q in self.pos.items() if q]

    def open_orders(self):
        return []

    def orders(self, status="open", limit=500, after=None):
        return copy.deepcopy(self.book)

    def marketable_limit(self, s, side, qty):
        self.n += 1
        p = self.px[s]
        o = {"id": f"ord{self.n}", "client_order_id": f"SANDBOX-{self.run_id}-{s}-{self.n:08d}", "symbol": s, "side": side, "qty": str(qty),
             "filled_qty": str(qty), "filled_avg_price": f"{p:.2f}", "status": "filled", "submitted_at": self.clock.now().isoformat().replace("+00:00", "Z")}
        self.book.append(o)
        self.pos[s] = self.pos.get(s, 0) + (qty if side == "buy" else -qty)
        return SimpleNamespace(order_id=o["id"], client_order_id=o["client_order_id"], symbol=s, side=side, qty=qty, notional=p * qty, limit_price=p,
                               fill_price=p, status="filled", submitted_at=o["submitted_at"], filled_at=o["submitted_at"], quote_bid=p - 0.01, quote_ask=p + 0.01,
                               realized_half_spread_bp=0.5, slippage_vs_mid_bp=0.5, raw={"symbol": s, "side": side})

    def market_exit(self, s):
        return self.marketable_limit(s, "sell", self.pos.get(s, 1.0))

    def cancel_all(self):
        return 0

    def flatten(self):
        out = list(self.pos)
        self.pos = {}
        return out


def build_run(root: Path, *, rule="ma_5_20", dry=False, warmup=True, regime_book=None, owner_sell=None, broker_cls=None, at_close=None):
    run_id = ("sandbox_dry_" if dry else "sandbox_") + "20261105T142500Z"
    clock = SimClock(datetime(2026, 11, 5, 14, 20, tzinfo=timezone.utc))
    log = EventLog(run_id, clock, root=root, code_hash_value="x", fsync=False)
    console = EventLog("console", clock, root=root, code_hash_value="x", fsync=False)
    broker = (broker_cls or FakeBroker)(clock, run_id)
    br = Breakers(BreakerLimits(), clock)
    ex = DryExecutor(br, log, 1.0, quote_fn=broker.quote_full) if dry else LiveExecutor(broker, br, log, 1.0)
    br.on_trip = ex.on_trip
    guard = OrderGuard(log, clock, GuardLimits(), declared_qty=1.0, watchlist=lambda: WATCH, console_status=lambda: "RUNNING", book=ex.book,
                       broker=None if dry else broker, on_violation=lambda n, d: br.trip(n, "every critical check passes", d))
    ex.guard = guard
    eng = EventEngine(R.by_id(rule), track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, breakers=br, executor=ex, live=True)
    if regime_book is not None:
        eng.context_fn = regime_book.context     # market mood on every decision, as in the live runner
    t = lambda h, m, s=0: datetime(2026, 11, 5, h, m, s, tzinfo=timezone.utc)  # noqa: E731
    clock.advance_to(t(14, 25))
    cfg = {"rule": rule, "qty": 1.0, "dry_run": dry, "poll": 20.0, "warmup_days": 5, "deadline_s": DEADLINE_S, "limits": BreakerLimits().__dict__, "guard": GuardLimits().__dict__}
    log.write("run", {"mode": "live_paper", "track": "sandbox", "config": cfg, "declaration_hash": "d", "tag": "SANDBOX"})
    log.write("health", {"stage": "runner_started", "status": "STOPPED", "dry_run": dry, "message": "waiting for operator START"})
    log.write("health", {"stage": "operator_state", "status": "STOPPED", "watchlist": []})
    clock.advance_to(t(14, 26))
    console.write("operator", {"command": "WATCHLIST_SET", "who": "operator", "params": {"symbols": WATCH}, "result": "ok"})
    clock.advance_to(t(14, 27))
    console.write("operator", {"command": "START", "who": "operator", "params": {}, "result": "ok"})
    clock.advance_to(t(14, 27, 20))
    log.write("health", {"stage": "operator_state", "status": "RUNNING", "watchlist": WATCH})
    if warmup:  # the runner's warm-up: yesterday's finalized bars through the engine, no log, no orders
        saved = (eng.log, eng.executor, eng.breakers, eng.on_decision)
        eng.log = eng.executor = eng.breakers = eng.on_decision = None
        prev = DAY - timedelta(days=1)
        for i in range(78):
            bt = session_fn(prev)[0] + pd.Timedelta(minutes=5 * i)
            eng.process_bar(bt + pd.Timedelta(minutes=5, seconds=30), bt, {s: tuple(day_rows(s, prev)[i][k] for k in "ohlc") for s in WATCH})
        eng.log, eng.executor, eng.breakers, eng.on_decision = saved
    for i in range(75):  # bars through the 15:40 ET bar; the runner then flattens at 15:57
        bt = OPEN + pd.Timedelta(minutes=5 * i)
        avail = bt + pd.Timedelta(minutes=5, seconds=30)
        clock.advance_to((avail + pd.Timedelta(seconds=2)).to_pydatetime())
        for s in WATCH:
            broker.px[s] = price(s, i)
        eng.process_bar(avail, bt, {s: tuple(day_rows(s, DAY)[i][k] for k in "ohlc") for s in WATCH})
        guard.reconcile(engine_positions(eng), context="after_bars")
        log.write("health", {"stage": "bar_processed", "bar_time": str(bt), "symbols": 2, "latency_ms": 5.0, "deadline_missed": False, "halted": False})
        if owner_sell is not None and not owner_sell.get("done") and ex.held_qty:       # the owner presses Sell now on the first stock held (tests/test_owner_live.py)
            from aise.live.owner import run_sell_now

            sym = sorted(ex.held_qty)[0]
            call = {"command": "OWNER_CALL", "who": "operator", "params": {"call": "SELL_NOW", "symbol": sym, "id": "t1"}, "result": "ok"}
            if owner_sell.get("call", True) and not owner_sell.get("call_after"):
                console.write("operator", call)
            res = run_sell_now([{"id": "t1", "symbol": sym}], eng, ex, guard, done_ids=set(), market_open=True, day=DAY.isoformat())
            owner_sell.update(done=True, symbol=sym, result=res)
            if owner_sell.get("call") and owner_sell.get("call_after"):
                clock.advance_to(clock.now() + timedelta(seconds=30))
                console.write("operator", call)
    if at_close is not None:          # the overnight carry's close (tests/test_overnight_carry_audit.py)
        at_close(eng, ex, guard, log, broker, clock)
        return run_id, broker
    clock.advance_to(t(20, 57))
    out = eod_flatten(eng, ex, guard, DAY.isoformat())
    log.write("health", {"stage": "eod_flatten", **out, "orders_today": br.state.orders_today})
    return run_id, broker


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    root = tmp_path_factory.mktemp("clean")
    run_id, broker = build_run(root)
    return root, run_id, broker


def audit(root, run_id, broker, **kw):
    args = dict(root=root, bars_fn=make_bars_fn(), broker=broker, session_fn=session_fn, registry_db=root / "none.sqlite",
                now=CLOSE + timedelta(hours=1), write=False)
    args.update(kw)
    return audit_run(run_id, **args)


def bad(res, floor="high"):
    keep = auditor.SEVERITIES[: auditor.SEVERITIES.index(floor) + 1]
    return [f for f in res["findings"] if f["severity"] in keep]


# ---------------------------------------------------------------- the clean run ----------------------------------------------------

def test_clean_run_has_the_expected_trades(clean):
    root, run_id, broker = clean
    execs = [r["payload"] for r in read_log(root / run_id / "events.jsonl") if r["record_type"] == "execution"]
    assert [(e["symbol"], e["side"], e["reason"]) for e in execs] == [("AAPL", "BUY", "SIGNAL"), ("AAPL", "SELL", "EXIT_RULE"), ("MSFT", "BUY", "SIGNAL"), ("MSFT", "SELL", "EOD_FLATTEN")]


def test_clean_run_passes_with_no_high_findings_and_every_check_exercised(clean):
    root, run_id, broker = clean
    res = audit(root, run_id, broker)
    assert res["verdict"] == "PASS" and not bad(res), bad(res)
    must_run = ["hash_chain", "log_sequence", "decision_signal_matches_recompute", "decision_action_matches_recompute", "exec_symbol_is_intended", "exec_qty_within_intent",
                "exec_has_decision", "exec_has_passed_pretrade_check", "exec_has_posttrade_check", "exec_within_session", "entry_not_in_last_10_minutes",
                "console_state_at_order", "no_buy_while_holding", "sell_not_more_than_held", "position_before_matches_ledger", "one_order_per_symbol_per_bar",
                "limit_orders_per_day", "limit_gross_exposure", "limit_order_notional", "start_pressed_after_run_began", "logged_order_at_broker",
                "no_foreign_orders", "broker_flat_by_orders", "broker_flat_after_close", "entry_on_fresh_trigger"]
    never = [c for c in must_run if res["checks"].get(c, {}).get("tested", 0) == 0]
    assert not never, f"checks that never ran on a clean log: {never}"
    assert res["stats"]["decisions_recomputed"] == 150 and res["stats"]["orders"] == 4


@pytest.mark.parametrize("rule", ["ma_5_20", "mom_5_5", "chan_10", "rev_5_1"])
def test_clean_run_recompute_matches_for_stateless_and_hold_period_rules(tmp_path, rule):
    run_id, broker = build_run(tmp_path, rule=rule)
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] == "PASS" and not bad(res), bad(res)
    assert res["checks"]["decision_signal_matches_recompute"]["failed"] == 0


def test_clean_dry_run_passes_and_probes_for_stray_orders(tmp_path):
    run_id, broker = build_run(tmp_path, dry=True)
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] == "PASS" and not bad(res), bad(res)
    assert res["checks"]["dry_run_sent_nothing"]["tested"] >= 1 and "logged_order_at_broker" not in res["checks"]


def test_auditor_never_writes_to_the_run_log_and_writes_its_reports(clean, tmp_path):
    root, run_id, broker = clean
    p = root / run_id / "events.jsonl"
    before = p.read_bytes()
    out = tmp_path / run_id
    out.mkdir()
    (out / "events.jsonl").write_bytes(before)
    res = audit_run(run_id, root=tmp_path, bars_fn=make_bars_fn(), broker=broker, session_fn=session_fn, registry_db=tmp_path / "none.sqlite", now=CLOSE + timedelta(hours=1))
    assert (out / "events.jsonl").read_bytes() == before
    saved = json.loads((out / "audit.json").read_text())
    assert saved["verdict"] == res["verdict"] and saved["log"]["n_records"] == len(before.splitlines())
    md = (out / "audit.md").read_text()
    assert md.startswith(f"# Audit of `{run_id}`") and "PASS" in md


def test_missing_bars_or_broker_is_reported_not_silently_passed(clean):
    root, run_id, broker = clean

    def boom(*a):
        raise RuntimeError("network down")

    res = audit(root, run_id, broker, bars_fn=boom)
    assert any(f["check"] == "decision_recompute" and f["severity"] == "high" for f in res["findings"])
    res = audit(root, run_id, SimpleNamespace(orders=boom, positions=boom))
    assert any(f["check"] == "broker_cross_check" and f["severity"] == "high" for f in res["findings"])


def test_vendor_revision_of_a_bar_is_medium_not_a_decision_error(clean):
    root, run_id, broker = clean

    def revise(sym, rows):
        for r in rows:
            if sym == "AAPL" and r["t"].startswith("2026-11-05T16:30"):  # 11:30 ET, bar 12 of the day, flat region: a revised close the vendor changed later
                r["c"] = r["c"] * 1.01
        return rows

    res = audit(root, run_id, broker, bars_fn=make_bars_fn(revise))
    assert not bad(res) and any(f["check"] == "decision_bar_matches_refetch" and f["severity"] == "medium" for f in res["findings"])


# ---------------------------------------------------------------- the auditor's second implementation equals the engine's ---------------

def test_constants_and_defaults_match_the_live_system():
    assert auditor.ENTRY_CUTOFF == ENTRY_CUTOFF_BEFORE_CLOSE and auditor.FORCED_EXIT == FORCED_EXIT_BEFORE_CLOSE
    assert auditor.DEFAULT_LIMITS == {k: getattr(BreakerLimits(), k) for k in auditor.DEFAULT_LIMITS}
    assert auditor.DEFAULT_GUARD == {"max_order_notional": GuardLimits().max_order_notional} and auditor.DEFAULT_DEADLINE_S == DEADLINE_S


@pytest.mark.parametrize("sig", [0, 1])
@pytest.mark.parametrize("pos", [0, 1])
def test_expected_decision_equals_the_engines_decision_at_every_session_boundary(tmp_path, sig, pos):
    stub = Rule("stub", "stub", {}, "", fn=lambda o, h, l, c: np.full(len(c), sig), warmup=0)
    for minutes_before_close in (30, 20, 15, 10, 5):
        t = CLOSE - pd.Timedelta(minutes=minutes_before_close)
        clock = SimClock(datetime(2026, 11, 5, 22, 0, tzinfo=timezone.utc))
        log = EventLog(f"x{sig}{pos}{minutes_before_close}", clock, root=tmp_path, code_hash_value="x", fsync=False)
        eng = EventEngine(stub, track="5min", schedule=CostSchedule.flat(3.0), clock=clock, log=log, live=True)
        eng._slot("AAPL").position = pos
        eng.process_bar(t + pd.Timedelta(minutes=5, seconds=30), t, {"AAPL": (100.0, 100.1, 99.9, 100.0)})
        d = next(r["payload"] for r in read_log(log.path) if r["record_type"] == "decision")
        assert (d["signal"], d["action"], d["reason_code"]) == expected_decision(sig, pos, t, CLOSE), (sig, pos, minutes_before_close)


# ---------------------------------------------------------------- planted mistakes: each must be flagged ----------------------------------

def rewrite(path: Path, recs: list[dict], rechain=True):
    prev = ""
    lines = []
    for i, r in enumerate(recs):
        if rechain:
            r = {k: v for k, v in r.items() if k != "content_hash"}
            r["seq"], r["prev_hash"] = i, prev
            r["content_hash"] = sha256_json(r)
            prev = r["content_hash"]
        lines.append(canonical_json(r))
    path.write_text("\n".join(lines) + "\n")


def first(recs, rtype, pred=lambda p: True, n=0):
    return [r for r in recs if r["record_type"] == rtype and pred(r["payload"])][n]


def shift(rec, field, seconds=None, to=None):
    rec[field] = to if to else (pd.Timestamp(rec[field]) + pd.Timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def first_buy(recs):
    return first(recs, "execution", lambda p: p["side"] == "BUY" and p["symbol"] == "AAPL")


def decision_of(recs, ex):
    return first(recs, "decision", lambda p: True) if False else next(r for r in recs if r["record_id"] == ex["payload"]["decision_id"])


def p_tamper(recs, ctx):
    first(recs, "decision")["payload"]["action"] = "BUY"          # edit without re-chaining
    ctx["rechain"] = False


def p_wrong_symbol(recs, ctx):
    first_buy(recs)["payload"]["symbol"] = "MSFT"


def p_overfill(recs, ctx):
    first_buy(recs)["payload"]["qty"] = 5.0


def p_no_check(recs, ctx):
    e = first_buy(recs)
    recs.remove(next(r for r in recs if r["record_type"] == "check" and r["payload"]["stage"] == "pre_trade" and r["payload"]["decision_id"] == e["payload"]["decision_id"]))


def p_failed_check_then_order(recs, ctx):
    e = first_buy(recs)
    c = next(r for r in recs if r["record_type"] == "check" and r["payload"]["stage"] == "pre_trade" and r["payload"]["decision_id"] == e["payload"]["decision_id"])
    c["payload"]["passed"] = False
    c["payload"]["checks"][0]["ok"] = False


def p_lying_check(recs, ctx):
    first(recs, "check", lambda p: p["stage"] == "pre_trade")["payload"]["checks"][0]["ok"] = False     # sub-check failed, record still says passed


def p_double_buy(recs, ctx):
    e = first_buy(recs)
    recs.insert(recs.index(e) + 1, copy.deepcopy(e))


def p_signal_disagrees(recs, ctx):
    decision_of(recs, first_buy(recs))["payload"]["signal"] = 0


def p_hold_decision_wrong(recs, ctx):
    first(recs, "decision", lambda p: p["symbol"] == "AAPL" and p["action"] == "HOLD")["payload"]["signal"] = 1


def p_no_decision(recs, ctx):
    recs.remove(decision_of(recs, first_buy(recs)))


def p_action_mismatch(recs, ctx):
    decision_of(recs, first_buy(recs))["payload"]["action"] = "SELL"


def p_late_entry_wall_time(recs, ctx):
    e = first(recs, "execution", lambda p: p["side"] == "BUY" and p["symbol"] == "MSFT")
    shift(e, "committed_at", to="2026-11-05T20:52:00Z")


def p_order_after_close(recs, ctx):
    e = first(recs, "execution", lambda p: p["side"] == "SELL" and p["symbol"] == "AAPL")
    shift(e, "committed_at", to="2026-11-05T21:05:00Z")


def p_started_before_start(recs, ctx):
    ctx["console"] = [r for r in ctx["console"] if r["payload"]["command"] != "START"]
    run_state = [r for r in recs if r["record_type"] == "health" and r["payload"].get("stage") == "operator_state"]
    for r in run_state:
        r["payload"]["status"] = "STOPPED"


def p_start_predates_run(recs, ctx):
    shift(next(r for r in ctx["console"] if r["payload"]["command"] == "START"), "committed_at", to="2026-11-05T14:10:00Z")


def p_limit_exceeded(recs, ctx):
    first(recs, "run")["payload"]["config"]["limits"]["max_orders_per_day"] = 2


def p_traded_on_late_bar(recs, ctx):
    bar = decision_of(recs, first_buy(recs))["payload"]["bar_time"]     # the runner got to this whole bar 400 s after it was available
    for d in recs:
        if d["record_type"] == "decision" and d["payload"]["bar_time"] == bar:
            shift(d, "committed_at", seconds=400)


def p_lookahead(recs, ctx):
    d = first(recs, "decision")
    shift(d, "available_at", to=(pd.Timestamp(d["payload"]["bar_time"]) + pd.Timedelta(minutes=1)).isoformat().replace("+00:00", "Z"))


def p_premarket_decision(recs, ctx):
    first(recs, "decision")["payload"]["bar_time"] = "2026-11-05 13:00:00+00:00"


def p_unexplained_decision(recs, ctx):
    e = first_buy(recs)
    for r in list(recs):
        if (r["record_type"] in ("execution", "check") and r["payload"].get("decision_id") == e["payload"]["decision_id"]):
            recs.remove(r)


def p_position_before_wrong(recs, ctx):
    first(recs, "decision", lambda p: p["symbol"] == "AAPL" and p["action"] == "HOLD")["payload"]["position_before"] = 1


def p_duplicate_decision(recs, ctx):
    d = first(recs, "decision")
    recs.insert(recs.index(d) + 1, copy.deepcopy(d))


def p_critical_failure_not_halted(recs, ctx):
    c = first(recs, "check", lambda p: p["stage"] == "post_trade")
    c["payload"]["passed"] = False
    c["payload"]["checks"][0].update(ok=False, severity="critical")


def b_order_missing_at_broker(broker):
    broker.book.pop(0)


def b_unlogged_order_with_our_prefix(broker):
    o = copy.deepcopy(broker.book[0])
    o.update(id="ordX", client_order_id=f"SANDBOX-{broker.run_id}-AAPL-ghost000", submitted_at="2026-11-05T17:00:00Z")
    broker.book.append(o)


def b_foreign_order_while_live(broker):
    o = copy.deepcopy(broker.book[0])
    o.update(id="ordY", client_order_id="somebody-elses-order", symbol="TSLA", side="buy", filled_qty="0", submitted_at="2026-11-05T17:00:00Z")
    broker.book.append(o)


def b_exit_never_filled_at_broker(broker):
    next(o for o in broker.book if o["symbol"] == "AAPL" and o["side"] == "sell").update(filled_qty="0")


def b_broker_filled_more_than_logged(broker):
    broker.book[0].update(filled_qty="3")


def b_position_left_after_close(broker):
    broker.pos = {"AAPL": 1.0}


def b_broker_order_larger_than_intended(broker):
    broker.book[0].update(qty="9")


PLANTS = {
    # name: (log mutator, broker mutator, {check ids that must appear among the findings at the given minimum severity})
    "tampered_record": (p_tamper, None, {"hash_chain": "critical"}),
    "wrong_symbol_execution": (p_wrong_symbol, None, {"exec_symbol_is_intended": "critical"}),
    "executed_more_than_intended": (p_overfill, None, {"exec_qty_within_intent": "critical"}),
    "order_without_a_check": (p_no_check, None, {"exec_has_passed_pretrade_check": "critical"}),
    "order_after_failed_check": (p_failed_check_then_order, None, {"exec_has_passed_pretrade_check": "critical"}),
    "check_record_that_lies": (p_lying_check, None, {"check_record_consistent": "critical"}),
    "two_buys_in_one_bar": (p_double_buy, None, {"one_order_per_symbol_per_bar": "critical", "no_buy_while_holding": "critical"}),
    "executed_decision_disagrees_with_bars": (p_signal_disagrees, None, {"decision_signal_matches_recompute": "critical"}),
    "hold_decision_disagrees_with_bars": (p_hold_decision_wrong, None, {"decision_signal_matches_recompute": "high"}),
    "order_without_a_decision": (p_no_decision, None, {"exec_has_decision": "critical"}),
    "order_side_differs_from_decision": (p_action_mismatch, None, {"exec_matches_decision_action": "critical"}),
    "entry_in_last_ten_minutes": (p_late_entry_wall_time, None, {"entry_wall_time_before_cutoff": "critical"}),
    "order_after_the_close": (p_order_after_close, None, {"exec_within_session": "critical"}),
    "traded_before_start_was_pressed": (p_started_before_start, None, {"console_state_at_order": "critical"}),
    "start_left_over_from_earlier_session": (p_start_predates_run, None, {"start_pressed_after_run_began": "high"}),
    "order_count_over_the_limit": (p_limit_exceeded, None, {"limit_orders_per_day": "critical"}),
    "traded_on_a_late_bar": (p_traded_on_late_bar, None, {"no_trade_on_late_bar": "critical"}),
    "decision_before_bar_closed": (p_lookahead, None, {"decision_after_bar_close": "critical"}),
    "decision_on_premarket_bar": (p_premarket_decision, None, {"decision_in_regular_session": "high"}),
    "decision_to_trade_left_no_order_or_reason": (p_unexplained_decision, None, {"decision_has_order_or_reason": "high"}),
    "decision_position_disagrees_with_orders": (p_position_before_wrong, None, {"position_before_matches_ledger": "high"}),
    "bar_decided_twice": (p_duplicate_decision, None, {"decision_unique_per_bar": "high"}),
    "critical_failure_with_no_halt": (p_critical_failure_not_halted, None, {"critical_check_failure_halted": "critical"}),
    "logged_order_missing_at_broker": (None, b_order_missing_at_broker, {"logged_order_at_broker": "critical"}),
    "broker_order_with_our_id_not_in_log": (None, b_unlogged_order_with_our_prefix, {"broker_order_in_log": "critical"}),
    "foreign_order_while_running": (None, b_foreign_order_while_live, {"no_foreign_orders": "critical"}),
    "exit_logged_but_not_filled_at_broker": (None, b_exit_never_filled_at_broker, {"broker_fill_matches_log": "critical", "broker_flat_by_orders": "critical"}),
    "broker_filled_more_than_the_log_says": (None, b_broker_filled_more_than_logged, {"broker_fill_matches_log": "critical"}),
    "broker_holds_a_position_after_close": (None, b_position_left_after_close, {"broker_flat_after_close": "critical"}),
    "broker_order_larger_than_intended": (None, b_broker_order_larger_than_intended, {"broker_order_within_intent": "critical"}),
}


@pytest.mark.parametrize("name", list(PLANTS))
def test_planted_mistake_is_caught(clean, tmp_path, name):
    root, run_id, broker = clean
    log_mut, broker_mut, expect = PLANTS[name]
    d = tmp_path / run_id
    d.mkdir()
    recs = [json.loads(l) for l in (root / run_id / "events.jsonl").read_text().splitlines()]
    console = [json.loads(l) for l in (root / "console" / "events.jsonl").read_text().splitlines()]
    ctx = {"rechain": True, "console": console}
    if log_mut:
        log_mut(recs, ctx)
    rewrite(d / "events.jsonl", recs, rechain=ctx["rechain"])
    (tmp_path / "console").mkdir()
    rewrite(tmp_path / "console" / "events.jsonl", ctx["console"])
    b = copy.deepcopy(broker)
    if broker_mut:
        broker_mut(b)
    res = audit_run(run_id, root=tmp_path, bars_fn=make_bars_fn(), broker=b, session_fn=session_fn, registry_db=tmp_path / "none.sqlite",
                    now=CLOSE + timedelta(hours=1), write=False)
    for cid, sev in expect.items():
        rank = auditor.SEVERITIES.index
        hits = [f for f in res["findings"] if f["check"] == cid and rank(f["severity"]) <= rank(sev)]
        assert hits, f"{name}: auditor did not flag {cid} at {sev}; findings: {[(f['severity'], f['check']) for f in res['findings']]}"
    if any(sev == "critical" for sev in expect.values()):
        assert res["verdict"] == "FAIL"


def test_planted_mistake_truncated_tail_is_caught_by_the_previous_audits_anchor(clean, tmp_path):
    root, run_id, broker = clean
    d = tmp_path / run_id
    d.mkdir()
    recs = [json.loads(l) for l in (root / run_id / "events.jsonl").read_text().splitlines()]
    rewrite(d / "events.jsonl", recs)
    (tmp_path / "console").mkdir()
    rewrite(tmp_path / "console" / "events.jsonl", [json.loads(l) for l in (root / "console" / "events.jsonl").read_text().splitlines()])
    kw = dict(root=tmp_path, bars_fn=make_bars_fn(), broker=copy.deepcopy(broker), session_fn=session_fn, registry_db=tmp_path / "none.sqlite", now=CLOSE + timedelta(hours=1))
    first_pass = audit_run(run_id, **kw)       # writes audit.json with the log's head
    assert first_pass["verdict"] == "PASS"
    rewrite(d / "events.jsonl", recs[:-4])     # the end of the log is cut and the chain is valid again
    second = audit_run(run_id, **kw)
    assert any(f["check"] == "log_anchor_from_previous_audit" and f["severity"] == "critical" for f in second["findings"]) and second["verdict"] == "FAIL"


def test_planted_mistake_dry_run_that_sent_an_order(tmp_path):
    run_id, broker = build_run(tmp_path, dry=True)
    broker.marketable_limit("AAPL", "buy", 1.0)          # the "dry" run actually reached the broker
    broker.book[-1]["submitted_at"] = "2026-11-05T17:00:00Z"
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] == "FAIL" and any(f["check"] == "dry_run_sent_nothing" for f in res["findings"])


def test_cli_exit_codes(monkeypatch, capsys):
    res = lambda crit: {"run_id": "r", "verdict": "FAIL" if crit else "PASS", "severity_counts": {"critical": crit, "high": 0, "medium": 0, "low": 0, "info": 0}, "findings": []}  # noqa: E731
    monkeypatch.setattr(auditor, "audit_run", lambda *a, **k: res(1))
    assert auditor.main(["r"]) == 1
    monkeypatch.setattr(auditor, "audit_run", lambda *a, **k: res(0))
    assert auditor.main(["r"]) == 0

    def missing(*a, **k):
        raise FileNotFoundError("nope")

    monkeypatch.setattr(auditor, "audit_run", missing)
    assert auditor.main(["r"]) == 2
