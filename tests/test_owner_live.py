"""Owner controls wired into the live path: the auditor, the console command, the runner's launch reset, and the control endpoint.
The gate and Sell-now logic themselves are pinned by tests/test_owner_controls_spec.py (against the real engine)."""
from __future__ import annotations

import json

import pytest

from aise import auditor
from aise.live import console as C
from aise.live.owner import owner_state
from test_auditor import audit, bad, build_run, read_log


def _execs(root, run_id):
    return [r["payload"] for r in read_log(root / run_id / "events.jsonl") if r["record_type"] == "execution"]


# ---------------------------------------------------------------- the auditor
def test_an_owner_sell_with_a_matching_call_made_before_it_passes_the_audit(tmp_path):
    cfg = {"call": True}
    run_id, broker = build_run(tmp_path, owner_sell=cfg)
    assert cfg["result"][0]["result"] == "sold"
    ex = [e for e in _execs(tmp_path, run_id) if e["reason"] == "OWNER_SELL_NOW"]
    assert len(ex) == 1 and ex[0]["side"] == "SELL" and ex[0]["bar_time"] == "OWNER-t1" and ex[0]["symbol"] == cfg["symbol"]
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] == "PASS" and not bad(res), bad(res)
    assert res["checks"]["owner_sell_matches_owner_call"]["tested"] == 1 and res["checks"]["owner_sell_matches_owner_call"]["failed"] == 0


def test_an_owner_sell_with_no_call_on_record_is_critical(tmp_path):
    cfg = {"call": False}
    run_id, broker = build_run(tmp_path, owner_sell=cfg)
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] != "PASS" and res["checks"]["owner_sell_matches_owner_call"]["failed"] == 1


def test_a_call_logged_after_the_order_does_not_count(tmp_path):
    cfg = {"call": True, "call_after": True}
    run_id, broker = build_run(tmp_path, owner_sell=cfg)
    res = audit(tmp_path, run_id, broker)
    assert res["verdict"] != "PASS" and res["checks"]["owner_sell_matches_owner_call"]["failed"] == 1


def test_owner_block_counts_as_a_recorded_reason_for_a_decision_without_an_order():
    assert "owner_block" in auditor.EXPLAINING_HEALTH and "OWNER_SELL_NOW" in auditor.FORCED_REASONS


# ---------------------------------------------------------------- the console command
@pytest.fixture
def console(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "CONSOLE_DIR", tmp_path)
    monkeypatch.setattr(C, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(C, "LOGS", tmp_path)
    c = C.Console(who="tester")
    yield c
    c.log.close()


def test_owner_calls_go_into_the_state_with_an_id_and_are_logged(console):
    r = console.command("OWNER_CALL", {"call": "HOLD", "symbol": "aapl"})
    assert r["result"] == "ok"
    st = owner_state(C.read_state())
    assert st.hold == {"AAPL"} and not st.corrupt
    rec = C.read_state()["owner"]["hold"]["AAPL"]
    assert rec["id"] and rec["who"] == "tester" and rec["at"].endswith("Z")
    console.command("OWNER_CALL", {"call": "NEVER_BUY", "symbol": "MSFT"})
    console.command("OWNER_CALL", {"call": "SELL_NOW", "symbol": "AAPL"})
    st = owner_state(C.read_state())
    assert st.never_buy == {"MSFT"} and [x["symbol"] for x in st.sell_now] == ["AAPL"]
    console.command("OWNER_CALL", {"call": "RELEASE_HOLD", "symbol": "AAPL"})
    console.command("OWNER_CALL", {"call": "ALLOW_BUY", "symbol": "MSFT"})
    st = owner_state(C.read_state())
    assert st.hold == set() and st.never_buy == set()
    logged = [json.loads(x)["payload"] for x in (console.log.path).read_text().splitlines() if '"operator"' in x]
    assert [p["params"]["call"] for p in logged if p["command"] == "OWNER_CALL"] == ["HOLD", "NEVER_BUY", "SELL_NOW", "RELEASE_HOLD", "ALLOW_BUY"]
    assert all(p["params"]["id"] for p in logged if p["params"].get("call") in ("HOLD", "NEVER_BUY", "SELL_NOW"))      # the id the auditor matches on


def test_a_bad_call_or_symbol_is_refused_and_changes_nothing(console):
    assert console.command("OWNER_CALL", {"call": "BUY_EVERYTHING", "symbol": "AAPL"})["result"].startswith("refused")
    assert console.command("OWNER_CALL", {"call": "HOLD", "symbol": "aapl; rm"})["result"].startswith("refused")
    assert owner_state(C.read_state()).hold == set()


def test_breaker_reset_and_clear_all_wipe_every_owner_call_but_keep_the_watchlist(console):
    console.command("WATCHLIST_SET", {"symbols": ["AAPL", "MSFT"], "checks": {}})
    console.command("OWNER_CALL", {"call": "HOLD", "symbol": "AAPL"})
    console.command("OWNER_CALL", {"call": "CLEAR_ALL"})
    assert "owner" not in C.read_state() and C.read_state()["watchlist"] == ["AAPL", "MSFT"]
    console.command("OWNER_CALL", {"call": "NEVER_BUY", "symbol": "MSFT"})
    console.command("BREAKER_RESET")
    assert "owner" not in C.read_state() and C.read_state()["watchlist"] == ["AAPL", "MSFT"]


def test_launch_reset_clears_stale_owner_calls_even_when_the_console_was_already_stopped(console, tmp_path):
    from types import SimpleNamespace

    from aise.live import runner

    console.command("OWNER_CALL", {"call": "HOLD", "symbol": "AAPL"})
    assert C.read_state()["status"] == "STOPPED" and C.read_state().get("owner")
    wrote = []
    out = runner.reset_console_on_launch(SimpleNamespace(write=lambda t, p: wrote.append((t, p))))
    assert out["owner_calls_cleared"] is True and "owner" not in C.read_state()


# ---------------------------------------------------------------- the guard
def test_the_guard_does_not_hold_a_sell_now_to_the_stale_decision_price_but_still_holds_a_rule_exit_to_it(tmp_path):
    from test_m5b_guard import ctx, failed, rig

    ex, br, broker, guard, log, state, clock = rig(tmp_path)
    ctx(ex)
    ex.buy("AAPL", 100.0, None)
    ctx(ex, bar="2026-11-05 15:05:00+00:00", reason="EXIT_RULE")
    assert ex.sell("AAPL", 103.0, None) is None and "price_near_decision" in failed(log)          # the rule's exit, 300 bp from the live quote: refused
    ctx(ex, bar="OWNER-x1", reason="OWNER_SELL_NOW")
    assert ex.sell("AAPL", 103.0, None) == 100.0 and not br.state.halted                           # the owner's: goes out at the live quote
