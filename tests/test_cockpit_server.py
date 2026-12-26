"""Cockpit server and control channel: the data side is read-only, and the control side accepts only whitelisted,
token-carrying, same-origin commands, always logs them as operator events, and can never launch anything but a dry run. No network."""
import inspect
import json
import urllib.error
import urllib.request

import pytest

from aise.viewer import control, server


@pytest.fixture()
def srv(tmp_path):
    (tmp_path / "rehearsal_x").mkdir()
    (tmp_path / "rehearsal_x" / "events.jsonl").write_text("")
    s, port, token = server.start(tmp_path, port=0)
    yield f"http://127.0.0.1:{port}", port, token
    s.shutdown()


def call(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(), headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def test_page_and_data_are_served_and_nothing_cross_origin(srv):
    base, port, token = srv
    code, page, hdr = call(base + "/")
    assert code == 200 and token.encode() in page and b"__TOKEN__" not in page and "Access-Control-Allow-Origin" not in hdr
    assert call(base + "/js/app.js")[0] == 200 and call(base + "/vendor/lightweight-charts.standalone.production.js")[0] == 200
    code, body, hdr = call(base + "/api/runs")
    assert code == 200 and json.loads(body)["runs"][0]["run_id"] == "rehearsal_x" and "Access-Control-Allow-Origin" not in hdr
    code, body, hdr = call(base + "/api/cockpit?run=rehearsal_x")
    assert code == 200 and json.loads(body)["n_bars"] == 0
    assert call(base + "/api/cockpit?run=rehearsal_x", headers={"If-None-Match": hdr["ETag"]})[0] == 304
    assert call(base + "/api/status")[0] == 200 and call(base + "/api/help")[0] == 200


def test_bad_paths_ids_and_hosts_are_refused(srv):
    base, port, token = srv
    for bad in ("/api/cockpit?run=../etc", "/api/cockpit?run=console", "/api/cockpit?run=a/b", "/api/decision?run=rehearsal_x&id=../../x", "/api/watchlist/check?symbols=A;rm"):
        assert call(base + bad)[0] == 400, bad
    assert call(base + "/api/cockpit?run=nope")[0] == 404 and call(base + "/api/nothing?run=rehearsal_x")[0] == 404
    assert call(base + "/../server.py")[0] == 404 and call(base + "/%2e%2e/server.py")[0] == 404 and call(base + "/nope.js")[0] == 404
    assert call(base + "/api/runs", headers={"Host": "evil.example"})[0] == 403          # another site pointing its name at this machine


def test_data_side_is_read_only_and_controls_need_post_token_origin_and_json(srv, monkeypatch):
    base, port, token = srv
    called = []
    monkeypatch.setattr(control, "handle", lambda path, body: (called.append((path, body)) or (200, {"ok": True})))
    good = {"Content-Type": "application/json", "X-Cockpit-Token": token, "Origin": base}
    assert call(base + "/api/runs", "POST", {}, good)[0] == 405                           # nothing under /api can be written
    assert call(base + "/control/command")[0] == 405                                      # a control is never a GET (a link cannot press it)
    assert call(base + "/control/command", "POST", {"cmd": "START"}, {"Content-Type": "application/json"})[0] == 403
    assert call(base + "/control/command", "POST", {"cmd": "START"}, {**good, "X-Cockpit-Token": "guess"})[0] == 403
    assert call(base + "/control/command", "POST", {"cmd": "START"}, {**good, "Origin": "http://evil.example"})[0] == 403
    assert call(base + "/control/command", "POST", {"cmd": "START"}, {**good, "Content-Type": "text/plain"})[0] == 415
    assert call(base + "/control/command", "POST", {"cmd": "START"}, {**good, "Host": "evil.example"})[0] == 403
    assert not called
    assert call(base + "/control/command", "POST", {"cmd": "PAUSE"}, good)[0] == 200 and called == [("/control/command", {"cmd": "PAUSE"})]


def test_only_the_post_handler_can_reach_the_control_module():
    src = inspect.getsource(server)
    assert src.count("import control") == 1 and "import control" in inspect.getsource(server.make_handler).split("def do_POST")[1]
    from aise.viewer import cockpit

    assert "Console(" not in inspect.getsource(cockpit) and "command(" not in inspect.getsource(cockpit)


@pytest.fixture()
def console(tmp_path, monkeypatch):
    import aise.live.console as C

    monkeypatch.setattr(C, "LOGS", tmp_path)
    monkeypatch.setattr(C, "CONSOLE_DIR", tmp_path / "console")
    monkeypatch.setattr(C, "STATE_FILE", tmp_path / "console" / "state.json")
    monkeypatch.setattr(C, "HEARTBEAT_FILE", tmp_path / "console" / "heartbeat.json")
    monkeypatch.setattr(control, "LOGS", tmp_path)
    return C, tmp_path


def ops(tmp_path):
    p = tmp_path / "console" / "events.jsonl"
    return [json.loads(x)["payload"] for x in p.read_text().splitlines()] if p.exists() else []


def test_commands_are_whitelisted_guarded_and_each_one_is_a_logged_operator_event(console, monkeypatch):
    C, tmp = console
    assert control.handle("/control/command", {"cmd": "BUY"})[0] == 400 and control.handle("/control/command", {"cmd": "WATCHLIST_SET"})[0] == 400
    assert control.handle("/control/nothing", {})[0] == 404
    assert control.handle("/control/command", {"cmd": "START"})[0] == 409                 # no runner alive: Start would do nothing
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1)
    code, out = control.handle("/control/command", {"cmd": "START"})
    assert code == 409 and "watchlist" in out["error"] and not ops(tmp)                   # refused commands are not logged as if they happened
    import aise.live.watch as W

    monkeypatch.setattr(W, "check_watchlist", lambda syms, alpaca=None: {s: {"ok": s != "PENNY", "reasons": [] if s != "PENNY" else ["price 3.00 < $20 floor"]} for s in syms})
    assert control.handle("/control/watchlist", {"symbols": ["aapl", "MSFT"]})[0] == 200 and C.read_state()["watchlist"] == ["AAPL", "MSFT"]
    code, out = control.handle("/control/watchlist", {"symbols": ["AAPL", "PENNY"]})
    assert code == 409 and not out["ok"] and C.read_state()["watchlist"] == ["AAPL", "MSFT"]      # a failing stock needs a typed reason
    assert control.handle("/control/watchlist", {"symbols": ["AAPL", "PENNY"], "override": {"PENNY": "no"}})[0] == 409
    assert control.handle("/control/watchlist", {"symbols": ["AAPL", "PENNY"], "override": {"PENNY": "testing the override path"}})[0] == 200
    for bad in ([], ["AAPL", "AAPL"], ["A B"], ["../x"], "AAPL", ["TOOLONGSYM"]):
        assert control.handle("/control/watchlist", {"symbols": bad})[0] == 400, bad
    n = len(ops(tmp))
    code, out = control.handle("/control/command", {"cmd": "START", "who": "tester <script>"})
    assert code == 200 and out["status"] == "RUNNING" and C.read_state()["status"] == "RUNNING"
    last = ops(tmp)
    assert len(last) == n + 1 and last[-1]["command"] == "START" and last[-1]["who"] == "tester script"
    assert control.handle("/control/command", {"cmd": "PAUSE"})[1]["status"] == "PAUSED" and control.handle("/control/command", {"cmd": "EMERGENCY_STOP"})[1]["status"] == "EMERGENCY_STOP"
    assert [o["command"] for o in ops(tmp)][-3:] == ["START", "PAUSE", "EMERGENCY_STOP"]


