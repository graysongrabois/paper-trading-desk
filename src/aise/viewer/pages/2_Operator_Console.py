"""Operator console (UI-OP1–OP5): the ONE page that writes, and only operator events. Separate control
channel from the read-only viewer; the engine starts STOPPED and trades only after START (R17.11)."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from aise.viewer.common import CSS, ET, read_events, runs_list
from aise.live.console import Console, read_heartbeat, read_state
from aise.engine.breakers import BreakerLimits

st.set_page_config(page_title="Operator console", layout="wide")
st.markdown(CSS + '<div class="banner paper">PAPER ONLY · OPERATOR CONSOLE · every click is a logged operator event</div>', unsafe_allow_html=True)
state = read_state()
status = state.get("status", "STOPPED")
colors = {"RUNNING": "green", "PAUSED": "orange", "STOPPED": "gray", "STOPPING": "orange", "EMERGENCY_STOP": "red"}
st.markdown(f"### Engine state: :{colors.get(status, 'gray')}[{status}]")
st.caption(f"last command: {state.get('last_command')} · watchlist: {state.get('watchlist')}")

hb = read_heartbeat()
if hb["alive"]:
    st.success(f"Sandbox runner is ALIVE ({'DRY RUN: no orders' if hb.get('dry_run') else 'paper orders enabled'}) · run {hb['run_id']} · last heartbeat {hb['age_s']:.0f} s ago")
else:
    st.error("No sandbox runner is running, so START would do nothing. In a terminal run:  ./scripts/start_sandbox.sh --dry-run   (decisions only)  or  ./scripts/start_sandbox.sh  (paper orders).")
import subprocess  # noqa: E402

from aise.paths import ROOT as _ROOT, LOGS as _LOGS  # noqa: E402

st.subheader("1 · Launch")
if hb["alive"]:
    st.caption("A runner is already running; nothing to launch.")
elif st.button("🚀 Launch the dry-run sandbox (no orders; it waits for your START)", type="primary"):
    (_LOGS / "sandbox_runner.out").parent.mkdir(exist_ok=True)
    subprocess.Popen(["bash", str(_ROOT / "scripts" / "start_sandbox.sh"), "--dry-run"], cwd=_ROOT, stdout=open(_LOGS / "sandbox_runner.out", "ab"),
                     stderr=subprocess.STDOUT, start_new_session=True)
    st.success("Runner launching. It starts STOPPED. Set a watchlist below, then press START. (Output: logs/sandbox_runner.out)")
st.subheader("2 · Watchlist · 3 · START")
who = st.text_input("Operator name (recorded with every command)", value="operator")
c = st.columns(5)
cmd = None
if c[0].button("▶ START", type="primary", disabled=status == "RUNNING"):
    cmd = "START"
if c[1].button("⏸ PAUSE", disabled=status != "RUNNING"):
    cmd = "PAUSE"
if c[2].button("⏵ RESUME", disabled=status != "PAUSED"):
    cmd = "RESUME"
if c[3].button("⏹ STOP", disabled=status not in ("RUNNING", "PAUSED")):
    cmd = "STOP"
if c[4].button("🛑 EMERGENCY STOP"):
    cmd = "EMERGENCY_STOP"
if cmd:
    if cmd == "START" and not state.get("watchlist"):
        st.error("Set a watchlist first; START with an empty watchlist does nothing.")
    else:
        res = Console(who=who).command(cmd)
        st.success(f"{cmd} recorded: {res['result']}")
        st.rerun()
if status == "EMERGENCY_STOP" and st.button("Acknowledge and reset after emergency stop (manual restart required)"):
    Console(who=who).command("BREAKER_RESET")
    st.rerun()

from aise.live.watch import suggest_watchlist  # noqa: E402

st.markdown("**Suggested names** (from our own data; the badge says how well we know the stock)")
sug = suggest_watchlist(8)
st.dataframe(pd.DataFrame(sug)[["symbol", "badge", "why", "last_price"]].rename(columns={"last_price": "last price in our data"}), use_container_width=True)
if st.button("Use the 5 best well-known names that pass the live price check right now"):
    from aise.live.watch import check_watchlist

    pool = [r["symbol"] for r in suggest_watchlist(30) if r["badge"] == "Well known"]
    checks = check_watchlist(pool)
    ok = [x for x in pool if checks[x]["ok"]][:5]
    skipped = {x: "; ".join(checks[x]["reasons"]) for x in pool if not checks[x]["ok"]}
    if len(ok) < 3:
        st.session_state["wl_msg"] = ("warning", f"Only {len(ok)} names pass the live price check right now ({ok}). Try again in a few minutes, or type names below. Skipped: {skipped}")
    else:
        res = Console(who=who).command("WATCHLIST_SET", {"symbols": ok, "checks": {x: checks[x] for x in ok}, "override": {}})
        st.session_state["wl_msg"] = ("success" if res["result"] == "ok" else "warning", f"Watchlist set to {ok} ({res['result']}). Skipped because the live price gap is too wide or the price is out of range: {skipped}")
    st.rerun()
if st.session_state.get("wl_msg"):
    getattr(st, st.session_state["wl_msg"][0])(st.session_state["wl_msg"][1])
st.subheader("Watchlist editor (eligibility: price ≥ $20, spread cap, identity, ≤ 30 names)")
syms_text = st.text_input("Symbols, comma-separated", value=",".join(state.get("watchlist", [])))
override_text = st.text_input("Override symbols (typed reason required)", value="")
reason = st.text_input("Override reason", value="")
if st.button("Check eligibility and set watchlist"):
    syms = [s.strip().upper() for s in syms_text.split(",") if s.strip()]
    from aise.live.watch import check_watchlist

    checks = check_watchlist(syms)
    st.dataframe(pd.DataFrame(checks).T, use_container_width=True)
    override = {}
    if override_text.strip():
        if len(reason.strip()) < 5:
            st.error("an override needs a typed reason")
        else:
            override = {s.strip().upper(): reason for s in override_text.split(",") if s.strip()}
    res = Console(who=who).command("WATCHLIST_SET", {"symbols": syms, "checks": checks, "override": override})
    (st.success if res["result"] == "ok" else st.warning)(res["result"])
    st.caption("Operator-chosen names are EXPLORATORY (R17.3): their results never feed the promotion gate.")

st.subheader("Breaker gauges (placeholders from R17.4; from the latest sandbox run's records)")
L = BreakerLimits()
runs = [r for r in runs_list() if r.startswith("sandbox")]
ex = br = hl = pd.DataFrame()
if runs:
    ev = read_events(runs[0])
    if len(ev):
        ex = ev[ev.record_type == "execution"]
        br = ev[ev.record_type == "breaker"]
        hl = ev[ev.record_type == "health"]
today = pd.Timestamp.now(tz=ET).date()
orders_today = int(len(ex[ex["event_time"].dt.tz_convert(ET).dt.date == today])) if len(ex) else 0
bought_today = float(sum((p.get("fill_price") or 0) * (p.get("qty") or 0) for p in ex["payload"] if p.get("side") == "BUY")) if len(ex) else 0.0
g = st.columns(4)
g[0].metric("orders today / cap", f"{orders_today} / {L.max_orders_per_day}")
g[1].metric("bought today / cap", f"${bought_today:,.0f} / ${L.max_bought_per_day:,.0f}")
g[2].metric("exposure cap", f"${L.max_gross_exposure:,.0f} (per symbol ${L.max_symbol_exposure:,.0f})")
g[3].metric("loss stops", f"day {L.daily_loss_limit:+.0f} · cumulative {L.cumulative_loss_stop:+.0f}")
if len(hl):
    last = hl.iloc[-1]["payload"]
    st.caption(f"last health: {json.dumps({k: last.get(k) for k in ('stage', 'status', 'free_disk_gb', 'latency_ms', 'halted')})}")
if len(br):
    st.error(f"last breaker trip: {br.iloc[-1]['payload']}")
else:
    st.caption("no breaker trips recorded in the latest sandbox run")

st.subheader("Operator event list (read-only)")
ev = read_events("console")
if len(ev):
    ops = ev[ev.record_type == "operator"]
    st.dataframe(pd.DataFrame({"at": ops["committed_at"].dt.tz_convert(ET), "command": ops["payload"].apply(lambda p: p["command"]),
                               "who": ops["payload"].apply(lambda p: p["who"]), "result": ops["payload"].apply(lambda p: p.get("result"))}).sort_values("at", ascending=False),
                 use_container_width=True)
st.caption("UI-OP5: confirmatory evaluation runs ignore watchlist edits; this console only steers the sandbox.")
