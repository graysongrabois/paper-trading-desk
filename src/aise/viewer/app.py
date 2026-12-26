"""Read-only viewer (UI_REQUIREMENTS §4, §4b, §7): registry browser, replay of selected decisions
with the chart as of the event clock (no future bar drawn), the pipeline view for one decision,
the positions board and the operator state. It opens the registry read-only and never writes.

Run:  .venv/bin/streamlit run src/aise/viewer/app.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from aise.data.bars import load_bars  # noqa: E402
from aise.paths import LOGS, RAW, REGISTRY  # noqa: E402

st.set_page_config(page_title="AI-Stock-Ecosystem viewer", layout="wide")
ET = "America/New_York"


@st.cache_data(ttl=30)
def registry_table(name: str) -> pd.DataFrame:
    db = REGISTRY / "registry.sqlite"
    if not db.exists():
        return pd.DataFrame()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)  # read-only connection (R5.2)
    try:
        return pd.read_sql_query(f"SELECT * FROM {name}", con)
    finally:
        con.close()


@st.cache_data(ttl=15)
def read_events(run_id: str, limit: int = 200000) -> pd.DataFrame:
    p = LOGS / run_id / "events.jsonl"
    if not p.exists():
        return pd.DataFrame()
    rows = []
    with open(p) as f:
        for i, line in enumerate(f):
            if i >= limit:
                break
            rows.append(json.loads(line))
    return pd.DataFrame(rows)


def runs_list() -> list[str]:
    return sorted([p.name for p in LOGS.iterdir() if (p / "events.jsonl").exists()], reverse=True) if LOGS.exists() else []


st.title("AI-Stock-Ecosystem — read-only viewer")
st.caption("Paper only. Nothing here is evidence of profitability: results are diagnostics until they survive costs, correction, the sealed sample and a forward window (R11.1).")

tab_runs, tab_replay, tab_board, tab_ops = st.tabs(["Registry", "Replay a decision", "Positions board", "Operator state"])

with tab_runs:
    st.subheader("Declarations (frozen)")
    st.dataframe(registry_table("declarations"), use_container_width=True)
    st.subheader("Trials (every evaluation counts toward K)")
    trials = registry_table("trials")
    if len(trials):
        show = trials[["k_index", "track", "family", "rule_id", "tag", "cost_multiplier", "delay_bars", "window_start", "window_end", "status", "created_at"]]
        st.dataframe(show, use_container_width=True, height=300)
        sel = st.selectbox("Trial summary", trials["trial_id"])
        s = json.loads(trials.set_index("trial_id").loc[sel, "summary"] or "{}")
        if s:
            st.json(s.get("primary", s))
            if "variants" in s:
                v = pd.DataFrame(s["variants"]).T
                st.write("Sensitivity (cost × delay): mean net daily (bp) and daily Sharpe")
                st.dataframe((v[["mean_net_daily", "sharpe_daily", "n_trades", "trade_share"]].assign(mean_net_daily=lambda d: d.mean_net_daily * 1e4)).round(3))
            rp = trials.set_index("trial_id").loc[sel, "returns_path"]
            if rp and Path(rp).exists():
                r = pd.read_parquet(rp)
                eq = (1 + r["net_return"]).cumprod()
                st.line_chart(pd.DataFrame({"net equity (notional, 1 = start)": eq.values}, index=pd.to_datetime(r["date"])))
    else:
        st.info("No trials yet.")
    st.subheader("Design-data ledger and sealed-sample looks")
    c1, c2 = st.columns(2)
    c1.dataframe(registry_table("ledger"), use_container_width=True)
    c2.dataframe(registry_table("looks"), use_container_width=True)

with tab_replay:
    runs = runs_list()
    run = st.selectbox("Run (event log)", runs) if runs else None
    if run:
        ev = read_events(run)
        if len(ev):
            dec = ev[ev["record_type"] == "decision"].copy()
            dec["symbol"] = dec["payload"].apply(lambda p: p.get("symbol"))
            dec["action"] = dec["payload"].apply(lambda p: p.get("action"))
            dec["reason"] = dec["payload"].apply(lambda p: p.get("reason_code"))
            syms = sorted(dec["symbol"].dropna().unique())
            sym = st.selectbox("Symbol", syms) if syms else None
            if sym:
                d = dec[dec["symbol"] == sym].reset_index(drop=True)
                only_actions = st.checkbox("Only BUY/SELL decisions", value=True)
                dd = d[d["action"] != "HOLD"] if only_actions else d
                if len(dd):
                    idx = st.slider("Event clock: decision number", 0, len(dd) - 1, 0)
                    row = dd.iloc[idx]
                    clock_t = pd.Timestamp(row["event_time"])
                    avail = row["available_at"]
                    track = row["payload"].get("track", "daily")
                    bars = load_bars(sym, "daily" if track == "daily" else "5min")
                    bars = bars[bars["t"] <= clock_t].tail(120)  # as of the clock: no future bar is drawn
                    fig = go.Figure(data=[go.Candlestick(x=bars["t"].dt.tz_convert(ET), open=bars["o"], high=bars["h"], low=bars["l"], close=bars["c"])])
                    marks = d[(d["event_time"] <= row["event_time"]) & (d["action"] != "HOLD")]
                    if len(marks):
                        fig.add_trace(go.Scatter(x=pd.to_datetime(marks["event_time"]).dt.tz_convert(ET), y=marks["payload"].apply(lambda p: p["features"].get("close")),
                                                 mode="markers", marker=dict(size=10, symbol=["triangle-up" if a == "BUY" else "triangle-down" for a in marks["action"]],
                                                                             color=["green" if a == "BUY" else "red" for a in marks["action"]]), name="decisions"))
                    fig.update_layout(height=420, xaxis_rangeslider_visible=False, title=f"{sym} as of {clock_t.tz_convert(ET)} (engine clock; available_at {avail})")
                    st.plotly_chart(fig, use_container_width=True)
                    st.markdown("**Pipeline view: why this decision was made**")
                    p = row["payload"]
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Action", p["action"])
                    c2.metric("Signal", int(p["signal"]))
                    c3.metric("Reason", p["reason_code"])
                    st.write({"rule": p.get("rule_id"), "params": p.get("module_versions", {}).get("params"), "bar_time": p.get("bar_time"),
                              "available_at": avail, "committed_at": row["committed_at"], "record_id": row["record_id"],
                              "content_hash": row["content_hash"][:16], "code_hash": row["code_hash"][:16]})
                    st.write("Feature values at the decision (R16.2):")
                    st.dataframe(pd.DataFrame([p.get("features", {})]).T.rename(columns={0: "value"}))
                    pred = ev[(ev["record_type"] == "prediction") & (ev["payload"].apply(lambda q: q.get("decision_id") == row["record_id"]))]
                    exe = ev[(ev["record_type"] == "execution") & (ev["payload"].apply(lambda q: q.get("decision_id") == row["record_id"]))]
                    st.write("Prediction committed before outcome (R8.5):", pred["payload"].iloc[0] if len(pred) else "none")
                    st.write("Execution (modeled fill at the next open):", exe["payload"].iloc[0] if len(exe) else "none yet (fills at the next bar)")
                else:
                    st.info("No BUY/SELL decisions for this symbol in this run.")
        else:
            st.info("Empty log.")
    else:
        st.info("No runs with event logs yet. Replay runs write to logs/<run_id>/events.jsonl.")

with tab_board:
    st.subheader("Positions board (as of the latest event in the selected run)")
    runs = runs_list()
    run_b = st.selectbox("Run", runs, key="board_run") if runs else None
    if run_b:
        ev = read_events(run_b)
        if len(ev):
            exe = ev[ev["record_type"] == "execution"].copy()
            if len(exe):
                exe["symbol"] = exe["payload"].apply(lambda p: p.get("symbol"))
                exe["side"] = exe["payload"].apply(lambda p: p.get("side"))
                exe["px"] = exe["payload"].apply(lambda p: p.get("fill_price"))
                exe["t"] = pd.to_datetime(exe["event_time"])
                open_pos, closed = {}, []
                for r in exe.sort_values("t").itertuples():
                    if r.side == "BUY":
                        open_pos[r.symbol] = (r.t, r.px, r.payload.get("modeled_cost_bp", 0.0))
                    elif r.side == "SELL" and r.symbol in open_pos:
                        t0, p0, c0 = open_pos.pop(r.symbol)
                        g = (r.px / p0 - 1) * 1e4
                        closed.append({"symbol": r.symbol, "entry": t0, "exit": r.t, "entry_px": p0, "exit_px": r.px, "gross_bp": g,
                                       "net_bp": g - c0 - r.payload.get("modeled_cost_bp", 0.0)})
                last_t = exe["t"].max()
                rows = []
                for s, (t0, p0, c0) in open_pos.items():
                    bars = load_bars(s, "daily")
                    last = bars[bars["t"] <= last_t].tail(1)
                    mark = float(last["c"].iloc[0]) if len(last) else p0
                    rows.append({"symbol": s, "entry_time": t0, "entry_px": p0, "mark": mark, "unrealized_gross_bp": (mark / p0 - 1) * 1e4,
                                 "unrealized_net_bp": (mark / p0 - 1) * 1e4 - c0, "next_decision": "next finalized bar"})
                st.write("Held now:")
                st.dataframe(pd.DataFrame(rows), use_container_width=True)
                st.write("Closed trades (gross and net of modeled cost):")
                st.dataframe(pd.DataFrame(closed).round(2), use_container_width=True)
            else:
                st.info("No executions in this run.")
    sched = RAW / "quotes" / "schedule_measured.json"
    if sched.exists():
        st.subheader("Measured cost schedule (half-spread bp, M2)")
        js = json.loads(sched.read_text())
        st.dataframe(pd.DataFrame(js["half_spread_bp"], index=js["price_labels"], columns=js["tod_labels"]).round(2))

with tab_ops:
    st.subheader("Operator state (read-only here; use the console to change it)")
    sf = LOGS / "console" / "state.json"
    st.json(json.loads(sf.read_text()) if sf.exists() else {"status": "STOPPED (no console state yet)"})
    ev = read_events("console")
    if len(ev):
        ops = ev[ev["record_type"] == "operator"]
        st.dataframe(pd.DataFrame({"at": ops["committed_at"], "command": ops["payload"].apply(lambda p: p["command"]),
                                   "who": ops["payload"].apply(lambda p: p["who"]), "result": ops["payload"].apply(lambda p: p.get("result"))}),
                     use_container_width=True)
    st.markdown("Console: `python -m aise.live.console start|pause|resume|stop|estop|watchlist AAPL,MSFT|reset`")