def test_launch_is_always_a_dry_run_and_rehearsal_arguments_are_validated(console, monkeypatch):
    C, tmp = console
    calls = []

    class P:
        def poll(self):
            return None

    monkeypatch.setattr(control, "_popen", lambda cmd, **k: (calls.append(cmd) or P()))
    monkeypatch.setitem(control._rehearsal, "proc", None)
    assert control.handle("/control/launch", {"rule": "rm -rf /"})[0] == 400 and control.handle("/control/launch", {"rule": "ma_5_20", "entry": "yolo"})[0] == 400
    code, out = control.handle("/control/launch", {"rule": "ma_5_20", "entry": "patient", "dry_run": False, "paper": True})
    assert code == 200 and len(calls) == 1 and "--dry-run" in calls[0] and calls[0][-4:] == ["--rule", "ma_5_20", "--entry", "patient"]
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1)
    assert control.handle("/control/launch", {"rule": "ma_5_20"})[0] == 409 and len(calls) == 1          # never two runners
    assert control.handle("/control/rehearse", {"rule": "ma_5_20", "symbols": ["AAPL; rm"]})[0] == 400
    assert control.handle("/control/rehearse", {"rule": "nope", "symbols": ["AAPL"]})[0] == 400
    assert control.handle("/control/rehearse", {"rule": "ma_5_20", "symbols": ["AAPL"], "delay": "fast"})[0] == 400
    code, out = control.handle("/control/rehearse", {"rule": "ma_5_20", "symbols": ["aapl", "msft"], "delay": 99})
    assert code == 200 and calls[1][-7:] == ["--symbols", "AAPL,MSFT", "--rule", "ma_5_20", "--delay", "10.0", "--clean"]
    assert control.handle("/control/rehearse", {"rule": "ma_5_20", "symbols": ["AAPL"]})[0] == 409       # one rehearsal at a time
    assert not ops(tmp)                                                                                  # launching never touches the console's state


