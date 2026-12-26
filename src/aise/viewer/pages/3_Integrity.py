"""Integrity dashboard (V8): tests, seeded bugs, parity, null audit, cost schedule, TEST orders, declarations."""
from __future__ import annotations

import json
import re

import pandas as pd
import streamlit as st

from aise.viewer.common import CSS, DECLARATIONS, ROOT, registry_table, schedule_table

st.set_page_config(page_title="Integrity", layout="wide")
st.markdown(CSS + '<div class="banner explor">INTEGRITY DASHBOARD · what the instrument has proven about itself</div>', unsafe_allow_html=True)

snap = DECLARATIONS / "results" / "integrity.json"
if snap.exists():
    j = json.loads(snap.read_text())
    c = st.columns(4)
    c[0].metric("tests passed", j.get("passed"))
    c[1].metric("failed", j.get("failed"))
    c[2].metric("seeded bugs caught", f"{j.get('seeded_caught')} / {j.get('seeded_total')}")
    c[3].metric("as of", j.get("at", "")[:16])
    if j.get("auditor_total"):
        st.metric("independent auditor: planted mistakes caught", f"{j.get('auditor_caught')} / {j.get('auditor_total')}")
else:
    st.info("Run `python scripts/integrity_snapshot.py` to record the test suite status here.")

st.subheader("Latest independent audit of a run")
from aise.paths import LOGS  # noqa: E402

audits = sorted(LOGS.glob("*/audit.json"), key=lambda p: p.stat().st_mtime, reverse=True)
if audits:
    a = json.loads(audits[0].read_text())
    st.write(f"**{a['run_id']}** → **{a['verdict']}** · {a['severity_counts']} · audited {a['audited_at'][:16]}")
    top = [f for f in a["findings"] if f["severity"] in ("critical", "high", "medium")][:10]
    st.dataframe(pd.DataFrame(top)[["severity", "check", "message"]] if top else pd.DataFrame({"result": ["no critical, high or medium findings"]}), use_container_width=True)
else:
    st.info("No run has been audited yet. After a sandbox run:  .venv/bin/python scripts/audit_run.py <run_id>")

st.subheader("Null-world audit (R4.8)")
for p in sorted(DECLARATIONS.glob("M4_NULL_AUDIT_*.json")):
    j = json.loads(p.read_text())
    st.write(f"**{p.name}** → {j['verdict']}")
    st.json({k: v for k, v in j.items() if k.startswith("rate_") or k in ("by_kind", "n_worlds", "n_symbols")})

st.subheader("Parity (vectorized vs event-clock engine, R15.7)")
st.write("tests/test_m5_parity.py: 3 stocks × 3 months, both tracks, delays 0/1/2, tolerance 1e-9; replay runs print their parity gap (0.00e+00 on the stored replay).")

st.subheader("Measured cost schedule (M2, half-spread bp per side)")
t = schedule_table()
st.dataframe(t.round(2)) if t is not None else st.write("not built yet")

st.subheader("Pre-authorized TEST orders (R17.11)")
p = DECLARATIONS / "M5B_TEST_ORDERS.md"
st.markdown(p.read_text()) if p.exists() else st.write("none yet")

st.subheader("Frozen declarations and their hashes")
st.dataframe(registry_table("declarations"), use_container_width=True)
st.subheader("Design-data ledger (R16.7)")
st.dataframe(registry_table("ledger"), use_container_width=True)
