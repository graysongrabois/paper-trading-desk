"""scripts/auto_session.py: starts the day's session by itself, only when the owner switched it on for that day; stops it after the close.
No network, no real runner: a fake Alpaca, a stubbed eligibility check and a fake launcher."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from aise.live import console as C
from zoneinfo import ZoneInfo

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "auto_session.py"
DAY = "2026-11-09"                                            # a Monday
NOW = datetime(2026, 11, 9, 9, 5, tzinfo=ZoneInfo("America/New_York"))


@pytest.fixture
def A(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("auto_session_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    cdir = tmp_path / "console"
    for mod in (C,):
        monkeypatch.setattr(mod, "CONSOLE_DIR", cdir)
        monkeypatch.setattr(mod, "STATE_FILE", cdir / "state.json")
        monkeypatch.setattr(mod, "HEARTBEAT_FILE", cdir / "heartbeat.json")
        monkeypatch.setattr(mod, "LOGS", tmp_path)
    monkeypatch.setattr(m, "LOGS", tmp_path)
    monkeypatch.setattr(m, "CONFIG", cdir / "autostart.json")
    monkeypatch.setattr(m, "LOG", tmp_path / "auto_session.log")
    monkeypatch.setattr(m, "_wait", lambda pred, seconds, step=3.0: pred())
    m.slept = []
    monkeypatch.setattr(m, "_sleep", lambda s: m.slept.append(s))
    (tmp_path / "scout").mkdir()
    cdir.mkdir()
    import aise.live.watch as W

    monkeypatch.setattr(W, "check_watchlist", lambda syms, alpaca=None: {s: ({"ok": False, "reasons": ["price 3.00 < $20 floor"]} if s == "PENNY" else {"ok": True, "reasons": []}) for s in syms})
    m.tmp = tmp_path
    return m


def cfg(A, **kw):
    c = {"enabled": True, "days": [DAY], "mode": "paper", "rule": "ml_gbt_q10", "qty": 1, "max_names": 3, **kw}
    A.CONFIG.write_text(json.dumps(c))


def scout(A, syms):
    (A.tmp / "scout" / f"watchlist_{DAY}.json").write_text(json.dumps({"symbols": syms}))


def alpaca(open_now=False, next_open="2026-11-09T14:30:00Z"):
    return NS(clock=lambda: {"is_open": open_now, "next_open": next_open, "next_close": "2026-11-09T21:00:00Z"})


class Launch:
    """Stands in for the runner: reports in alive and STOPPED, like the real one after its launch reset."""

    def __init__(self):
        self.calls = []

    def __call__(self, c):
        self.calls.append(c)
        C.write_heartbeat("sandbox_x", c["mode"] == "dry", "STOPPED", 4242)
        return NS(pid=4242, poll=lambda: None)


def ops():
    p = C.CONSOLE_DIR / "events.jsonl"
    return [json.loads(x)["payload"] for x in p.read_text().splitlines()] if p.exists() else []


def test_nothing_starts_without_a_config_for_today(A):
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls                 # no file
    cfg(A, days=["2026-11-10"])
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls                 # another day
    cfg(A, enabled=False)
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls                 # switched off
    A.CONFIG.write_text("{not json")
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls                 # unreadable = off
    assert not ops()


@pytest.mark.parametrize("bad", [{"qty": 5}, {"mode": "real"}])
def test_it_refuses_a_bigger_size_or_an_unknown_mode(A, bad):
    cfg(A, **bad)
    scout(A, ["AAA"])
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls


def test_weekdays_means_monday_to_friday_only(A):
    cfg(A, days="weekdays")
    assert A.load_config(DAY)[0] is not None and A.load_config("2026-11-14")[0] is None                  # a Saturday


def test_no_session_on_a_day_the_market_is_closed(A):
    cfg(A)
    scout(A, ["AAA"])
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(next_open="2026-11-10T14:30:00Z"), launch=launch) == 0 and not launch.calls


def test_the_morning_picks_the_scouts_eligible_names_launches_sets_the_list_and_presses_start_as_auto_session(A):
    cfg(A, max_names=3)
    scout(A, ["AAA", "PENNY", "BBB", "CCC", "DDD"])
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0
    assert len(launch.calls) == 1 and launch.calls[0]["mode"] == "paper"
    st = C.read_state()
    assert st["status"] == "RUNNING" and st["watchlist"] == ["AAA", "BBB", "CCC"]                          # the ineligible name skipped, capped at 3
    cmds = [(o["command"], o["who"]) for o in ops()]
    assert cmds == [("WATCHLIST_SET", "auto_session"), ("START", "auto_session")]                          # the list first, then Start
    assert ops()[0]["params"]["source"] == "auto_session"
    log = A.LOG.read_text()
    assert "skipped PENNY" in log and "starting a PAPER session on AAA, BBB, CCC" in log and "START sent" in log


def test_a_list_the_owner_already_set_wins_over_the_scout(A):
    cfg(A)
    scout(A, ["AAA", "BBB"])
    c = C.Console()
    c.command("WATCHLIST_SET", {"symbols": ["MINE1", "MINE2"], "checks": {}})
    c.log.close()
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and C.read_state()["watchlist"] == ["MINE1", "MINE2"]


def test_no_eligible_names_means_no_launch_and_a_clear_message(A):
    cfg(A)
    scout(A, ["PENNY"])
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 2 and not launch.calls and "NOT STARTING: no eligible names" in A.LOG.read_text()
    A.LOG.unlink()
    (A.tmp / "scout" / f"watchlist_{DAY}.json").unlink()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 2 and not launch.calls                    # no Scout file either


def test_a_runner_that_is_already_going_is_left_alone(A):
    cfg(A)
    scout(A, ["AAA"])
    C.write_heartbeat("sandbox_y", False, "RUNNING", 99)
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls and not ops()


def test_check_mode_changes_nothing(A):
    cfg(A)
    scout(A, ["AAA"])
    launch = Launch()
    assert A.morning(check_only=True, now=NOW, alpaca=alpaca(), launch=launch) == 0 and not launch.calls and not ops() and "would start" in A.LOG.read_text()


def test_dry_mode_launches_a_dry_run(A):
    cfg(A, mode="dry")
    scout(A, ["AAA"])
    launch = Launch()
    A.morning(now=NOW, alpaca=alpaca(), launch=launch)
    assert launch.calls[0]["mode"] == "dry" and "DRY session" in A.LOG.read_text()


def test_stop_presses_stop_only_on_a_running_session(A):
    assert A.stop() == 0 and not ops()                                                                     # nothing running
    C.write_heartbeat("sandbox_x", False, "RUNNING", 4242)
    c = C.Console()
    c.command("START")
    c.log.close()
    assert A.stop() == 0 and C.read_state()["status"] == "STOPPING" and ops()[-1]["command"] == "STOP" and ops()[-1]["who"] == "auto_session"


def test_it_waits_for_quotes_when_the_feed_is_silent_and_starts_once_they_appear(A, monkeypatch):
    import aise.live.watch as W

    cfg(A, quote_retries=5)
    scout(A, ["AAA", "BBB"])
    calls = {"n": 0}

    def silent_then_alive(syms, alpaca=None):
        calls["n"] += 1
        return {s: ({"ok": False, "reasons": ["no quote"]} if calls["n"] < 3 else {"ok": True, "reasons": []}) for s in syms}
    monkeypatch.setattr(W, "check_watchlist", silent_then_alive)
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 0 and len(launch.calls) == 1
    assert A.slept == [60, 60] and C.read_state()["watchlist"] == ["AAA", "BBB"]


def test_it_gives_up_after_the_retries_and_does_not_wait_for_a_name_that_failed_for_a_real_reason(A, monkeypatch):
    import aise.live.watch as W

    cfg(A, quote_retries=3)
    scout(A, ["AAA"])
    monkeypatch.setattr(W, "check_watchlist", lambda syms, alpaca=None: {s: {"ok": False, "reasons": ["no quote"]} for s in syms})
    launch = Launch()
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 2 and not launch.calls and A.slept == [60, 60, 60]
    A.slept.clear()
    monkeypatch.setattr(W, "check_watchlist", lambda syms, alpaca=None: {s: {"ok": False, "reasons": ["price 3.00 < $20 floor"]} for s in syms})
    assert A.morning(now=NOW, alpaca=alpaca(), launch=launch) == 2 and A.slept == []                       # a real failure: no waiting


# ---------------- recovery (2026-11-08): a runner that DIED while the session was on is relaunched; a deliberate end is not
def dead_runner_running_session(A, last_stage=None):
    import os
    cfg(A)
    C.write_heartbeat("sandbox_old", False, "RUNNING", 999999)          # a pid that is not alive: the heartbeat reads as dead
    hb = json.loads(C.HEARTBEAT_FILE.read_text())
    from datetime import timedelta, timezone
    hb["at"] = (datetime.now(tz=timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")      # an hour old
    C.HEARTBEAT_FILE.write_text(json.dumps(hb))
    st = C.read_state()
    st.update(status="RUNNING", watchlist=["AAA"])
    C.STATE_FILE.write_text(json.dumps(st))
    run = A.tmp / "sandbox_20261109T144600Z"
    run.mkdir()
    lines = [json.dumps({"record_type": "health", "payload": {"stage": "bar_processed"}})]
    if last_stage:
        lines.append(json.dumps({"record_type": "health", "payload": {"stage": last_stage}}))
    (run / "events.jsonl").write_text("\n".join(lines) + "\n")


def open_market():
    from datetime import timedelta, timezone
    return NS(clock=lambda: {"is_open": True, "next_close": (datetime.now(tz=timezone.utc) + timedelta(hours=3)).isoformat(), "next_open": "2026-11-10T14:30:00Z"})


def test_recover_relaunches_a_runner_that_died_and_presses_start(A):
    dead_runner_running_session(A)
    assert not C.read_heartbeat().get("alive")
    launch = Launch()

    def relaunch(c):
        out = launch(c)
        st = C.read_state(); st["status"] = "STOPPED"; C.STATE_FILE.write_text(json.dumps(st))      # what the real runner's launch reset does
        return out
    assert A.recover(now=NOW, alpaca=open_market(), launch=relaunch) == 0
    assert len(launch.calls) == 1 and C.read_state()["status"] == "RUNNING"
    assert "RECOVERED" in (A.tmp / "auto_session.log").read_text()


@pytest.mark.parametrize("stage", ["halted", "stopped_keeping_carry", "refused_not_flat"])
def test_recover_leaves_a_deliberate_end_alone(A, stage):
    dead_runner_running_session(A, stage)
    launch = Launch()
    assert A.recover(now=NOW, alpaca=open_market(), launch=launch) == 0 and not launch.calls


def test_recover_does_nothing_when_the_market_is_closed_or_the_session_was_stopped_and_gives_up_after_three(A):
    dead_runner_running_session(A)
    launch = Launch()
    assert A.recover(now=NOW, alpaca=alpaca(open_now=False), launch=launch) == 0 and not launch.calls
    st = C.read_state(); st["status"] = "STOPPED"; C.STATE_FILE.write_text(json.dumps(st))
    assert A.recover(now=NOW, alpaca=open_market(), launch=launch) == 0 and not launch.calls
    (C.CONSOLE_DIR / f"recoveries_{DAY}.json").write_text(json.dumps({"n": 3}))
    st["status"] = "RUNNING"; C.STATE_FILE.write_text(json.dumps(st))
    assert A.recover(now=NOW, alpaca=open_market(), launch=launch) == 0 and not launch.calls