def _wl_ok(monkeypatch):
    import aise.live.watch as W

    monkeypatch.setattr(W, "check_watchlist", lambda syms, alpaca=None: {s: {"ok": True, "reasons": []} for s in syms})


def test_the_source_of_the_names_is_logged_and_the_list_can_change_while_running_but_not_while_stopping(console, monkeypatch):
    C, tmp = console
    _wl_ok(monkeypatch)
    code, out = control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT"], "source": "Lead!"})
    assert code == 200 and ops(tmp)[-1]["params"]["source"] == "lead" and ops(tmp)[-1]["command"] == "WATCHLIST_SET"      # punctuation and capitals are stripped
    control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT"]})
    assert "source" not in ops(tmp)[-1]["params"]                                                                         # no source given: none logged
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1)
    assert control.handle("/control/command", {"cmd": "START"})[0] == 200                                                 # RUNNING now
    code, out = control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT", "NVDA"]})                              # an add mid-run is fine
    assert code == 200 and C.read_state()["watchlist"] == ["AAPL", "MSFT", "NVDA"] and "owner" not in C.read_state()
    control.handle("/control/command", {"cmd": "PAUSE"})
    assert control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT", "NVDA", "AMD"]})[0] == 200                  # and while paused
    control.handle("/control/command", {"cmd": "STOP"})
    n = len(ops(tmp))
    code, out = control.handle("/control/watchlist", {"symbols": ["MSFT"]})
    assert code == 409 and "stopping" in out["error"] and len(ops(tmp)) == n                                             # refused and not logged as if it happened
    control.handle("/control/command", {"cmd": "EMERGENCY_STOP"})
    assert control.handle("/control/watchlist", {"symbols": ["MSFT"]})[0] == 409


