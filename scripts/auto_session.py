"""Start (or stop) the day's paper session by itself, on the days the owner switched it on. Run by systemd timers on the server.

    .venv/bin/python scripts/auto_session.py            morning (09:46 ET, after the 09:41 Scout run; the first bars exist then): pick the names, launch the runner, set the list, press Start (as who="auto_session")
    .venv/bin/python scripts/auto_session.py --stop     after the close: press Stop (the runner closes anything left, writes the audit, exits)
    .venv/bin/python scripts/auto_session.py --check    say what it WOULD do and change nothing
    .venv/bin/python scripts/auto_session.py --recover  (every 10 minutes in market hours) the runner DIED while the session was on (a crash,
                                                        the server ran out of memory or rebooted): launch it again and press Start; it adopts
                                                        what it held from the broker and the ledger (every position has a safety stop there).
                                                        Not after a breaker halt, an Emergency stop or a Stop; at most 3 times a day.

It acts only if logs/console/autostart.json exists and says enabled and lists today. Delete the file (or set "enabled": false) and nothing starts.
    {"enabled": true, "days": ["2026-11-09"], "mode": "paper", "rule": "ml_gbt_q10", "qty": 1, "max_names": 5, "entry": "cross", "quote_retries": 12}
Overnight holds (live/carry.py, default OFF): add "carry": true to let the runner keep names overnight, and optionally "carry_mode": "ASK" (or AUTO /
MANUAL) to set the console's mode in the morning. Names carried from the day before are always put back on the list (they are already held).
"days" is a list of dates, or "weekdays". mode is "paper" (orders go to the Alpaca PAPER account, one share each) or "dry" (decide and log, no orders).
The runner itself refuses a non-paper endpoint, an account that is not flat, and every breaker still applies. Nothing here can place an order.

Names, in order: the list you already set in the cockpit (if the console has one), else today's Scout picks (logs/scout/watchlist_<day>.json,
written by scripts/run_scout.py at 08:30 ET and again at 09:41 ET, when gaps can be seen), each checked against live prices (price $20-$800, spread) and capped at max_names.
Every step is appended to logs/auto_session.log and the console log, so the audit and the cockpit show it.
On the server the systemd unit (scripts/systemd/aise-autosession.service) caps the memory of this process and the runner it starts, so a runaway
runner can never take the 2 GB machine down; KillMode=process lets the runner keep going after this script exits.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.live import console as C  # noqa: E402
from aise.paths import LOGS  # noqa: E402
from aise.scout.scout import ET as ET_NAME  # noqa: E402

ET = ZoneInfo(ET_NAME)

CONFIG = C.CONSOLE_DIR / "autostart.json"
LOG = LOGS / "auto_session.log"
WHO = "auto_session"


def say(msg: str) -> None:
    line = f"{datetime.now(tz=timezone.utc):%Y-%m-%d %H:%M:%S}Z {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_config(today: str) -> tuple[dict | None, str]:
    """-> (config or None, why not). Nothing starts unless the owner wrote this file for today."""
    if not CONFIG.exists():
        return None, f"{CONFIG} does not exist: auto-start is off"
    try:
        cfg = json.loads(CONFIG.read_text())
    except ValueError as e:
        return None, f"{CONFIG} is not readable ({e}): auto-start is off"
    if not cfg.get("enabled"):
        return None, "autostart.json says enabled: false"
    days = cfg.get("days", [])
    d = datetime.fromisoformat(today)
    if not (days == "weekdays" and d.weekday() < 5) and not (isinstance(days, list) and today in days):
        return None, f"{today} is not one of the days in autostart.json ({days})"
    if cfg.get("mode", "paper") not in ("paper", "dry"):
        return None, f"mode must be paper or dry, not {cfg.get('mode')!r}"
    if float(cfg.get("qty", 1)) != 1.0:
        return None, "qty must be 1 (one share a trade) until the live path has run a clean day"
    return cfg, ""


def pick_names(today: str, max_names: int, alpaca=None) -> tuple[list[str], dict, str]:
    """-> (symbols, checks, where they came from). The owner's own list wins; else the Scout's picks. Every name must pass the live eligibility check."""
    from aise.live.watch import check_watchlist

    mine = list(C.read_state().get("watchlist") or [])
    source = "the list set in the cockpit"
    if not mine:
        p = LOGS / "scout" / f"watchlist_{today}.json"
        if not p.exists():
            return [], {}, f"no list in the console and no Scout file for {today} ({p.name})"
        mine = [str(s).upper() for s in json.loads(p.read_text()).get("symbols", [])]
        source = f"the Scout's picks for {today}"
    checks = check_watchlist(mine, alpaca)
    ok = [s for s in mine if checks.get(s, {}).get("ok")]
    for s in mine:
        if s not in ok:
            say(f"skipped {s}: {'; '.join(checks.get(s, {}).get('reasons') or ['no check result'])}")
    # the feed is still settling (no quote yet, or the opening minutes' very wide spreads): wait and look again instead of giving up
    quote_only = lambda rs: bool(rs) and all(r == "no quote" or str(r).startswith("half-spread") for r in rs)      # noqa: E731
    pick_names.only_missing_quotes = bool(mine) and not ok and all(quote_only(checks.get(s, {}).get("reasons") or []) for s in mine)
    return ok[:max_names], {s: checks[s] for s in ok[:max_names]}, source


def trading_today(a, today: str) -> bool:
    clk = a.clock()
    import pandas as pd

    nxt = pd.Timestamp(clk["next_open"]).tz_convert(ET_NAME).date().isoformat() if not clk.get("is_open") else today
    return nxt == today


_sleep = time.sleep      # tests replace this


def _wait(pred, seconds: float, step: float = 3.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def launch_runner(cfg: dict) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "aise.live.runner", "--rule", cfg.get("rule", "ml_gbt_q10"), "--qty", "1", "--entry", cfg.get("entry", "cross")]
    if cfg.get("mode", "paper") == "dry":
        cmd.append("--dry-run")
    if cfg.get("carry") is True:
        cmd.append("--allow-carry")
    LOGS.mkdir(exist_ok=True)
    return subprocess.Popen(cmd, cwd=ROOT, stdout=open(LOGS / "sandbox_runner.out", "ab"), stderr=subprocess.STDOUT, start_new_session=True,
                            env={**os.environ, "PYTHONUNBUFFERED": "1"})


def console(cmd: str, params: dict | None = None) -> dict:
    c = C.Console(who=WHO)
    try:
        return c.command(cmd, params)
    finally:
        c.log.close()


def morning(check_only: bool = False, *, now: datetime | None = None, alpaca=None, launch=launch_runner) -> int:
    today = (now or datetime.now(tz=ET)).astimezone(ET).date().isoformat()
    cfg, why = load_config(today)
    if cfg is None:
        say(f"not starting: {why}")
        return 0
    if alpaca is None:
        from aise.alpaca import Alpaca

        alpaca = Alpaca()
    if not trading_today(alpaca, today):
        say(f"not starting: the market is not open today ({today})")
        return 0
    names, checks, source = pick_names(today, int(cfg.get("max_names", 5)), alpaca)
    for k in range(int(cfg.get("quote_retries", 12))):       # the feed can be silent for a few minutes around the open: wait for quotes, do not give up at once
        if names or not getattr(pick_names, "only_missing_quotes", False):
            break
        say(f"no usable quotes yet for any of the names (missing or still wide after the open); looking again in 60 s ({k + 1} of {int(cfg.get('quote_retries', 12))})")
        _sleep(60)
        names, checks, source = pick_names(today, int(cfg.get("max_names", 5)), alpaca)
    from aise.live import carry as CY

    led = CY.load_ledger(CY.LEDGER_DRY if cfg.get("mode") == "dry" else CY.LEDGER) or {}
    carried = [x for x in sorted(led) if x not in names]
    if carried:                                   # held since yesterday: followed whatever the list says (the runner adopts them)
        names = names + carried
        checks.update({x: {"ok": True, "reasons": ["carried overnight"]} for x in carried})
        say(f"carried from the previous session: {', '.join(carried)} (added to the list)")
    if not names:
        say(f"NOT STARTING: no eligible names ({source}). Set a list in the cockpit and press Start yourself.")
        return 2
    say(f"{'would start' if check_only else 'starting'} a {cfg.get('mode', 'paper').upper()} session on {', '.join(names)} with {cfg.get('rule', 'ml_gbt_q10')} (names from {source})")
    if check_only:
        return 0
    hb = C.read_heartbeat()
    if hb.get("alive"):
        say(f"a runner is already running ({hb.get('run_id')}, {hb.get('status')}); leaving it alone")
        return 0
    proc = launch(cfg)
    say(f"runner launched (pid {proc.pid}); waiting for it to report in STOPPED")
    if not _wait(lambda: C.read_heartbeat().get("alive") and proc.poll() is None, 180):
        say(f"NOT STARTED: the runner did not report in within 3 minutes (exit code {proc.poll()}). See logs/sandbox_runner.out")
        return 2
    if not _wait(lambda: C.read_state().get("status") == "STOPPED", 30):
        say(f"NOT STARTED: the console says {C.read_state().get('status')}, not STOPPED")
        return 2
    res = console("WATCHLIST_SET", {"symbols": names, "checks": checks, "source": "auto_session"})
    if res["result"] != "ok":
        say(f"NOT STARTED: the list was refused ({res['result']})")
        return 2
    if cfg.get("carry") is True and str(cfg.get("carry_mode", "")).upper() in ("ASK", "AUTO", "MANUAL", "OFF"):
        console("CARRY_MODE", {"mode": str(cfg["carry_mode"]).upper()})
    res = console("START", {"reason": f"auto_session: {source}"})
    say(f"START sent: console is {res['state']['status']}. The runner begins deciding when the market opens (the ML brain warms up first).")
    return 0


MAX_RECOVERIES = 3


def _last_run_ended_on_purpose(root: Path) -> tuple[bool, str]:
    """Did the newest sandbox run end by itself (halt, Stop, refused start)? A crash leaves no such record."""
    runs = sorted((p for p in Path(root).glob("sandbox_*") if (p / "events.jsonl").exists()), key=lambda p: (p / "events.jsonl").stat().st_mtime)
    if not runs:
        return False, ""
    tail = (runs[-1] / "events.jsonl").read_text().splitlines()[-400:]
    for line in reversed(tail):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        st = (r.get("payload") or {}).get("stage")
        if r.get("record_type") == "health" and st in ("halted", "stopped_keeping_carry", "refused_not_flat"):
            return True, f"{runs[-1].name} ended with {st}"
    return False, runs[-1].name


def recover(*, now: datetime | None = None, alpaca=None, launch=launch_runner) -> int:
    today = (now or datetime.now(tz=ET)).astimezone(ET).date().isoformat()
    cfg, why = load_config(today)
    if cfg is None:
        return 0
    hb, st = C.read_heartbeat(), C.read_state()
    if hb.get("alive") or st.get("status") not in ("RUNNING", "PAUSED"):
        return 0                                             # running fine, or nobody wants it running
    if alpaca is None:
        from aise.alpaca import Alpaca

        alpaca = Alpaca()
    clk = alpaca.clock()
    import pandas as pd

    if not clk.get("is_open") or (pd.Timestamp(clk["next_close"]) - pd.Timestamp.now(tz="UTC")).total_seconds() < 15 * 60:
        return 0
    on_purpose, what = _last_run_ended_on_purpose(LOGS)
    if on_purpose:
        say(f"not recovering: {what} (a halt, a Stop or a refused start needs you)")
        return 0
    count_f = C.CONSOLE_DIR / f"recoveries_{today}.json"
    n = json.loads(count_f.read_text()).get("n", 0) if count_f.exists() else 0
    if n >= MAX_RECOVERIES:
        say(f"not recovering: already relaunched {n} times today")
        return 0
    count_f.write_text(json.dumps({"n": n + 1}))
    status_before = st.get("status")
    say(f"RECOVERY {n + 1}: the runner is gone ({what or 'no run log'}) while the session was {status_before}; launching it again")
    proc = launch(cfg)
    if not _wait(lambda: C.read_heartbeat().get("alive") and proc.poll() is None, 180) or not _wait(lambda: C.read_state().get("status") == "STOPPED", 30):
        say(f"RECOVERY FAILED: the runner did not come back (exit code {proc.poll()}). See logs/sandbox_runner.out")
        return 2
    res = console("START", {"reason": f"auto_session: recovery {n + 1} after the runner died"})
    if status_before == "PAUSED":
        console("PAUSE", {"reason": "auto_session: it was paused before the crash"})
    say(f"RECOVERED: console is {C.read_state().get('status')}; the runner adopts what it held from the broker and the ledger")
    return 0


def stop() -> int:
    hb, st = C.read_heartbeat(), C.read_state()
    if not hb.get("alive") or st.get("status") not in ("RUNNING", "PAUSED"):
        say(f"nothing to stop (runner alive={bool(hb.get('alive'))}, console {st.get('status')})")
        return 0
    res = console("STOP", {"reason": "auto_session: after the close"})
    say(f"STOP sent: console is {res['state']['status']}; the runner closes anything left (except names carried overnight with their stops), audits the run and exits")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--check", action="store_true", help="print what it would do; change nothing")
    ap.add_argument("--recover", action="store_true", help="relaunch a runner that died while the session was on")
    a = ap.parse_args(argv)
    if a.recover:
        return recover()
    return stop() if a.stop else morning(check_only=a.check)


if __name__ == "__main__":
    sys.exit(main())
