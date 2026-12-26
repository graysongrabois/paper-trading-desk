"""The desk process: follows a run log read-only, runs the analyst on a fixed schedule, obeys its budgets, cannot reach an order. No network, no model."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd

from aise.desk import watch as W
from aise.desk.analyst import cost_usd
from aise.desk.desklog import DeskLog
from aise.desk.watch import DataOnly, DeskConfig, DeskWatch, logged_ml, pick_newest_run

ET = "America/New_York"
SRC = Path(W.__file__).parent
T0 = pd.Timestamp("2024-04-03 15:40", tz="UTC")                 # 11:40 ET: the open of the first decision bar


class FakeHistory:
    """Random-walk 5-minute bars for 30 sessions up to 2024-04-11, same shape as the terminal tests use."""

    def __init__(self, seed=1):
        rng = np.random.default_rng(seed)
        ds = pd.bdate_range("2024-03-01", periods=30)
        t = pd.DatetimeIndex([pd.Timestamp(d.date(), tz=ET) + pd.Timedelta(hours=9, minutes=30 + 5 * k) for d in ds for k in range(78)]).tz_convert("UTC")
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, len(t))))
        o = np.concatenate(([100.0], c[:-1]))
        self.m = pd.DataFrame({"t": t, "o": o, "h": np.maximum(o, c) * 1.0005, "l": np.minimum(o, c) * 0.9995, "c": c, "v": rng.integers(100, 1000, len(t)).astype(float)})

    def bars_5min(self, symbol, asof):
        return self.m.copy()

    def bars_daily(self, symbol, asof):
        g = self.m.assign(date=self.m["t"].dt.tz_convert(ET).dt.normalize().dt.tz_localize(None)).groupby("date")
        return g.agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), v=("v", "sum")).reset_index()


def dec(sym, k, action="HOLD", rule="ml_gbt_q10", p=0.61, thr=0.58, n=[0]):
    n[0] += 1
    bt = T0 + pd.Timedelta(minutes=5 * k)
    return {"record_type": "decision", "record_id": f"decision_{sym}_{k}_{n[0]}", "run_id": "sandbox_dry_20240403T150000Z",
            "payload": {"symbol": sym, "bar_time": str(bt), "action": action, "reason_code": "SIGNAL" if action == "BUY" else "NO_SIGNAL", "rule_id": rule,
                        "features": {"ml_probability": p, "ml_threshold": thr, "ml_inputs": {"ret_12": 0.0123456789, "overnight_gap": -0.002}}}}


def write(path, recs, partial=False):
    with open(path, "ab") as f:
        for r in recs:
            f.write((json.dumps(r) + "\n").encode())
        if partial:
            f.write(b'{"record_type": "decision", "payl')


class Fake:
    """analyst_fn stand-in: opens and closes a real session row, records what it was handed."""

    def __init__(self, log, usage=None):
        self.log, self.calls, self.usage = log, [], usage or {"input": 1000, "output": 100}

    def __call__(self, term, symbol, *, client=None, log=None, mode="shadow", run_id=None, context="", **kw):
        sid = log.open_session(symbol=term._real(symbol), asof=str(term.asof), mode=mode, model="fake", effort="e", prompt_sha256="x", run_id=run_id)
        ml = term.ml_signal(symbol)
        log.close_session(sid, status="plan", seconds=1.0, tool_calls=1, usage=self.usage, plan={"action": "pass", "symbol": symbol})
        self.calls.append(NS(symbol=symbol, real=term._real(symbol), asof=term.asof, context=context, ml=ml, aliases=dict(term.aliases), mask=term.mask_dates, mode=mode, run_id=run_id))
        return NS(session_id=sid, status="plan")


def make(tmp_path, run_id="sandbox_dry_20240403T150000Z", **cfg):
    logp = tmp_path / "events.jsonl"
    logp.touch()
    dl = DeskLog(tmp_path / "desk.sqlite")
    fake = Fake(dl)
    w = DeskWatch(run_id=run_id, log_path=logp, history=FakeHistory(), desklog=dl, cfg=DeskConfig(**cfg), analyst_fn=fake, client=object(),
                  heartbeat_path=tmp_path / "hb.json")        # budgets use the real wall clock, like the session rows do
    return w, fake, logp, dl


def triggers(dl):
    return [dict(zip(("kind", "symbol", "outcome", "reason"), r)) for r in dl.db.execute("SELECT kind,symbol,outcome,reason FROM triggers ORDER BY id")]


def test_ml_buy_gets_a_session_with_the_logged_numbers(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec("AAA", 0), dec("BBB", 0), dec("AAA", 4, "BUY", p=0.64, thr=0.58)])     # 20 minutes after the routine look
    w.poll()
    buy = [c for c in fake.calls if c.asof == T0 + pd.Timedelta(minutes=25)]
    assert len(buy) == 1 and buy[0].real == "AAA" and buy[0].mode == "shadow" and buy[0].run_id == w.run_id
    assert buy[0].ml["confidence_pct"] == 64.0 and buy[0].ml["needs_pct"] == 58.0 and buy[0].ml["decision"] == "BUY"      # the logged numbers, not recomputed
    assert buy[0].ml["some_inputs"]["ret_12"] == 0.01235
    ctx = dict(dl.db.execute("SELECT kind, ml_bought FROM session_ctx WHERE session_id=?", (dl.db.execute("SELECT id FROM sessions WHERE asof_utc LIKE '%16:05%' AND symbol='AAA'").fetchone()[0],)).fetchall())
    assert ctx == {"ml_buy": 1}


def test_routine_look_every_30_minutes_and_never_within_15(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec(s, k) for k in range(14) for s in ("AAA", "BBB")])         # 70 minutes of HOLDs on two stocks
    w.poll()
    for s in ("AAA", "BBB"):
        asofs = sorted(c.asof for c in fake.calls if c.real == s)
        assert [str(a - asofs[0]) for a in asofs] == ["0 days 00:00:00", "0 days 00:30:00", "0 days 01:00:00"]
    assert {c.real for c in fake.calls} == {"AAA", "BBB"}
    # the peers and the market fund are offered for comparison
    assert "BBB" in fake.calls[0].context and "SPY" in fake.calls[0].context or "BBB" in fake.calls[1].context


def test_ml_buy_inside_15_minutes_of_another_session_is_skipped_and_logged(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec("AAA", 0), dec("AAA", 1, "BUY")])                              # a look at bar 0, an ML buy 5 minutes later
    w.poll()
    assert len(fake.calls) == 1
    t = [x for x in triggers(dl) if x["kind"] == "ml_buy"]
    assert t == [{"kind": "ml_buy", "symbol": "AAA", "outcome": "skipped", "reason": "another session for this stock within 15 minutes"}]
    write(logp, [dec("AAA", 4, "BUY")])                                             # 20 minutes after the look: allowed
    w.poll()
    assert len(fake.calls) == 2


def test_session_budget_is_enforced_and_logged_once(tmp_path):
    w, fake, logp, dl = make(tmp_path, max_sessions=2)
    write(logp, [dec(s, 0, "BUY") for s in ("AAA", "BBB", "CCC", "DDD")])
    w.poll()
    assert len(fake.calls) == 2
    tr = triggers(dl)
    assert [x["outcome"] for x in tr if x["kind"] == "ml_buy"].count("skipped") == 2
    assert [x for x in tr if x["kind"] == "budget"] == [{"kind": "budget", "symbol": "*", "outcome": "skipped", "reason": "daily session limit reached (2 of 2)"}]
    write(logp, [dec("EEE", 3)])
    w.poll()
    assert len([x for x in triggers(dl) if x["kind"] == "budget"]) == 1               # not repeated on every bar


def test_dollar_budget_counts_the_tokens_of_every_session(tmp_path):
    usage = {"input": 1_000_000, "output": 100_000}                                  # $6 per fake session at the stored prices
    assert abs(cost_usd(usage) - 6.0) < 1e-9
    w, fake, logp, dl = make(tmp_path, max_usd=5.0)
    fake.usage = usage
    write(logp, [dec("AAA", 0, "BUY"), dec("BBB", 0, "BUY")])
    w.poll()
    assert len(fake.calls) == 1 and "daily spending limit reached ($6.00 of $5.00)" in [x["reason"] for x in triggers(dl)]


def test_restart_does_not_repeat_and_partial_lines_wait(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec("AAA", 0, "BUY")], partial=True)
    assert w.poll() == 1 and len(fake.calls) == 1                                    # the half-written line is not parsed
    w2 = DeskWatch(run_id=w.run_id, log_path=logp, history=FakeHistory(), desklog=dl, analyst_fn=fake, heartbeat_path=tmp_path / "hb.json",
                   )
    w2.poll()                                                                         # a new process reads the log from the start
    assert len(fake.calls) == 1 and dl.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_rehearsal_hides_names_and_dates_and_live_does_not(tmp_path):
    w, fake, logp, dl = make(tmp_path, run_id="rehearsal_20240403T150000Z")
    write(logp, [dec("AAA", 0, "BUY"), dec("BBB", 0)])
    w.poll()
    c = fake.calls[0]
    assert c.mask is True and set(c.aliases.values()) >= {"STOCK_A", "STOCK_B", "MARKET"} and "AAA" not in c.context and "BBB" not in c.context and "SPY" not in c.context
    assert json.loads(dl.db.execute("SELECT aliases_json FROM session_ctx").fetchone()[0])["AAA"] == "STOCK_A"
    w2, fake2, logp2, _ = make(tmp_path / "live") if (tmp_path / "live").mkdir() is None else (None,) * 4
    write(logp2, [dec("AAA", 0, "BUY")])
    w2.poll()
    assert fake2.calls[0].mask is False and fake2.calls[0].aliases == {}


def test_live_desk_skips_triggers_it_is_too_late_for(tmp_path):
    w, fake, logp, dl = make(tmp_path, max_behind_min=20)
    write(logp, [dec("AAA", 0, "BUY"), dec("BBB", 6)])                                # 30 minutes between the bars, both arrive at once
    w.poll()
    assert [c.real for c in fake.calls] == ["BBB"]
    assert triggers(dl)[0]["reason"].startswith("the desk was behind")


def test_non_ml_buys_get_routine_looks_only_and_ml_buys_come_first(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec("AAA", 0, "BUY", rule="ma_5_20"), dec("BBB", 0, "BUY"), dec("CCC", 0)])
    w.poll()
    assert [c.real for c in fake.calls][0] == "BBB"                                  # the ML buy is handled before the routine looks
    kinds = dict(dl.db.execute("SELECT s.symbol, c.kind FROM session_ctx c JOIN sessions s ON s.id=c.session_id").fetchall())
    assert kinds == {"BBB": "ml_buy", "AAA": "routine", "CCC": "routine"}


def test_a_failing_session_is_logged_and_the_desk_goes_on(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    boom = {"n": 0}
    real = w.analyst_fn

    def flaky(*a, **k):
        boom["n"] += 1
        if boom["n"] == 1:
            raise RuntimeError("data error")
        return real(*a, **k)

    w.analyst_fn = flaky
    write(logp, [dec("AAA", 0, "BUY"), dec("BBB", 0, "BUY")])
    w.poll()
    assert w.stats["errors"] == 1 and len(fake.calls) == 1
    assert any(x["reason"].startswith("error: RuntimeError") for x in triggers(dl))


def test_logged_ml_never_recomputes_and_says_so_when_nothing_was_logged():
    assert logged_ml(dec("A", 0, p=0.7, thr=0.6)["payload"])["confidence_pct"] == 70.0
    out = logged_ml({"rule_id": "ens_h12_q05", "action": "HOLD", "reason_code": "NO_SIGNAL", "bar_time": "x", "features": {}})
    assert "no probability was logged" in out["decision"] and "confidence_pct" not in out


def test_pick_newest_run(tmp_path):
    for n in ("sandbox_dry_20261105T161925Z", "rehearsal_20261106T023343Z", "replay_x_20261107T000000Z", "sandbox_dry_20261106T153405Z", "console"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "events.jsonl").touch()
    assert pick_newest_run(tmp_path) == "sandbox_dry_20261106T153405Z"           # by the UTC stamp at the end of the name


# ---------- containment ----------
def test_the_desk_package_cannot_reach_the_runner_the_console_or_the_broker():
    """No module of the desk package imports the live package, the event engine, or the Alpaca client class that has order methods (only the data wrapper may)."""
    banned = ("aise.live", "live.", "event_engine", "broker", "console", "runner")
    for f in SRC.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [("." * node.level) + (node.module or "")] + [a.name for a in node.names]
            for m in mods:
                assert not any(b in m for b in banned), f"{f.name} imports {m}"
    src = (SRC / "watch.py").read_text()
    for name in ("submit_order", "cancel_order", "cancel_all_orders", "close_position", "close_all_positions", "positions(", "account("):
        assert name not in src, name


def test_data_only_exposes_bars_and_nothing_else():
    class FakeAlpaca:
        requests_made = 0

        def __init__(self):
            self._rl = None

        def bars(self, *a, **k):
            return {"X": []}

        def submit_order(self, o):
            raise AssertionError("must be unreachable")

    d = DataOnly(FakeAlpaca(), per_minute=60)
    assert d.bars(["X"], "5Min", "a", "b") == {"X": []}
    public = {n for n in dir(d) if not n.startswith("_")}
    assert public == {"bars", "requests_made", "per_minute"}
    assert not hasattr(d, "submit_order")
    assert abs(d._a._rl.min_interval - 1.0) < 1e-9                                    # 60 a minute


def test_heartbeat_reports_spending(tmp_path):
    w, fake, logp, dl = make(tmp_path)
    write(logp, [dec("AAA", 0, "BUY")])
    w.poll()
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["run_id"] == w.run_id and hb["sessions"] == 1 and hb["max_sessions"] == 40 and hb["max_usd"] == 5.0


def test_rehearsal_budget_is_per_run_not_per_wall_clock_day(tmp_path):
    """Ten past days rehearsed in one real day each get their own cap (budget_per_run); the shared desk log does not starve day two."""
    w1, fake, logp1, dl = make(tmp_path, run_id="rehearsal_A", max_sessions=2, budget_per_run=True)
    write(logp1, [dec(s, 0, "BUY") for s in ("AAA", "BBB", "CCC")])
    w1.poll()
    assert len(fake.calls) == 2
    logp2 = tmp_path / "rehearsal_B" / "events.jsonl"
    logp2.parent.mkdir()
    logp2.touch()
    w2 = DeskWatch(run_id="rehearsal_B", log_path=logp2, history=FakeHistory(), desklog=dl, cfg=DeskConfig(max_sessions=2, budget_per_run=True),
                   analyst_fn=fake, client=object(), heartbeat_path=tmp_path / "hb2.json")
    write(logp2, [dec(s, 0, "BUY") for s in ("AAA", "BBB", "CCC")])
    w2.poll()
    assert len(fake.calls) == 4                   # day two gets its own two sessions
    assert dl.db.execute("SELECT COUNT(*) FROM sessions WHERE run_id='rehearsal_B'").fetchone()[0] == 2


def test_rerun_budget_ignores_sessions_relabelled_to_another_mode(tmp_path):
    """A practice re-run keeps the old sessions as shadow_v1. They must not count against the new run's cap or its 15-minute spacing
    (on 2026-11-08 they did: every ML buy of the re-run was skipped as '12 of 12')."""
    w, fake, logp, dl = make(tmp_path, run_id="rehearsal_A", max_sessions=2, budget_per_run=True)
    write(logp, [dec(s, 0, "BUY") for s in ("AAA", "BBB")])
    w.poll()
    assert len(fake.calls) == 2
    dl.db.execute("UPDATE sessions SET mode='shadow_v1'")
    dl.db.execute("DELETE FROM triggers")
    dl.db.commit()
    w2 = DeskWatch(run_id="rehearsal_A", log_path=logp, history=FakeHistory(), desklog=dl, cfg=DeskConfig(max_sessions=2, budget_per_run=True),
                   analyst_fn=fake, client=object(), heartbeat_path=tmp_path / "hb2.json")
    w2.poll()
    assert len(fake.calls) == 4                                                     # both ML buys reviewed again under the new analyst
    assert dl.db.execute("SELECT COUNT(*) FROM sessions WHERE mode='shadow'").fetchone()[0] == 2


def test_routine_looks_are_capped_so_ml_buys_keep_room(tmp_path):
    w, fake, logp, dl = make(tmp_path, max_sessions=6, routine_share=0.34)         # cap: 2 routine looks of 6 sessions
    write(logp, [dec(s, 0) for s in ("AAA", "BBB", "CCC", "DDD")])                  # four routine looks offered at the open
    w.poll()
    assert len(fake.calls) == 2
    assert not [x for x in triggers(dl) if x["kind"] == "budget"]                   # a capped routine look is silent, not a budget event
    write(logp, [dec(s, 4, "BUY") for s in ("EEE", "FFF", "GGG", "HHH")])           # 20 minutes later four ML buys: all four get the remaining room
    w.poll()
    assert len(fake.calls) == 6
    kinds = [r[0] for r in dl.db.execute("SELECT kind FROM session_ctx ORDER BY session_id")]
    assert kinds == ["routine", "routine", "ml_buy", "ml_buy", "ml_buy", "ml_buy"]


def test_analyst_is_handed_its_earlier_looks_at_the_same_stock(tmp_path):
    w, fake, logp, dl = make(tmp_path, memory_looks=3)
    write(logp, [dec("AAA", 0)])
    w.poll()
    dl.db.execute("UPDATE sessions SET plan_json=?", (json.dumps({"action": "pass", "reason": "falling averages, no level under the price", "trend_context": "down 12% in a month"}),))
    dl.db.commit()
    write(logp, [dec("AAA", 6, "BUY")])                                             # 30 minutes later
    w.poll()
    ctx = fake.calls[-1].context
    assert "earlier looks at THIS stock" in ctx and "30 min ago: pass (trend then: down 12% in a month): falling averages" in ctx
    assert "earlier looks" not in fake.calls[0].context                            # the first look had no memory
    # the memory never reaches forward: a later session is not shown to an earlier as-of
    assert dl.earlier_looks("AAA", str(T0), "shadow") == []