def test_taking_a_stock_off_a_running_list_blocks_new_buys_first_and_keeps_or_sells_its_position(console, monkeypatch):
    C, tmp = console
    from aise.live.owner import owner_state

    _wl_ok(monkeypatch)
    control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT", "NVDA"]})
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1, held=["AAPL", "MSFT"])
    control.handle("/control/command", {"cmd": "START"})
    C.write_heartbeat("sandbox_dry_x", True, "RUNNING", 1, held=["AAPL", "MSFT"])
    code, out = control.handle("/control/watchlist", {"symbols": ["AAPL", "NVDA"]})                                      # MSFT off, default: keep its position
    st = owner_state(C.read_state())
    assert code == 200 and out["removed"] == ["MSFT"] and out["held_kept"] == ["MSFT"] and st.never_buy == {"MSFT"} and st.sell_now == []
    assert C.read_state()["owner"]["never_buy"]["MSFT"]["who"] == "watchlist_remove"
    order = [(o["command"], o["params"].get("call") or "list") for o in ops(tmp) if o["command"] in ("OWNER_CALL", "WATCHLIST_SET")][-2:]
    assert order == [("OWNER_CALL", "NEVER_BUY"), ("WATCHLIST_SET", "list")]                                              # the buy block lands BEFORE the list changes
    code, out = control.handle("/control/watchlist", {"symbols": ["NVDA"], "removed_action": "sell"})                    # AAPL off and sold now
    st = owner_state(C.read_state())
    assert code == 200 and st.never_buy == {"MSFT", "AAPL"} and [x["symbol"] for x in st.sell_now] == ["AAPL"] and out["held_kept"] == []
    code, out = control.handle("/control/watchlist", {"symbols": ["NVDA", "MSFT"]})                                      # MSFT put back: the removal's block lifts
    assert code == 200 and owner_state(C.read_state()).never_buy == {"AAPL"}
    assert control.handle("/control/watchlist", {"symbols": ["NVDA"], "removed_action": "dump"})[0] == 400


def test_a_never_buy_the_owner_set_by_hand_survives_a_re_add_of_that_stock(console, monkeypatch):
    C, tmp = console
    from aise.live.owner import owner_state

    _wl_ok(monkeypatch)
    control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT"]})
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1)
    control.handle("/control/command", {"cmd": "START"})
    C.write_heartbeat("sandbox_dry_x", True, "RUNNING", 1)
    assert control.handle("/control/owner_call", {"call": "NEVER_BUY", "symbol": "MSFT", "who": "owner"})[0] == 200
    control.handle("/control/watchlist", {"symbols": ["AAPL", "MSFT"]})
    assert owner_state(C.read_state()).never_buy == {"MSFT"}


def test_owner_call_endpoint_validates_and_refused_calls_are_not_logged(console):
    C, tmp = console
    from aise.live.owner import owner_state

    n = lambda: len([o for o in ops(tmp) if o["command"] == "OWNER_CALL"])        # noqa: E731
    assert control.handle("/control/owner_call", {"call": "HOLD", "symbol": "AAPL"})[0] == 409          # no runner alive
    C.write_heartbeat("sandbox_dry_x", True, "STOPPED", 1, held=["AAPL"])
    c = C.Console()
    c.command("WATCHLIST_SET", {"symbols": ["AAPL", "MSFT"], "checks": {}})
    c.log.close()
    assert control.handle("/control/owner_call", {"call": "HOLD", "symbol": "AAPL"})[0] == 409          # session not started
    control.handle("/control/command", {"cmd": "START"})
    C.write_heartbeat("sandbox_dry_x", True, "RUNNING", 1, held=["AAPL"])
    for bad in ({"call": "BUY", "symbol": "AAPL"}, {"call": "CLEAR_ALL", "symbol": "AAPL"}, {"call": "HOLD", "symbol": "aapl; rm"}, {"call": "HOLD"}):
        assert control.handle("/control/owner_call", bad)[0] == 400, bad
    assert control.handle("/control/owner_call", {"call": "SELL_NOW", "symbol": "MSFT"})[0] == 409     # not held
    assert control.handle("/control/owner_call", {"call": "HOLD", "symbol": "NVDA"})[0] == 409          # not on the list
    assert n() == 0
    code, out = control.handle("/control/owner_call", {"call": "hold", "symbol": "aapl", "who": "Me!"})
    assert code == 200 and owner_state(C.read_state()).hold == {"AAPL"} and out["owner"]["hold"]["AAPL"]["who"] == "Me"
    assert control.handle("/control/owner_call", {"call": "SELL_NOW", "symbol": "AAPL"})[0] == 200 and n() == 2
    assert control.handle("/control/owner_call", {"call": "RELEASE_HOLD", "symbol": "AAPL"})[0] == 200 and owner_state(C.read_state()).hold == set()
    control.handle("/control/command", {"cmd": "STOP"})
    assert control.handle("/control/owner_call", {"call": "NEVER_BUY", "symbol": "MSFT"})[0] == 409    # a stopping session would not read it
