"""Help guide: what to look for while the sandbox runs, and what every safety check means."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from aise.viewer.common import CSS
from aise.viewer.narrate import CHECK_HELP

st.set_page_config(page_title="Help", layout="wide")
st.markdown(CSS + '<div class="banner explor">HELP · what to look for, and what the safety checks mean</div>', unsafe_allow_html=True)

st.header("The 60-second version")
st.markdown("""
This is a **sandbox with fake money**. Its job is to prove the machinery is honest and safe, **not** to make money.
A dry run makes real decisions on real prices, runs every real safety check, but **sends no orders anywhere**.

**Your steps:** (1) Open the **cockpit** (`./scripts/start_cockpit.sh`) and press **Set up a session** to launch the dry run. (2) Pick 3–5 stocks (use the suggestions). (3) Press **Start**. (4) Watch the cockpit. Its **Learn** button puts a **?** next to every control.
Only you press START. After a crash or restart it goes back to STOPPED and waits for you again.

**What good looks like:** the safety chip stays green, "books matched" counts up, nothing is red, the log says *chain intact*, and at the end the audit says **PASS**.
**What to do about red:** read the **Safety** tab in the cockpit. A red card means the system stopped something on purpose. If it says *everything halted*, nothing more will happen until you restart; that is the system working, not failing.
""")

st.header("Reading the cockpit")
st.markdown("""
The pixel town (Smallville) and the Trading Board were retired on 2026-11-05. The **cockpit** replaced both: one screen with the candle chart, the brain's analysis drawn on it,
your positions and gain or loss, the reason for every decision, and the session controls. Press **Learn** there for a guided tour, or **Help** for the reference.

Colours: **green and red are used only for money and safety.** Everything else is blue, grey or amber.
""")

st.header("What the safety checks mean")
st.markdown("""
Every order passes **pre-trade checks** before it is sent, and **post-trade checks** after the broker answers. At the end of every bar a **books check** compares three records of what we hold: the engine, our own books, and the broker.

* **Skip (soft):** something is off with *this one order* (stale price, wide gap). The order is skipped, the system carries on, and the cockpit's Safety tab shows why. Normal and healthy.
* **Halt (critical):** the system's picture of the world might be wrong (wrong stock, wrong size, books disagree with the broker). It **cancels open orders, closes everything and stops**. A person must restart it. This should be rare; if it happens, take it seriously and read the card.
""")
rows = [{"check": k, "when": v[0], "what it asks": v[1], "if it fails": v[2], "type": "SKIP the order" if v[3] == "soft" else "HALT everything"} for k, v in CHECK_HELP.items()]
st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

st.header("Safety breakers (hard limits)")
st.markdown("""
Independent of the checks above, hard limits can stop everything: too many orders per minute or per day, too much money in stocks at once or in one stock,
the daily loss limit, the total loss limit, a silent price feed, a log that cannot be written, or low disk space.
Any trip cancels orders, closes positions and requires a manual restart. Late bars (more than 150 seconds old) are decided and logged but **never traded**.
""")

st.header("The independent audit")
st.markdown("""
When a run ends, a separate program re-reads the log and re-checks it **without trusting the live system**: it re-fetches the prices and recomputes every decision, checks every order
against its decision, its checks, the session hours, your START, the order and money limits, and compares everything with the broker's own records.

* **PASS**: nothing critical or high. * **REVIEW**: no critical problems, but something deserves a look (for example the guard caught and handled a mistake). * **FAIL**: a critical finding; do not trust that run until you understand it.

To run it by hand: `.venv/bin/python scripts/audit_run.py <run id>`. Details are on the Integrity page.
""")

st.header("Rehearsal and honesty")
st.markdown("""
A **rehearsal** replays a real past day through the real dry-run pipeline so you can see everything working without waiting for the market. It plants three problems on purpose
(a stale price, a late bar, a phantom position that triggers a halt) so you can see the safety layer react. It is always labelled REHEARSAL and sends nothing anywhere:
`.venv/bin/python scripts/rehearse_sandbox.py` (add `--clean` for none).

**Nothing here is evidence of profit.** Results are diagnostics. The honest scoreboard counts every trial we tried (87 per track so far, of a budget of 300), because the more rules you try, the more likely one looks good by luck.
Costs in a dry run are estimates from the measured spread table; real paper fills are a lower bound on real-world cost.
""")

st.header("Glossary")
st.markdown("""
**bp (basis point)**: 1/100 of 1%. **Bar**: 5 minutes of trading summarised as open, high, low, close. **Dry run**: real decisions, no orders. **Paper**: fake money at a real broker.
**Flat**: holding nothing. **Fill**: an order completing. **Spread / gap**: the difference between the price you can buy at and sell at; crossing it is a cost.
**Books**: our own record of what we hold. **Chain**: each log record includes the fingerprint of the one before, so any edit breaks it and is detected.
""")
