"""M5b pre-authorized TEST paper orders (R17.11): verify order placement, a fractional order,
a bracket order and a breaker-triggered cancel; measure realized half-spread and slippage.

Limits: paper only (guard asserted), <= $50 notional each, <= 10 orders in total, flat at the end,
every record tagged TEST and excluded from every evaluation result.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from aise.alpaca import Alpaca  # noqa: E402
from aise.clock import WallClock  # noqa: E402
from aise.costs.schedule import CostSchedule  # noqa: E402
from aise.data.universe import load_monthly_lists  # noqa: E402
from aise.datafeed import feed as data_feed  # noqa: E402
from aise.engine.breakers import BreakerLimits, Breakers  # noqa: E402
from aise.eventlog import EventLog  # noqa: E402
from aise.live.broker import PaperBroker  # noqa: E402
from aise.paths import DECLARATIONS, LOGS, RAW  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.secrets import assert_paper  # noqa: E402

MAX_NOTIONAL = 50.0
MAX_ORDERS = 10


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def pick_symbol(a: Alpaca) -> tuple[str, float, float]:
    """Cheapest-in-bp liquid name priced $20-50 from the latest monthly list (1 share <= $50)."""
    lists = load_monthly_lists()
    syms = lists[sorted(k for k, v in lists.items() if v)[-1]]
    q = a.latest_quotes(syms, feed=data_feed())
    best = None
    for s, qq in q.items():
        bid, ask = qq.get("bp"), qq.get("ap")
        if not bid or not ask or float(ask) <= float(bid):
            continue
        bid, ask = float(bid), float(ask)
        mid = (bid + ask) / 2
        if 20 <= ask <= 50:
            hs = (ask - bid) / 2 / mid * 1e4
            if best is None or hs < best[2]:
                best = (s, mid, hs)
    if best is None:
        raise SystemExit("no $20-50 symbol with a live quote")
    return best


def main():
    a = Alpaca()
    assert_paper(a.creds)
    if not a.clock().get("is_open"):
        raise SystemExit("market closed; TEST orders need a live session")
    clock = WallClock()
    run_id = f"test_orders_{datetime.now(tz=timezone.utc):%Y%m%dT%H%M%SZ}"
    reg = Registry()
    evlog = EventLog(run_id, clock, root=LOGS)
    reg.add_run(run_id, mode="live_paper", track="sandbox", tag="TEST", code_hash=evlog.code_hash,
                config={"max_notional": MAX_NOTIONAL, "max_orders": MAX_ORDERS}, declaration_hash=reg.declaration_hash("EXPERIMENT_01.md"),
                note="R17.11 pre-authorized plumbing test; excluded from every evaluation")
    sched_p = RAW / "quotes" / "schedule_measured.json"
    schedule = CostSchedule.load(sched_p) if sched_p.exists() else CostSchedule.flat(3.0)
    broker = PaperBroker(a, run_id=run_id, tag="TEST")
    assert len(broker.positions()) == 0 and len(broker.open_orders()) == 0, "account must be flat before the test"

    sym, mid, hs = pick_symbol(a)
    log(f"symbol {sym} mid {mid:.2f} quoted half-spread {hs:.2f} bp")
    now = pd.Timestamp.now(tz="UTC")
    modeled = float(schedule.per_bar_bp([mid], pd.DatetimeIndex([now]), "5min")[0])
    results = []

    def rec(step, f, extra=None):
        d = {"step": step, "symbol": f.symbol, "side": f.side, "qty": f.qty, "status": f.status, "limit": f.limit_price, "fill": f.fill_price,
             "bid": f.quote_bid, "ask": f.quote_ask, "realized_half_spread_bp": f.realized_half_spread_bp, "slippage_vs_mid_bp": f.slippage_vs_mid_bp,
             "modeled_half_spread_bp": modeled, "client_order_id": f.client_order_id, **(extra or {})}
        results.append(d)
        evlog.write("execution", {"decision_id": None, "side": f.side.upper(), "qty": f.qty, "order_type": step, "status": f.status, "tag": "TEST",
                                  "symbol": f.symbol, "order_id": f.order_id, "client_order_id": f.client_order_id, "limit_price": f.limit_price,
                                  "fill_price": f.fill_price, "fill_time": f.filled_at, "quote_bid": f.quote_bid, "quote_ask": f.quote_ask,
                                  "realized_half_spread_bp": f.realized_half_spread_bp, "slippage_vs_mid_bp": f.slippage_vs_mid_bp,
                                  "modeled_half_spread_bp": modeled, "broker_raw": f.raw})
        log(f"  {step}: {f.side} {f.qty} {f.symbol} status={f.status} fill={f.fill_price} limit={f.limit_price} slip={f.slippage_vs_mid_bp}")

    # 1-2: marketable limit round trip, 1 share
    rec("marketable_limit_buy", broker.marketable_limit(sym, "buy", 1))
    time.sleep(2)
    rec("marketable_limit_sell", broker.marketable_limit(sym, "sell", 1))
    # 3-4: fractional notional $20 round trip
    rec("fractional_notional_buy", broker.notional_market(sym, "buy", 20.0))
    time.sleep(2)
    pos = {p["symbol"]: p for p in broker.positions()}
    if sym in pos:
        rec("fractional_close_position", _close(broker, sym, "fractional_close"), {"qty_held": pos[sym]["qty"]})
    # 5: bracket order (1 share, +1% / -1%); the legs rest as open orders
    rec("bracket_buy", broker.bracket_buy(sym, 1))
    time.sleep(2)
    # 6: a resting limit far below the market (will not fill)
    rec("resting_limit_buy", broker.resting_limit_buy(sym, 1, pct_below=20.0))
    open_before = len(broker.open_orders())
    log(f"  open orders resting before the breaker test: {open_before} (bracket legs + resting limit)")

    # 7: breaker-triggered cancel + flatten: a runaway-order simulation against the real breakers
    cancelled = {"n": None, "flat": None}

    def on_trip(name, r):
        t0 = time.perf_counter()
        cancelled["n"] = broker.cancel_all()
        cancelled["flat"] = broker.flatten()
        r["halt_latency_ms"] = (time.perf_counter() - t0) * 1000
        evlog.write("breaker", {**r, "cancelled_open_orders": cancelled["n"], "flattened": str(cancelled["flat"])[:200], "tag": "TEST"})
        log(f"  breaker {name}: cancelled {cancelled['n']} open orders, flattened positions, {r['halt_latency_ms']:.0f} ms")

    br = Breakers(BreakerLimits(), clock, on_trip=on_trip)
    for i in range(50):  # simulated runaway loop: no real orders are sent, allow_order trips at the 21st
        if not br.allow_order(sym, mid):
            break
    assert br.state.halted, "breaker did not trip"
    time.sleep(3)
    pos_after = broker.positions()
    open_after = broker.open_orders()
    log(f"  after breaker: positions={len(pos_after)} open orders={len(open_after)}")
    if pos_after or open_after:
        broker.cancel_all(); broker.flatten(); time.sleep(3)
        pos_after, open_after = broker.positions(), broker.open_orders()
    flat = not pos_after and not open_after
    n_orders = len(broker.orders)
    summary = {"run_id": run_id, "symbol": sym, "orders_placed": n_orders, "max_orders": MAX_ORDERS, "flat_at_end": flat,
               "breaker_trip": br.state.halt_reason, "cancelled_by_breaker": cancelled["n"], "modeled_half_spread_bp": modeled,
               "quoted_half_spread_bp_at_pick": hs, "results": results}
    evlog.write("health", {"stage": "test_orders_done", **{k: v for k, v in summary.items() if k != "results"}})
    (DECLARATIONS / "M5B_TEST_ORDERS.md").write_text(_report(summary))
    log(f"done: {n_orders} orders, flat={flat}, report declarations/M5B_TEST_ORDERS.md")
    assert n_orders <= MAX_ORDERS and flat


def _close(broker, sym, step):
    o = broker.a.close_position(sym)
    time.sleep(2)
    o = broker._wait(o["id"]) if o and o.get("id") else o
    bid, ask = broker.quote(sym)
    return broker._record(o, sym, "sell", bid, ask, None)


def _report(s: dict) -> str:
    df = pd.DataFrame(s["results"])
    cols = [c for c in ("step", "side", "qty", "status", "bid", "ask", "limit", "fill", "realized_half_spread_bp", "slippage_vs_mid_bp", "modeled_half_spread_bp") if c in df.columns]
    lines = ["# M5b TEST orders (paper, pre-authorized by R17.11; excluded from every evaluation)", "",
             f"run_id: `{s['run_id']}` · symbol: {s['symbol']} · orders placed: {s['orders_placed']} (cap {s['max_orders']}) · flat at end: {s['flat_at_end']}",
             f"breaker trip: {s['breaker_trip']} → cancelled {s['cancelled_by_breaker']} open orders and flattened",
             f"modeled half-spread for this price/time bucket: {s['modeled_half_spread_bp']:.2f} bp · quoted at pick: {s['quoted_half_spread_bp_at_pick']:.2f} bp", "",
             df[cols].round(3).to_markdown(index=False), "",
             "Reading: slippage is fill vs quote mid at submission (bp); paper fills model no latency, queue or impact, so these are a lower bound on real cost (R17.8).",
             "Fractional orders are market orders at Alpaca (limit not allowed); bracket legs rest as open orders and were cancelled by the breaker test."]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
