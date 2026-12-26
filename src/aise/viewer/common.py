"""Shared read-only helpers for the viewer pages. No write path anywhere here (UI-P1)."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from aise.paths import DECLARATIONS, LOGS, RAW, REGISTRY  # noqa: E402

ET = "America/New_York"
CSS = """
<style>
.banner {padding:6px 12px;border-radius:6px;font-weight:700;letter-spacing:1px;color:#fff;margin-bottom:8px}
.banner.replay {background:#2f5d8a} .banner.paper {background:#7a4b00} .banner.explor {background:#5a2d82}
.tape {white-space:nowrap;overflow:hidden;background:#111;color:#eee;padding:8px 0;border-radius:6px;font-family:ui-monospace,Menlo,monospace;font-size:15px}
.tape span {display:inline-block;padding-left:100%;animation:tape 40s linear infinite}
@keyframes tape {0%{transform:translateX(0)}100%{transform:translateX(-100%)}}
.up {color:#2ecc71} .down {color:#e74c3c} .flat {color:#bbb}
.tiles {display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}
.tile {min-width:120px;padding:8px 10px;border-radius:6px;color:#fff;font-family:ui-monospace,Menlo,monospace}
.tile.up {background:#1e7d45} .tile.down {background:#a93226} .tile.flat {background:#555}
.tile.hit {outline:3px solid #f1c40f}
.flip {display:inline-block;background:#222;color:#f5f5f5;font-family:ui-monospace,Menlo,monospace;font-size:34px;padding:6px 14px;border-radius:6px;letter-spacing:3px;margin-right:12px}
.flip small {display:block;font-size:11px;letter-spacing:1px;color:#aaa}
.score {background:#fff7e0;color:#222;border:1px solid #e0c060;padding:8px 12px;border-radius:6px;font-size:13px}
.score b {color:#222}
</style>
"""


def registry_table(name: str) -> pd.DataFrame:
    db = REGISTRY / "registry.sqlite"
    if not db.exists():
        return pd.DataFrame()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(f"SELECT * FROM {name}", con)
    finally:
        con.close()


@st.cache_data(ttl=10)
def read_events(run_id: str, limit: int = 300000) -> pd.DataFrame:
    p = LOGS / run_id / "events.jsonl"
    if not p.exists():
        return pd.DataFrame()
    rows = []
    with open(p) as f:
        for i, line in enumerate(f):
            if i >= limit:
                break
            rows.append(json.loads(line))
    df = pd.DataFrame(rows)
    if len(df):
        df["event_time"] = pd.to_datetime(df["event_time"], utc=True, format="ISO8601")   # live logs mix whole-second bar times with microsecond stamps
        df["committed_at"] = pd.to_datetime(df["committed_at"], utc=True, format="ISO8601")   # live logs mix whole-second bar times with microsecond stamps
    return df


def runs_list() -> list[str]:
    return sorted([p.name for p in LOGS.iterdir() if (p / "events.jsonl").exists() and p.name not in ("console", "changes")], reverse=True) if LOGS.exists() else []


def mode_of(run_id: str) -> tuple[str, str]:
    if run_id.startswith("sandbox_dry"):
        return "DRY RUN · decisions only · no orders sent", "paper"
    if run_id.startswith("sandbox") or run_id.startswith("test_orders"):
        return "PAPER SANDBOX · EXPLORATORY", "paper"
    if run_id.startswith("rehearsal"):
        return "REHEARSAL · real past bars through the real dry-run pipeline · NOT live", "explor"
    if run_id.startswith("replay"):
        return "REPLAY · event clock · no future bar drawn", "replay"
    return "EXPLORATORY", "explor"


def banner(run_id: str) -> None:
    text, cls = mode_of(run_id)
    st.markdown(CSS + f'<div class="banner {cls}">{text}</div>', unsafe_allow_html=True)


def trials_used() -> dict:
    """Trials counted so far per track, straight from the registry (all stock lists), against the declared budget of 300 per track."""
    t = registry_table("trials")
    if t.empty:
        return {}
    return {k: int(v) for k, v in t.groupby("track").size().items()}


def honesty_scoreboard(compact: bool = False) -> None:
    """Always visible with the fun layer (UI-B7 may not hide it). compact=True: one line, details behind a click."""
    s = DECLARATIONS / "results" / "summary_A_daily.json"
    a = DECLARATIONS / "M4_NULL_AUDIT_daily.json"
    k = trials_used()
    head = "Honest scoreboard: paper only, a sandbox is never evidence of profit"
    if k:
        head += " · trials used " + ", ".join(f"{n} of 300 ({t})" for t, n in sorted(k.items()))
    parts = [f"<b>{head}</b>"]
    if a.exists():
        j = json.loads(a.read_text())
        parts.append(f"null-world audit (daily): {j['verdict']}; the full gate passes {j['rate_full_statistical_gate (dsr_K & pbo & beats_bh & alpha>0)']:.0%} of {j['n_worlds']} noise worlds")
    if s.exists():
        j = json.loads(s.read_text())
        parts.append(f"Track 1 universe A: {j['verdict'].split(' (')[0]} · PBO {j['pbo']['pbo']:.2f} · trials counted include all three stock lists")
    if compact:
        st.markdown(CSS + f'<div class="score">{parts[0]}</div>', unsafe_allow_html=True)
        with st.expander("Details"):
            st.markdown("<br>".join(parts[1:]) or "no audit files yet", unsafe_allow_html=True)
    else:
        st.markdown(f'<div class="score">{" · ".join(parts)}</div>', unsafe_allow_html=True)


def schedule_table() -> pd.DataFrame | None:
    p = RAW / "quotes" / "schedule_measured.json"
    if not p.exists():
        return None
    js = json.loads(p.read_text())
    return pd.DataFrame(js["half_spread_bp"], index=js["price_labels"], columns=js["tod_labels"])
