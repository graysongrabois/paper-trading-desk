"""The makeover screens' data endpoints (Command, feed, batches, Stock, fan) and the page rules (permanent PAPER strip, a learn-mode tip
for every panel, pinned chart library). Fake desk log and fake run folders in tmp; no network, no model. Read-only is checked too."""
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from aise.desk.desklog import DeskLog
from aise.viewer import cockpit, server
from aise.viewer.deskview import DeskView
from aise.viewer.screens import BOOKS, Screens

COCK = Path(server.STATIC)
USAGE = {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0}


def trade(net, cost=2.0):
    return {"status": "scored", "net_bp": net, "cost_bp": cost, "gross_bp": net + cost}


def add(log, run, sym, asof, *, ml_bought=True, action="buy", plan_net=None, ml_net=None, ent_net=None, finish=True):
    sid = log.open_session(symbol=sym, asof=asof, mode="shadow", model="m", effort="low", prompt_sha256="x", run_id=run)
    if finish:
        plan = {"action": action, "confidence": "low", "reason": f"{sym} reason", "wrong_if": "x"}
        log.close_session(sid, status="ok", seconds=1.0, tool_calls=0, usage=USAGE, plan=plan)
    log.set_ctx(sid, kind="ml_buy" if ml_bought else "routine", decision_id=f"d{sid}", bar_time=asof, ml_bought=ml_bought, ml=None, aliases={}, mask_dates=True, peers=[])
    if ml_net is not None or ent_net is not None or plan_net is not None:
        log.add_outcome(sid, schedule="s", plan=trade(plan_net) if plan_net is not None else None, ml=trade(ml_net) if ml_net is not None else None,
                        mlentry=trade(ent_net) if ent_net is not None else None)
    return sid


def make_run(root, run, day, rule="ml_gbt_q10"):
    (root / run).mkdir(parents=True)
    rec = {"record_type": "run", "payload": {"config": {"rehearsal_day": day, "rule": rule}}}
    (root / run / "events.jsonl").write_text(json.dumps(rec) + "\n")


@pytest.fixture()
def world(tmp_path):
    root = tmp_path / "logs"
    r1, r2, r3 = "rehearsal_20261107T010000Z", "rehearsal_20261107T020000Z", "rehearsal_20261107T030000Z"
    for r, d in ((r1, "2026-11-02"), (r2, "2026-11-03"), (r3, "2026-11-04")):
        make_run(root, r, d)
    log = DeskLog(tmp_path / "desk.sqlite")
    a = add(log, r1, "AAA", "2026-11-02T15:00:00Z", plan_net=30.0, ml_net=-50.0, ent_net=10.0)
    b = add(log, r1, "BBB", "2026-11-02T16:00:00Z", action="pass", ml_net=20.0, ent_net=None)
    c = add(log, r2, "AAA", "2026-11-03T15:00:00Z", plan_net=None, ml_net=-10.0, ent_net=-5.0)
    add(log, r2, "CCC", "2026-11-03T16:00:00Z", ml_bought=False)                         # routine look: no book
    add(log, r3, "AAA", "2026-11-04T15:00:00Z", finish=False)                             # still running
    desk = DeskView(tmp_path / "desk.sqlite", tmp_path / "hb.json")
    idx = tmp_path / "index.jsonl"
    idx.write_text("".join(json.dumps({"run_id": r, "rule": "ml_gbt_q10", "symbols": ["AAA", "BBB"], "pretend_net_usd": -1.5, "trades": 2}) + "\n" for r in (r1, r2, r3)))
    return Screens(root, desk, idx), (r1, r2, r3), (a, b, c), root, desk, log


def test_books_follow_the_scoreboard_rules(world):
    s, runs, ids, *_ = world
    cmd = s.command()
    bk = cmd["books"]
    assert bk["ml_only"]["trades"] == 3 and bk["ml_only"]["total_bp"] == -40.0 and bk["ml_only"]["cost_bp"] == 6.0
    assert bk["ml_plus_veto"]["trades"] == 2 and bk["ml_plus_veto"]["total_bp"] == -60.0          # the pass on BBB is removed
    assert bk["ml_entry_llm_plan"]["trades"] == 2 and bk["ml_entry_llm_plan"]["total_bp"] == 5.0
    assert [p["cum_bp"] for p in bk["ml_only"]["points"]] == [-50.0, -30.0, -40.0]            # running total in time order
    assert cmd["days"] == ["2026-11-02", "2026-11-03"] and cmd["today"]["day"] == "2026-11-03" and cmd["strip"].startswith("PAPER")
    assert cmd["today"]["books"]["ml_only"] == {"trades": 1, "net_bp": -10.0, "cost_bp": 2.0}
    assert cmd["counts"]["running"] == 1 and cmd["enough"] is False


