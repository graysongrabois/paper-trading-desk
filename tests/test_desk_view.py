"""The cockpit's read side for the analyst desk: sessions, steps with the real names and windows, history bars from the data source,
the new server routes, and that nothing here can write the desk log. No network, no model."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from aise.desk.analyst import run_analyst
from aise.desk.desklog import DeskLog, open_readonly
from aise.desk.terminal import Terminal
from aise.viewer import server
from aise.viewer.deskview import DeskView, describe, unalias
from test_desk_terminal import FakeClient, FakeHistory as TermHistory, _use, ASOF, triangle  # noqa: F401

RUN = "rehearsal_20240403T150000Z"


def one_session(log, term, run=RUN):
    """A real run_analyst session on the fake history, with a scripted model: zoom, levels, compare, ml read, then a buy plan."""
    conf = term.levels("STOCK_A", "2h")["confirmed_levels"]        # the bounce pattern: two tested swing levels, confirmed on 4h
    hi, lo = max(conf), min(conf)
    checks = {"level_confirmed": True, "bounce_or_box": False, "trend_turning": False, "sector_strength": True, "ml_opinion": True}
    plan = dict(symbol="STOCK_A", action="buy", entry_price=None, target_price=hi, stop_price=lo, time_limit_minutes=60, confidence="medium",
                agrees_with_ml=True, checks=checks, reason="STOCK_A sits near the low of its range and MARKET is up.", wrong_if="STOCK_A closes below the low",
                trend_context="above the 10-day average, rising")
    script = [([_use(1, "zoom", symbol="STOCK_A", view="2h", scroll_back_bars=0), _use(2, "levels", symbol="STOCK_A", view="2h", scroll_back_bars=0),
                _use(3, "compare", symbols=["STOCK_A", "MARKET"], view="1d"), _use(4, "ml_signal", symbol="STOCK_A")], "tool_use"),
              ([_use(5, "submit_plan", **{**plan, "target_price": 9999.0})], "tool_use"),
              ([_use(6, "submit_plan", **plan)], "tool_use")]
    res = run_analyst(term, "STOCK_A", client=FakeClient(script), log=log, mode="shadow", run_id=run)
    log.set_ctx(res.session_id, kind="ml_buy", decision_id="d1", bar_time=str(ASOF - pd.Timedelta(minutes=5)), ml_bought=True, ml={"confidence_pct": 61.0},
                aliases={"AAA": "STOCK_A", "SPY": "MARKET"}, mask_dates=True, peers=[])
    return res


@pytest.fixture()
def view(tmp_path):
    log = DeskLog(tmp_path / "desk.sqlite")
    term = Terminal(TermHistory(closes=triangle), ASOF, ml_fn=lambda real, df: {"confidence_pct": 61.0, "needs_pct": 58.0, "decision": "BUY"},
                    aliases={"AAA": "STOCK_A", "SPY": "MARKET"}, mask_dates=True)
    res = one_session(log, term)
    hb = tmp_path / "hb.json"
    hb.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "run_id": RUN, "sessions": 1}))
    return DeskView(tmp_path / "desk.sqlite", hb, history_factory=lambda: TermHistory()), res, tmp_path


def test_sessions_list_has_what_the_tab_needs(view):
    v, res, _ = view
    out = v.sessions(RUN)
    assert out["desk"]["alive"] is True and out["log"] is True
    s = out["sessions"][0]
    assert s["symbol"] == "AAA" and s["kind"] == "ml_buy" and s["action"] == "buy" and s["ml_bought"] is True and s["status"] == "plan"
    assert s["asof"].endswith("Z") and "AAA sits near the low" in s["reason"] and "STOCK_A" not in s["reason"] and "SPY is up" in s["reason"]
    assert v.sessions("some_other_run")["sessions"] == []


def test_session_steps_carry_real_windows_lines_and_names(view):
    v, res, _ = view
    d = v.session(res.session_id)
    names = [x["name"] for x in d["steps"]]
    assert names == ["card", "zoom", "levels", "compare", "ml_signal", "plan_rejected", "submit_plan"]   # the card opens every session
    card, zoom, levels, comp, ml, rej, final = d["steps"]
    assert card["name"] == "card" and card["symbol"] == "AAA"
    assert zoom["symbol"] == "AAA" and zoom["tf"] == "5min" and zoom["t_from"] < zoom["t_to"] and isinstance(zoom["t_to"], int) and zoom["t_to"] == d["asof_ts"] - 300 and "Zoomed on AAA over 2h" in zoom["text"]
    labels = [x["label"] for x in levels["lines"]]
    assert labels[:2] == ["window high", "window low"] and any("(confirmed)" in x for x in labels) and not any(x in ("min", "max") for x in labels)
    assert comp["compare"] and {c["symbol"] for c in comp["compare"]} == {"AAA", "SPY"} and "STOCK_A" not in comp["text"]
    assert ml["ml"]["confidence_pct"] == 61.0
    assert rej["error"] and rej["text"].startswith("The plan was rejected")
    assert {l["label"] for l in final["lines"]} == {"target", "stop"} and final["symbol"] == "AAA"
    assert d["plan"]["reason"].startswith("AAA sits near the low") and "SPY is up" in d["plan"]["reason"] and d["plan"]["wrong_if"] == "AAA closes below the low"
    assert d["masked"] is True and d["outcome"] is None and v.session(99999) is None


def test_unalias_and_describe_helpers():
    assert unalias("STOCK_A and STOCK_AB beat MARKET", {"AAA": "STOCK_A", "SPY": "MARKET", "ZZ": "STOCK_AB"}) == "AAA and ZZ beat SPY"
    assert describe("zoom", {"view": "1h"}, {"error": "unknown symbol 'X'"}, "AAA", {}) == "That call failed: unknown symbol 'X'"


def test_history_bars_stop_at_asof_and_cover_before_the_run(view):
    v, _, _ = view
    to = "2024-04-03T15:45:00Z"                                    # 11:45 ET
    b = v.bars("AAA", "5min", to)
    assert b["tf"] == "5min" and b["t"][-1] == int(pd.Timestamp("2024-04-03 11:40").value // 10**9)       # the last finished bar opens 11:40 ET (axis unit: ET wall-clock seconds)
    assert len(b["t"]) > 78 * 20 and b["t"] == sorted(b["t"])                                                       # weeks of bars, not just "since the run started"
    assert max(b["t"]) + 300 <= int(pd.Timestamp("2024-04-03 11:45").value // 10**9)
    d = v.bars("AAA", "daily", to)
    assert d["tf"] == "daily" and d["t"][-1] == "2024-04-03" and len(d["t"]) >= 20 and d["t"] == sorted(d["t"])
    today = TermHistory().m
    today = today[(today["t"] >= pd.Timestamp("2024-04-03 13:30", tz="UTC")) & (today["t"] + pd.Timedelta(minutes=5) <= pd.Timestamp(to))]
    assert abs(d["h"][-1] - today["h"].max()) < 1e-9 and abs(d["c"][-1] - today["c"].iloc[-1]) < 1e-9              # today's bar is built from the finished 5-minute bars only
    assert v.bars("AAA", "5min", to) is v.bars("AAA", "5min", to)                                                    # cached


def test_the_desk_log_cannot_be_written_from_the_cockpit_side(view):
    _, _, tmp = view
    db = open_readonly(tmp / "desk.sqlite")
    with pytest.raises(Exception):
        db.execute("DELETE FROM sessions")
    db.close()
    assert open_readonly(tmp / "missing.sqlite") is None
    assert DeskView(tmp / "missing.sqlite", tmp / "none.json").sessions(RUN) == {"sessions": [], "triggers": [], "desk": {"alive": False}, "log": False}


# ---------- the server routes ----------
def call(url, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {})) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture()
def srv(view, tmp_path_factory):
    v, res, _ = view
    root = tmp_path_factory.mktemp("logs")
    (root / RUN).mkdir()
    (root / RUN / "events.jsonl").write_text("")
    s, port, token = server.start(root, port=0, desk=v)
    yield f"http://127.0.0.1:{port}", res
    s.shutdown()


def test_routes(srv):
    base, res = srv
    code, j = call(base + f"/api/desk?run={RUN}")
    assert code == 200 and len(j["sessions"]) == 1
    assert call(base + "/api/desk?run=../x")[0] == 400 and call(base + "/api/desk")[0] == 400
    code, j = call(base + f"/api/desk/session?id={res.session_id}")
    assert code == 200 and len(j["steps"]) == 7
    assert call(base + "/api/desk/session?id=abc")[0] == 404 and call(base + "/api/desk/session?id=9999")[0] == 404
    code, j = call(base + "/api/history?symbol=AAA&tf=5min&to=2024-04-03T15:45:00Z")
    assert code == 200 and j["tf"] == "5min" and len(j["t"]) > 100
    for bad in ("symbol=aaa&tf=5min&to=2024-04-03T15:45:00Z", "symbol=AAA&tf=1h&to=2024-04-03T15:45:00Z", "symbol=AAA&tf=5min&to=tomorrow", "symbol=A;B&tf=5min&to=2024-04-03T15:45:00Z"):
        assert call(base + "/api/history?" + bad)[0] == 400, bad
    assert call(base + f"/api/desk?run={RUN}", headers={"Host": "evil.example"})[0] == 403


def test_history_failure_is_a_message_not_a_crash(tmp_path):
    def boom():
        raise RuntimeError("no keys")

    (tmp_path / "logs" / RUN).mkdir(parents=True)
    (tmp_path / "logs" / RUN / "events.jsonl").write_text("")
    s, port, _ = server.start(tmp_path / "logs", port=0, desk=DeskView(tmp_path / "d.sqlite", tmp_path / "h.json", history_factory=boom))
    try:
        code, j = call(f"http://127.0.0.1:{port}/api/history?symbol=AAA&tf=5min&to=2024-04-03T15:45:00Z")
        assert code == 503 and "no keys" in j["error"]
    finally:
        s.shutdown()


def test_every_control_in_the_analyst_tab_has_a_learn_tip():
    """Learn mode: each data-tip used by desk.js (and the tab itself) has an entry in learn.js."""
    import re
    from pathlib import Path

    js = Path(server.STATIC) / "js"
    tips = set(re.findall(r"data-tip=\"([\w-]+)\"", (js / "desk.js").read_text())) | {"tab-analyst"}
    known = set(re.findall(r"^\s*'?([\w-]+)'?:\s*\[", (js / "learn.js").read_text(), flags=re.M))
    assert tips and not (tips - known), tips - known
