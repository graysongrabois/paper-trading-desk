"""The independent auditor on a day that ends with a stock carried overnight (auditor.carry_exceptions): the real engine, guard and live
executor with the auditor's own fake broker, extended with a resting stop. A carried name with its stop resting audits clean; a kept position
with no carry decision, or a carried name whose stop is not resting, is CRITICAL."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aise.live.carry import close_sequence
from test_auditor import DAY, FakeBroker, audit, bad, build_run


class StopBroker(FakeBroker):
    def __init__(self, clock, run_id):
        super().__init__(clock, run_id)
        self.resting: dict = {}

    def protective_stop(self, symbol, qty, stop_px, wait_s=10.0):
        self.n += 1
        o = {"id": f"stop{self.n}", "client_order_id": f"SANDBOX-{self.run_id}-{symbol}-STOP", "symbol": symbol, "side": "sell", "type": "stop",
             "qty": str(qty), "filled_qty": "0", "status": "accepted", "stop_price": f"{stop_px:.2f}",
             "submitted_at": self.clock.now().isoformat().replace("+00:00", "Z")}
        self.book.append(o)
        self.resting[o["id"]] = o
        return {"ok": True, "id": o["id"], "price": stop_px, "status": "accepted"}

    def open_orders(self):
        return list(self.resting.values())

    def orders(self, status="open", limit=500, after=None):
        import copy
        return copy.deepcopy(list(self.resting.values()) if status == "open" else self.book)

    def close_except(self, keep):
        out = []
        for s, q in list(self.pos.items()):
            if q and s not in keep:
                out.append(self.marketable_limit(s, "sell", q))
        return out


def carry_close(decision=True, keep_stop=True):
    def at_close(eng, ex, guard, log, broker, clock):
        guard.allowed_resting = lambda: {v["id"] for v in ex.carry_stops.values()}
        clock.advance_to(datetime(2026, 11, 5, 20, 54, 30, tzinfo=timezone.utc))
        held = sorted(ex.held_qty)
        assert held == ["MSFT"], held                       # the fixture buys MSFT late and holds it into the close
        r = ex.place_carry_stop("MSFT", 199.0)
        if decision:
            log.write("health", {"stage": "carry_decision", "symbol": "MSFT", "carry": True, "why": "test", "source": "owner", "mode": "ASK",
                                 "nights": 1, "stop_pct": 0.03, "stop": ex.carry_stops.get("MSFT")})
        clock.advance_to(datetime(2026, 11, 5, 20, 57, tzinfo=timezone.utc))
        out = close_sequence(eng, ex, guard, DAY.isoformat(), approved={"MSFT"}, ledger_path=None, stops=ex.carry_stops)
        log.write("health", {"stage": "eod_flatten", **out})
        if not keep_stop:
            broker.resting.clear()                          # the stop vanished at the broker
    return at_close


def run(tmp_path, **kw):
    run_id, broker = build_run(tmp_path, broker_cls=StopBroker, at_close=carry_close(**kw))
    return audit(tmp_path, run_id, broker), broker


def findings(res, name):
    return [f for f in res["findings"] if f["check"] == name]


def test_a_carried_name_with_its_stop_resting_audits_clean(tmp_path):
    res, broker = run(tmp_path)
    assert broker.pos.get("MSFT") == 1.0 and broker.resting
    assert not bad(res), bad(res)
    for name in ("broker_flat_after_close", "carried_name_has_resting_stop", "broker_flat_by_orders", "carry_stop_is_a_protective_sell"):
        assert res["checks"][name]["tested"] >= 1 and res["checks"][name]["failed"] == 0, name


def test_a_position_kept_without_a_carry_decision_is_critical(tmp_path):
    res, _ = run(tmp_path, decision=False)
    crit = [f["check"] for f in bad(res, "critical")]
    assert "broker_flat_after_close" in crit and "broker_flat_by_orders" in crit


def test_a_carried_name_whose_stop_is_not_resting_is_critical(tmp_path):
    res, _ = run(tmp_path, keep_stop=False)
    assert "carried_name_has_resting_stop" in [f["check"] for f in bad(res, "critical")]