def test_command_totals_equal_build_scoreboard(world):
    from aise.desk.score import build_scoreboard

    s, *_ , desk, _ = world
    import sqlite3

    sb = build_scoreboard(sqlite3.connect(f"file:{desk.db_path}?mode=ro", uri=True))["books"]
    got = s.command()["books"]
    for b in ("ml_only", "ml_plus_veto", "ml_entry_llm_plan"):
        assert got[b]["trades"] == sb[b]["trades"] and got[b]["total_bp"] == pytest.approx(sb[b]["total_net_bp"])


def test_feed_streams_new_and_running_sessions(world):
    s, *_ = world
    f = s.feed(0)
    assert [x["symbol"] for x in f["sessions"]] == ["AAA", "BBB", "AAA", "CCC", "AAA"] and f["sessions"][-1]["running"] is True
    assert f["max_done_id"] == 4
    f2 = s.feed(f["max_done_id"])                                                           # only the still-running one comes back
    assert [x["id"] for x in f2["sessions"]] == [5]
    assert s.feed(0, limit=2)["sessions"][-1]["id"] == 5 and len(s.feed(0, limit=2)["sessions"]) == 2


def test_batches_group_consecutive_days_and_step(world):
    s, (r1, r2, r3), *_ = world
    bl = s.batches()["batches"]
    assert len(bl) == 1 and bl[0]["id"] == r1 and bl[0]["days"] == 3 and bl[0]["first_day"] == "2026-11-02"
    b = s.batch(r1)
    assert [d["kind"] for d in b["days"]] == ["PRACTICE", "EXAM", "EXAM"] and [d["day"] for d in b["days"]] == ["2026-11-02", "2026-11-03", "2026-11-04"]
    assert b["days"][0]["books"]["ml_only"] == {"trades": 2, "net_bp": -30.0, "cost_bp": 4.0}
    assert b["days"][0]["cum_bp"]["ml_only"] == -30.0 and b["days"][1]["cum_bp"]["ml_only"] == -40.0
    assert len(b["days"][1]["sessions"]) == 2 and b["days"][1]["engine_net_usd"] == -1.5
    assert s.batch("rehearsal_nope") is None


def test_a_new_rule_or_an_earlier_day_starts_a_new_batch(world):
    s, (r1, r2, r3), _, root, *_ = world
    make_run(root, "rehearsal_20261107T040000Z", "2026-11-01")                              # goes backwards: new batch
    make_run(root, "rehearsal_20261107T050000Z", "2026-11-02", rule="ens_h12_q05")           # new rule
    ids = [b["id"] for b in s.batches()["batches"]]
    assert len(ids) == 3 and ids[0] == "rehearsal_20261107T050000Z"


def test_fan_says_no_model_yet_and_holds_the_three_counters(world):
    s, *_ = world
    f = s.fan("AAA")
    assert f["status"] == "no_model_yet" and [c["key"] for c in f["counters"]] == ["band_hit_rate", "median_direction", "no_skill_band"]
    assert all(c["value"] is None and c["text"] == "no model yet" for c in f["counters"])


def test_stock_payload(world, monkeypatch):
    s, (r1, *_), (a, *_), root, *_ = world
    fake = {"symbols": {"AAA": {"o": [1, 2], "h": [2, 3], "l": [1, 1], "c": [2, 3], "v": [5, 6], "text": ["BUY signal", "hold"], "pane": {"p": [55.0, 40.0], "thr": [48.0, 48.0]}}},
            "order": ["AAA"], "clock": {"ts": [100, 400], "et": ["09:30", "09:35"]}, "friendly": "fake", "rule": {"pane": {"title": "Model confidence"}},
            "trades": [{"symbol": "AAA", "entry_k": 0, "exit_k": 1, "entry_px": 2.0, "exit_px": 3.0, "net_usd": 0.9, "cost_usd": 0.01, "why": "target hit"}]}
    monkeypatch.setattr(cockpit, "build", lambda run, root=None: fake)
    d = s.stock(r1, "AAA")
    assert d["t"] == [100, 400] and d["ribbon"]["p"] == [55.0, 40.0] and d["trades"][0]["buy_note"] == "BUY signal" and d["trades"][0]["sell_note"] == "target hit"
    assert [x["id"] for x in d["sessions"]] == [a] and d["fan"]["status"] == "no_model_yet"
    assert s.stock(r1, "")["symbol"] == "AAA" and s.stock(r1, "ZZZ") is None


