"""Every dashboard page runs without a Python error (bare mode, no browser)."""
import runpy
import sys

import pytest

from aise.paths import LOGS, ROOT

PAGES = ["2_Operator_Console.py", "3_Integrity.py", "5_Help.py"]   # Trading Board and Smallville were retired 2026-11-05 (the cockpit replaced them)
HAVE_REPLAY = LOGS.exists() and any(p.name.startswith("replay") for p in LOGS.iterdir())


@pytest.mark.skipif(not HAVE_REPLAY, reason="needs a replay run in logs/ (scripts/replay_selected.py)")
@pytest.mark.parametrize("page", PAGES)
def test_page_runs_bare(page, monkeypatch):
    import streamlit as st

    from aise.viewer import common

    replay = sorted(r for r in common.runs_list() if r.startswith("replay"))[0]
    orig = st.sidebar.selectbox
    monkeypatch.setattr(st.sidebar, "selectbox", lambda label, opts, **k: replay if label == "Run" else orig(label, opts, **k))
    orig_main = st.selectbox
    monkeypatch.setattr(st, "selectbox", lambda label, opts, **k: replay if label == "Run" else orig_main(label, opts, **k))
    try:
        runpy.run_path(str(ROOT / "src" / "aise" / "viewer" / "pages" / page), run_name="__main__")
    except SystemExit:
        pass
