"""The one place that decides which Alpaca market-data feed the LIVE side uses: today the free IEX feed.

Set the environment variable AISE_FEED (iex | sip) to change it; unset means iex, so nothing changes until someone chooses to.
Read at call time, so a test or a restart picks it up. Anything else is refused loudly rather than silently falling back.
Research code that deliberately asks for a historical feed (e.g. SIP bars for ingestion) does not use this.
Each run records the feed it used in its run record, so IEX-era and full-market-era results stay separable.
"""
from __future__ import annotations

import os

DEFAULT_FEED = "iex"
ALLOWED = ("iex", "sip")


def feed() -> str:
    v = (os.environ.get("AISE_FEED") or DEFAULT_FEED).strip().lower()
    if v not in ALLOWED:
        raise ValueError(f"AISE_FEED={v!r} is not one of {ALLOWED}")
    return v