def get(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_routes_pages_and_read_only(world, monkeypatch):
    s, (r1, *_), _, root, desk, log = world
    before = Path(desk.db_path).read_bytes()
    srv, port, token = server.start(root, port=0, desk=desk)
    try:
        base = f"http://127.0.0.1:{port}"
        assert get(base + "/api/command")[1]["books"]["ml_only"]["trades"] == 3
        assert len(get(base + "/api/feed?after=0")[1]["sessions"]) == 5
        assert get(base + "/api/feed?after=abc")[0] == 400
        assert get(base + "/api/batches")[1]["batches"][0]["id"] == r1
        assert get(base + "/api/batch?id=" + r1)[1]["days"][0]["kind"] == "PRACTICE" and get(base + "/api/batch?id=nope")[0] == 404
        assert get(base + "/api/fan?symbol=AAA")[1]["status"] == "no_model_yet" and get(base + "/api/fan?symbol=a;b")[0] == 400
        assert get(base + "/api/stock?run=../x&symbol=AAA")[0] == 400 and get(base + "/api/stock?run=" + r1 + "&symbol=ZZZ")[0] == 404
        for page in ("/command", "/stock", "/rehearsal"):
            with urllib.request.urlopen(base + page) as r:
                assert r.status == 200 and b"PAPER, nothing trades until Start" in r.read()
        req = urllib.request.Request(base + "/api/command", method="POST", data=b"{}")        # read routes cannot be written to
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 405
    finally:
        srv.shutdown()
    assert Path(desk.db_path).read_bytes() == before                                       # nothing wrote the desk log


def test_existing_routes_still_work(tmp_path):
    (tmp_path / "rehearsal_x").mkdir()
    (tmp_path / "rehearsal_x" / "events.jsonl").write_text("")
    srv, port, token = server.start(tmp_path, port=0, desk=DeskView(tmp_path / "none.sqlite", tmp_path / "hb.json"))
    try:
        base = f"http://127.0.0.1:{port}"
        for p in ("/", "/js/app.js", "/api/runs", "/api/rules", "/api/help", "/api/status", "/api/desk?run=rehearsal_x", "/api/cockpit?run=rehearsal_x"):
            assert get(base + p)[0] == 200 if p.startswith("/api") else urllib.request.urlopen(base + p).status == 200
    finally:
        srv.shutdown()


# ---- the page rules
def test_every_page_has_paper_strip_pinned_chart_and_a_tip_per_panel():
    tips = open(COCK / "js" / "ds.js").read()
    keys = set(re.findall(r"^  (\w+): \['", tips, re.M))
    for name in ("command", "stock", "rehearsal"):
        html = (COCK / f"{name}.html").read_text()
        panels = re.findall(r'<section class="panel" data-panel="(\w+)"', html)
        assert panels and all(p in keys for p in panels), (name, panels)
        assert re.search(r"lightweight-charts@\d+\.\d+\.\d+/", html) and "/ds.css" in html and f"/js/{name}.js" in html
        assert "chrome(" in (COCK / "js" / f"{name}.js").read_text()


def test_scout_picked_days_form_one_batch_and_control_runs_stay_out(world):
    """Scout-picked days have different names each day; the pairs file groups them into one batch and hides the engine-only control runs."""
    s, (r1, r2, r3), _, root, *_ = world
    p1, p2, c1, c2 = "rehearsal_20261108T010000Z", "rehearsal_20261108T020000Z", "rehearsal_20261108T010500Z", "rehearsal_20261108T020500Z"
    for r, d in ((p1, "2026-11-05"), (c1, "2026-11-05"), (p2, "2026-11-06"), (c2, "2026-11-06")):
        make_run(root, r, d)
    idx = s.index
    idx.write_text(idx.read_text() + "".join(json.dumps({"run_id": r, "rule": "ml_gbt_q10", "symbols": syms, "pretend_net_usd": 0.0, "trades": 0}) + "\n"
                                            for r, syms in ((p1, ["AAA", "CCC"]), (c1, ["DDD"]), (p2, ["BBB", "EEE"]), (c2, ["FFF"]))))
    (root / "scout").mkdir()
    (root / "scout" / "pairs.jsonl").write_text("".join(json.dumps({"kind": "scout_pair", "day": d, "batch": "scout_x", "rule": "ml_gbt_q10", "picked_run": p, "control_run": c,
                                                                     "picked": ps, "control": ["Z"]}) + "\n"
                                                         for d, p, c, ps in (("2026-11-05", p1, c1, ["AAA", "CCC"]), ("2026-11-06", p2, c2, ["BBB", "EEE"]))))
    bl = s.batches()["batches"]
    ids = [b["id"] for b in bl]
    assert p1 in ids and c1 not in ids and c2 not in ids and ids[0] == p1                     # newest batch first; the fixed-list batch is still there
    sb = next(b for b in bl if b["id"] == p1)
    assert sb["scout"] is True and sb["days"] == 2 and sb["symbols"] == ["AAA", "BBB", "CCC", "EEE"]
    b = s.batch(p1)
    assert [d["day"] for d in b["days"]] == ["2026-11-05", "2026-11-06"] and b["days"][1]["symbols"] == ["BBB", "EEE"] and "Scout picked" in b["note"]
    assert next(x for x in bl if x["id"] == r1)["scout"] is False and len(bl) == 2
