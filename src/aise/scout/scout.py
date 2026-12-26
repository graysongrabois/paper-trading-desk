"""The Scout: rank a universe before the open by four plain facts and write a watchlist of 5-8 names, one sentence each.

The four facts, all computed from bars that had closed by the as-of time (nothing later; tests prove prefix == full):
- **overnight gap**: the last pre-open price (the last finished 5-minute bar at or before as-of) against yesterday's close;
- **relative volume**: today's volume in the window from 08:00 ET to the as-of clock, divided by the stock's OWN average volume in
  that same clock window over its previous 20 sessions (so a name is "busy" relative to itself, not to other names);
- **sector move vs SPY**: the stock's sector fund (SPDR map in `sectors.json`) against the market fund over the same pre-open window,
  or over the previous session when there is no pre-open price for the funds yet; the basis is written down with the result;
- **spread bucket**: the measured half-spread (bp) for the stock's price bucket at the 09:30 slot of the cost schedule, cheapest first.

- **trend label** (v2): the 20-session return on completed sessions, labelled bullish / sideways / bearish with the project's one regime
  definition (+-2%, `regime.py`), plus whether the price is above its 50-session average. Reported too: yesterday's move in units of the
  stock's own usual daily swing (`prev_move_z`, the "unusual move" retail traders watch), not weighted.

Ranking is deterministic arithmetic: each fact becomes a percentile rank across the eligible names that day (v3: bigger gap UP ranks higher, a gap down of more than 1% is excluded;
higher relative volume, stronger sector, cheaper spread and stronger 20-session trend rank higher), the ranks are averaged with fixed
weights (`WEIGHTS`), ties break by symbol. No model is called. Filters: price between $20 and $800 (the console's own rules), at least 21
completed sessions, and (v2, `allow_bearish=False`) no name labelled bearish: in the 2026-11-07 rehearsals the ML lost most of its money in
falling names and holding them lost even more, so the Scout keeps them off the list and shows them under `excluded` with the label.
A control sample (the same number of names, drawn at random from the eligible names it did NOT pick, seeded by the day) is written
with each run so the scoreboard can compare picked against unpicked under the same rule, paired by day.

Everything the Scout saw is logged (`logs/scout/scout.jsonl`: inputs, time, weights, data source, hashes). The watchlist for the
day goes to `logs/scout/watchlist_<day>.json`, which `rehearse_many.py --scout` and `scripts/run_scout.py` read. Nothing here can
place an order or change a decision; the label on every number is "description", not "edge" (honest prior: no edge; MASTER_PLAN §0).
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

import numpy as np
import pandas as pd

from ..costs.schedule import PRICE_LABELS, CostSchedule, price_bucket
from ..paths import LOGS, RAW

ET = "America/New_York"
VERSION = "scout_v4_2026-11-08"             # v4: only names RISING ON THE MEDIUM TERM are followed (6-month return to a month ago > +5%, price above its
                                            # 50-day average, which is above its 200-day); that medium-term rise replaces the 20-session trend in the ranking.
                                            # v3             # v3: the gap counts by direction (up ranks higher), names gapping down more than 1% are not followed, and the
                                            # trend also reads today's as-of price (a name that falls through -2% this morning is bearish now). v2: trend label
                                            # (ret20 +-2%, the regime definition) as a fifth fact and a filter; unusual-move z-score as a reported fact
WEIGHTS = {"gap": 0.25, "relvol": 0.20, "sector": 0.15, "spread": 0.15, "midterm": 0.25}
WEIGHTS_V2 = {"gap": 0.25, "relvol": 0.25, "sector": 0.15, "spread": 0.15, "trend": 0.20}      # v2/v3 weights (kept for tests and comparisons)
# Medium term ("midterm", v4). Why: over 3-12 months, past winners tend to keep winning (intermediate-term momentum; Jegadeesh & Titman 1993,
# [S2] from memory, not re-read for this note), while over about a month they tend to give some back (short-term reversal): EXPERIMENT_11 found
# exactly that for a 20-session label (2016-2024, worse than random entry days). So the rise is measured over 6 months and SKIPS the latest month.
MID_WINDOW, MID_SKIP, MID_MIN_RET = 126, 21, 0.05
SMA_TREND = 200
TREND_WINDOW, TREND_THRESHOLD = 20, 0.02     # regime.py DEFINITION_ID ret20_pm2pct_v1: bullish > +2%, bearish < -2%, else sideways
SMA_LONG = 50                                # price against its 50-session average, reported with the label
MAX_GAP_DOWN_PCT = -1.0                      # v3: a name gapping down more than 1% at the as-of time is not followed. The 2026-11-08 what-if over 895
                                            # rehearsal trades: ML buys in such names -19 bp/trade; with no ML, bought at the open, -42 the same day and
                                            # -63 over five sessions (description, three weeks, not proof). v2 ranked the ABSOLUTE gap, so it picked them.
PRICE_MIN, PRICE_MAX = 20.0, 800.0          # the console's eligibility rules (live/console.py PRICE_FLOOR, MAX_PRICE_ONE_SHARE)
LOOKBACK_SESSIONS = 20                       # "the stock's own 20-day average"
N_PICKS, MIN_PICKS, MAX_PICKS = 6, 5, 8
WINDOW_START_ET = "08:00"                    # pre-open volume is counted from here (earlier bars are a trickle)
BAR = pd.Timedelta(minutes=5)
SCOUT_DIR = LOGS / "scout"
SECTORS_FILE = Path(__file__).with_name("sectors.json")
AI_FILE = Path(__file__).with_name("ai_names.json")      # names excluded as AI-exposed (owner's rule, 2026-11-08)


def load_ai_names(path: Path = AI_FILE) -> set:
    try:
        return {str(x).upper() for x in json.loads(Path(path).read_text()).get("symbols", [])}
    except (OSError, ValueError):
        return set()
SECTOR_SHORT = {"Information Technology": "tech", "Financials": "financials", "Energy": "energy", "Health Care": "health care",
                "Consumer Discretionary": "consumer discretionary", "Consumer Staples": "consumer staples", "Industrials": "industrials",
                "Materials": "materials", "Utilities": "utilities", "Real Estate": "real estate", "Communication Services": "communication"}


class ScoutSource(Protocol):
    """Bars for the Scout. A source MAY return bars after the as-of time; the Scout cuts them itself (that is what the prefix test checks)."""
    name: str

    def daily(self, symbols: list[str], start_day: str, end_day: str) -> dict[str, pd.DataFrame]: ...      # columns date,o,h,l,c,v (completed sessions)

    def intraday(self, symbols: list[str], start_utc: pd.Timestamp, end_utc: pd.Timestamp) -> dict[str, pd.DataFrame]: ...   # columns t,o,h,l,c,v; all hours


def load_sectors(path: Path = SECTORS_FILE) -> dict:
    js = json.loads(Path(path).read_text())
    js["_sha256"] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return js


def default_universe() -> list[str]:
    """The frozen blue-chip list plus the hand-picked popular names (both versioned under data/raw/lists/monthly); the rehearsal names as a fallback."""
    out: list[str] = []
    for fn in ("frozen_bluechip.json", "popular_handpicked.json"):
        p = RAW / "lists" / "monthly" / fn
        if p.exists():
            try:
                out += list(json.loads(p.read_text()).get("symbols") or [])
            except (ValueError, AttributeError):
                continue
    if not out:
        out = ["GOOGL", "NEE", "ENPH", "BEP", "ETN", "AAPL", "MSFT", "JPM"]
    return sorted(dict.fromkeys(s.upper() for s in out))


def _utc(t) -> pd.Timestamp:
    t = pd.Timestamp(t)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _pct(x: Optional[float]) -> Optional[float]:
    return None if x is None or not np.isfinite(x) else round(100.0 * float(x), 3)


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


@dataclass
class ScoutResult:
    asof: str                       # UTC ISO
    day: str                        # ET date the picks are for
    picks: list[dict]
    control: list[dict]
    inputs: list[dict]              # every eligible name with its facts, ranked
    excluded: list[dict]            # names left out and why
    notes: list[str]
    meta: dict

    def symbols(self) -> list[str]:
        return [p["symbol"] for p in self.picks]

    def control_symbols(self) -> list[str]:
        return [p["symbol"] for p in self.control]

    def bearish_sample(self, n: Optional[int] = None) -> list[str]:
        """A seeded random sample (seed = the day, like the control) of the names excluded as BEARISH, same size as the picks by default.
        Run alongside picks and control, it tests the bearish ban itself: with the ban on, the control never holds a bearish name."""
        pool = sorted(e["symbol"] for e in self.excluded if e.get("trend") == "bearish")
        k = min(len(pool), len(self.picks) if n is None else int(n))
        if not k:
            return []
        rng = np.random.default_rng(int(self.day.replace("-", "")) + 1)
        return [pool[i] for i in sorted(rng.choice(len(pool), size=k, replace=False).tolist())]

    def to_dict(self) -> dict:
        return {"kind": "scout", "version": VERSION, "asof": self.asof, "day": self.day, "picks": self.picks, "control": self.control,
                "inputs": self.inputs, "excluded": self.excluded, "notes": self.notes, "meta": self.meta}

    def write(self, out_dir: Path = SCOUT_DIR) -> dict:
        """Append the full record to scout.jsonl and (re)write the day's watchlist file. Returns the watchlist dict."""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        rec = self.to_dict()
        with open(out_dir / "scout.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
        wl = {"kind": "scout_watchlist", "version": VERSION, "day": self.day, "asof": self.asof, "stamp": self.meta["stamp"],
              "symbols": self.symbols(), "sentences": {p["symbol"]: p["sentence"] for p in self.picks},
              "control": self.control_symbols(), "shadow": "proposal only: nothing trades until the owner presses Start"}
        tmp = out_dir / f"watchlist_{self.day}.tmp"
        tmp.write_text(json.dumps(wl, indent=1, sort_keys=True))
        tmp.replace(out_dir / f"watchlist_{self.day}.json")
        return wl


def read_watchlist(day: str, out_dir: Path = SCOUT_DIR) -> Optional[dict]:
    p = Path(out_dir) / f"watchlist_{day}.json"
    return json.loads(p.read_text()) if p.exists() else None


def sentence(r: dict) -> str:
    """One plain sentence from the facts of one row. Numbers only; no opinion about direction."""
    parts = []
    g = r.get("gap_pct")
    if g is None:
        parts.append("no pre-open price yet")
    elif abs(g) < 0.05:
        parts.append("flat before the open")
    else:
        parts.append(f"gapping {'up' if g > 0 else 'down'} {abs(g):.1f}% before the open")
    rv = r.get("relvol")
    if rv is None:
        parts.append("no volume history to compare")
    elif rv == 0:
        parts.append("no pre-open trading yet")
    else:
        parts.append(f"{rv:.1f}x its usual early volume")
    sv = r.get("sector_vs_spy_pct")
    if sv is not None:
        sec = SECTOR_SHORT.get(r.get("sector") or "", r.get("sector") or "its sector")
        basis = "today" if r.get("sector_basis") == "pre-open" else "yesterday"
        parts.append(f"{sec} {'ahead of' if sv >= 0 else 'behind'} the market by {abs(sv):.1f}% {basis}")
    else:
        parts.append("sector unknown")
    tr = r.get("trend")
    if tr:
        above = r.get("above_sma50")
        where = "" if above is None else (" and above" if above else " but below") + " its 50-day average"
        parts.append(f"{tr.upper()}: {r.get('ret20_pct', 0.0):+.1f}% over 20 sessions{where}")
        tn = r.get("trend_now")
        if tn and tn != tr:
            parts.append(f"{tn} at today's price ({r.get('ret20_now_pct', 0.0):+.1f}%)")
    mt = r.get("midterm")
    if mt == "rising":
        parts.append(f"RISING ON THE MEDIUM TERM: {r.get('midterm_ret_pct', 0.0):+.1f}% over 6 months (to a month ago), above its 50- and 200-day averages")
    elif mt:
        parts.append(f"medium term {mt}")
    z = r.get("prev_move_z")
    if z is not None and abs(z) >= 2.0:
        parts.append(f"yesterday's move was {abs(z):.1f}x its usual daily swing (unusual)")
    sp = r.get("half_spread_bp")
    if sp is not None:
        parts.append(f"spread about {sp:.1f} bp (price bucket ${r.get('price_bucket')})")
    return f"{r['symbol']}: " + "; ".join(parts) + "."


def trend_facts(d: pd.DataFrame) -> dict:
    """Trend label and unusual-move facts from completed daily bars (the as-of day is never in `d`)."""
    c = d["c"].astype(float).to_numpy()
    out: dict = {"trend": None, "ret20_pct": None, "above_sma50": None, "prev_move_z": None}
    if len(c) > TREND_WINDOW:
        r20 = float(c[-1] / c[-1 - TREND_WINDOW] - 1.0)
        out["ret20_pct"] = _pct(r20)
        out["trend"] = "bullish" if r20 > TREND_THRESHOLD else "bearish" if r20 < -TREND_THRESHOLD else "sideways"
    if len(c) >= SMA_LONG:
        out["above_sma50"] = bool(c[-1] > float(np.mean(c[-SMA_LONG:])))
    if len(c) > TREND_WINDOW + 1:
        rets = np.diff(np.log(c[-(TREND_WINDOW + 2):]))          # the last 21 daily moves; the newest is yesterday's
        sd = float(np.std(rets[:-1], ddof=1))
        out["prev_move_z"] = round(float(rets[-1] / sd), 2) if sd > 0 else None
    return out


def midterm_facts(d: pd.DataFrame) -> dict:
    """v4: the medium-term label from completed daily bars. rising = the 6-month return ending a month ago is above +5% AND the last close is
    above its 50-day average, which is above its 200-day average; falling = the mirror image; otherwise flat. None without ~220 sessions."""
    c = d["c"].astype(float).to_numpy()
    out = {"midterm": None, "midterm_ret_pct": None, "above_sma200": None, "sma50_over_sma200": None}
    need = max(MID_SKIP + MID_WINDOW + 1, SMA_TREND)
    if len(c) < need:
        return out
    r = float(c[-1 - MID_SKIP] / c[-1 - MID_SKIP - MID_WINDOW] - 1.0)
    s50, s200 = float(np.mean(c[-SMA_LONG:])), float(np.mean(c[-SMA_TREND:]))
    up = r > MID_MIN_RET and c[-1] > s50 > s200
    down = r < -MID_MIN_RET and c[-1] < s50 < s200
    out.update(midterm="rising" if up else "falling" if down else "flat", midterm_ret_pct=_pct(r), above_sma200=bool(c[-1] > s200),
               sma50_over_sma200=bool(s50 > s200))
    return out


def trend_now(d: pd.DataFrame, last_px: Optional[float]) -> dict:
    """v3: the same +-2% label on today's as-of price against the close 20 sessions back (so this morning's move counts). None without a price."""
    c = d["c"].astype(float).to_numpy()
    if last_px is None or len(c) < TREND_WINDOW:
        return {"trend_now": None, "ret20_now_pct": None}
    r = float(last_px / c[-TREND_WINDOW] - 1.0)
    return {"trend_now": "bullish" if r > TREND_THRESHOLD else "bearish" if r < -TREND_THRESHOLD else "sideways", "ret20_now_pct": _pct(r)}


@dataclass
class Scout:
    source: Any                                   # a ScoutSource
    schedule: CostSchedule
    sectors: dict = field(default_factory=load_sectors)
    n_picks: int = N_PICKS
    weights: dict = field(default_factory=lambda: dict(WEIGHTS))
    lookback: int = LOOKBACK_SESSIONS
    window_start_et: str = WINDOW_START_ET
    control_size: Optional[int] = None            # None = as many as the picks
    exclude_ai: bool = True                       # owner's rule: nothing in AI (ai_names.json); excluded names are listed with "ai": True
    require_midterm: bool = True                  # v4 default: only names rising on the medium term are eligible (the rest are listed under
                                                  # `excluded` with "midterm": their label); False = v3 behaviour
    allow_gap_down: bool = False                  # v3 default: a gap below MAX_GAP_DOWN_PCT is excluded (shown under `excluded`, "gap": "down")
    allow_bearish: bool = False                   # v2 default: a name labelled bearish (down more than 2% over 20 sessions) is not eligible; it is
                                                  # listed under `excluded` with the label, so the owner can still see it. The 2026-11-07 rehearsals: the
                                                  # ML's trades in bearish names lost 24-86 bp each, in bullish names -3 to +44 (description, not proof).

    # ----- helpers -----
    def _fund(self, symbol: str) -> tuple[Optional[str], Optional[str]]:
        sec = self.sectors["symbols"].get(symbol)
        return sec, (self.sectors["sector_fund"].get(sec) if sec else None)

    def _window(self, day: pd.Timestamp, clock: pd.Timedelta) -> tuple[pd.Timestamp, pd.Timestamp]:
        """[start, end) in UTC for one session: 08:00 ET to the as-of clock of that day. Bars count only if they finished by `end`."""
        h, m = (int(x) for x in self.window_start_et.split(":"))
        start = (day + pd.Timedelta(hours=h, minutes=m)).tz_convert("UTC")
        return start, (day + clock).tz_convert("UTC")

    @staticmethod
    def _cut_intraday(df: Optional[pd.DataFrame], start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
        if df is None or len(df) == 0:
            return pd.DataFrame(columns=["t", "o", "h", "l", "c", "v"])
        t = pd.to_datetime(df["t"], utc=True)
        keep = (t >= start) & (t + BAR <= end)              # finished by the as-of clock, never a bar still forming
        return df.loc[keep].assign(t=t[keep]).sort_values("t").reset_index(drop=True)

    # ----- the run -----
    def run(self, asof, universe: list[str]) -> ScoutResult:
        t0 = time.monotonic()
        self._ai = load_ai_names() if self.exclude_ai else set()
        asof = _utc(asof)
        asof_et = asof.tz_convert(ET)
        day = asof_et.normalize()
        day_s = day.strftime("%Y-%m-%d")
        clock = asof_et - day
        universe = sorted(dict.fromkeys(s.upper() for s in universe))
        funds = sorted({f for f in self.sectors["sector_fund"].values()} | {self.sectors["market_fund"]})
        syms = sorted(set(universe) | set(funds))
        notes: list[str] = []

        # daily bars: completed sessions strictly before the as-of day (the Scout cuts, whatever the source returned)
        start_day = (day - pd.Timedelta(days=max(int(self.lookback * 2 + 30), 400))).strftime("%Y-%m-%d")   # v4: ~270 sessions for the 200-day average
        daily_raw = self.source.daily(syms, start_day, day_s)
        daily: dict[str, pd.DataFrame] = {}
        for s, df in (daily_raw or {}).items():
            if df is None or len(df) == 0:
                continue
            dates = pd.to_datetime(df["date"])
            if dates.dt.tz is not None:
                dates = dates.dt.tz_convert(ET).dt.tz_localize(None)
            d = df.assign(date=dates.dt.normalize())
            d = d[d["date"] < day.tz_localize(None)].sort_values("date").reset_index(drop=True)
            if len(d):
                daily[s] = d
        market = self.sectors["market_fund"]
        ref = daily.get(market)
        if ref is not None and len(ref) >= self.lookback:
            sessions = list(ref["date"].iloc[-self.lookback:])
        else:
            all_dates = sorted({d for df in daily.values() for d in df["date"]})
            sessions = all_dates[-self.lookback:]
            notes.append(f"{market} daily bars missing or short: prior sessions taken from the union of the other names")

        # intraday windows: the same clock window on each prior session and on the day itself
        vol: dict[str, dict[pd.Timestamp, float]] = {s: {} for s in syms}
        last_px: dict[str, Optional[float]] = {s: None for s in syms}
        bars_today: dict[str, int] = {s: 0 for s in syms}
        for sess in list(sessions) + [day.tz_localize(None)]:
            sday = pd.Timestamp(sess).tz_localize(ET)
            start, end = self._window(sday, clock)
            raw = self.source.intraday(syms, start, end) or {}
            for s in syms:
                m = self._cut_intraday(raw.get(s), start, end)
                vol[s][pd.Timestamp(sess)] = float(m["v"].sum()) if len(m) else 0.0
                if pd.Timestamp(sess) == day.tz_localize(None) and len(m):
                    last_px[s] = float(m["c"].iloc[-1])
                    bars_today[s] = int(len(m))

        # facts per name (funds first, so the sector comparison can use them)
        facts: dict[str, dict] = {}
        for s in syms:
            d = daily.get(s)
            if d is None or len(d) < 2:
                facts[s] = {"symbol": s, "error": "no completed daily bars"}
                continue
            prev_close, prev_prev = float(d["c"].iloc[-1]), float(d["c"].iloc[-2])
            lp = last_px[s]
            prior = [vol[s].get(pd.Timestamp(x), 0.0) for x in sessions]
            base = float(np.mean(prior)) if prior else 0.0
            today_v = vol[s].get(day.tz_localize(None), 0.0)
            facts[s] = {"symbol": s, "sessions": int(len(d)), "prev_close": round(prev_close, 4), "last_px": None if lp is None else round(lp, 4),
                        "pre_open_bars": bars_today[s], "gap_pct": _pct(lp / prev_close - 1.0) if lp else None,
                        "prev_session_pct": _pct(prev_close / prev_prev - 1.0),
                        "window_volume": today_v, "window_volume_avg": round(base, 1),
                        "relvol": (round(today_v / base, 3) if base > 0 else None), **trend_facts(d)}
            facts[s].update(trend_now(d, lp))
            facts[s].update(midterm_facts(d))
        spy = facts.get(market, {})
        spy_gap, spy_prev = spy.get("gap_pct"), spy.get("prev_session_pct")
        at_0930 = pd.DatetimeIndex([(day + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC")])

        rows, excluded = [], []
        for s in universe:
            f = facts.get(s) or {"symbol": s, "error": "no data"}
            if "error" in f:
                excluded.append({"symbol": s, "why": f["error"]})
                continue
            if f["sessions"] < self.lookback + 1:
                excluded.append({"symbol": s, "why": f"only {f['sessions']} completed sessions; needs {self.lookback + 1}"})
                continue
            price = f["last_px"] or f["prev_close"]
            if not (PRICE_MIN <= price <= PRICE_MAX):
                excluded.append({"symbol": s, "why": f"price {price:.2f} outside ${PRICE_MIN:.0f}-${PRICE_MAX:.0f}"})
                continue
            if self.exclude_ai and s in self._ai:
                excluded.append({"symbol": s, "why": "AI-exposed (ai_names.json): the owner does not follow AI names", "ai": True})
                continue
            if f.get("trend") == "bearish" and not self.allow_bearish:
                excluded.append({"symbol": s, "why": f"bearish: {f['ret20_pct']:+.1f}% over 20 sessions (falling names are not followed)", "trend": "bearish"})
                continue
            if f.get("trend_now") == "bearish" and not self.allow_bearish:
                excluded.append({"symbol": s, "why": f"bearish this morning: {f['ret20_now_pct']:+.1f}% against the close 20 sessions back, at today's price",
                                 "trend": "bearish", "trend_basis": "as-of price"})
                continue
            if self.require_midterm and f.get("midterm") != "rising":
                excluded.append({"symbol": s, "why": f"not rising on the medium term ({f.get('midterm') or 'not enough history'}"
                                 + (f", {f['midterm_ret_pct']:+.1f}% over 6 months to a month ago" if f.get("midterm_ret_pct") is not None else "") + ")",
                                 "midterm": f.get("midterm")})
                continue
            if f.get("gap_pct") is not None and f["gap_pct"] < MAX_GAP_DOWN_PCT and not self.allow_gap_down:
                excluded.append({"symbol": s, "why": f"gapping down {abs(f['gap_pct']):.1f}% (names falling at the open are not followed)", "gap": "down"})
                continue
            sec, fund = self._fund(s)
            ff = facts.get(fund or "", {})
            sv, basis = None, None
            if fund and "error" not in ff:
                if ff.get("gap_pct") is not None and spy_gap is not None:
                    sv, basis = round(ff["gap_pct"] - spy_gap, 3), "pre-open"
                elif ff.get("prev_session_pct") is not None and spy_prev is not None:
                    sv, basis = round(ff["prev_session_pct"] - spy_prev, 3), "previous session"
            hs = float(self.schedule.per_bar_bp(np.array([price]), at_0930, "5min")[0])
            rows.append({**f, "price": round(price, 4), "sector": sec, "sector_fund": fund, "sector_vs_spy_pct": sv, "sector_basis": basis,
                         "half_spread_bp": round(hs, 3), "price_bucket": PRICE_LABELS[int(price_bucket(np.array([price]))[0])]})

        # percentile ranks and the weighted score
        comps = {"gap": [r["gap_pct"] for r in rows],                     # v3: by direction (v2 ranked the absolute gap, so a -19% gap ranked top)
                 "relvol": [r["relvol"] for r in rows],
                 "sector": [r["sector_vs_spy_pct"] for r in rows],
                 "spread": [-r["half_spread_bp"] for r in rows],
                 "trend": [r["ret20_now_pct"] if r.get("ret20_now_pct") is not None else r.get("ret20_pct") for r in rows],
                 "midterm": [r.get("midterm_ret_pct") for r in rows]}                 # v4: the stronger medium-term rise ranks higher   # stronger trend ranks higher; v3 uses today's price when there is one
        pcts = {k: pd.Series(v, dtype=float).rank(pct=True, method="average") for k, v in comps.items()}
        for i, r in enumerate(rows):
            num = den = 0.0
            r["rank_parts"] = {}
            for k, w in self.weights.items():
                p = pcts[k].iloc[i]
                if pd.notna(p):
                    r["rank_parts"][k] = round(float(p), 4)
                    num += w * float(p)
                    den += w
            r["score"] = round(num / den, 4) if den > 0 else 0.0
            r["inputs_missing"] = [k for k in self.weights if k not in r["rank_parts"]]
        rows.sort(key=lambda r: (-r["score"], r["symbol"]))
        for i, r in enumerate(rows, 1):
            r["rank"] = i
            r["sentence"] = sentence(r)

        n = max(MIN_PICKS, min(MAX_PICKS, int(self.n_picks)))
        if len(rows) < MIN_PICKS:
            notes.append(f"only {len(rows)} eligible names: fewer than the {MIN_PICKS} the watchlist normally needs")
        picks = rows[:n]
        rest = rows[n:]
        k = min(len(rest), self.control_size if self.control_size is not None else len(picks))
        rng = np.random.default_rng(int(day_s.replace("-", "")))
        idx = sorted(rng.choice(len(rest), size=k, replace=False).tolist()) if k else []
        control = [rest[i] for i in idx]
        if not spy:
            notes.append("market fund missing: sector facts could not be compared")

        meta = {"version": VERSION, "stamp": pd.Timestamp.now(tz="UTC").strftime("%Y%m%dT%H%M%SZ"), "asof_et": asof_et.strftime("%Y-%m-%d %H:%M"),
                "window_et": f"{self.window_start_et}-{asof_et.strftime('%H:%M')}", "lookback_sessions": self.lookback, "weights": dict(self.weights),
                "n_universe": len(universe), "n_eligible": len(rows), "n_picks": len(picks), "n_control": len(control),
                "control_rule": "random sample of the eligible names not picked, seed = the day", "source": getattr(self.source, "name", type(self.source).__name__),
                "schedule": self.schedule.name, "sectors_sha256": self.sectors.get("_sha256"), "universe_sha256": _hash(universe),
                "sessions_used": [pd.Timestamp(x).strftime("%Y-%m-%d") for x in sessions], "seconds": round(time.monotonic() - t0, 2),
                "price_limits": [PRICE_MIN, PRICE_MAX], "allow_bearish": self.allow_bearish, "allow_gap_down": self.allow_gap_down,
                "max_gap_down_pct": MAX_GAP_DOWN_PCT, "require_midterm": self.require_midterm, "exclude_ai": self.exclude_ai, "ai_names": len(self._ai),
                "midterm_definition": f"close {MID_SKIP} sessions ago / close {MID_SKIP + MID_WINDOW} sessions ago - 1 > {MID_MIN_RET:+.0%}, close > SMA{SMA_LONG} > SMA{SMA_TREND}",
                "trend_definition": f"ret{TREND_WINDOW} +-{TREND_THRESHOLD:.0%} on completed sessions (regime.py ret20_pm2pct_v1)",
                "label": "description of the day's names; not evidence of an edge"}
        return ScoutResult(asof.isoformat(), day_s, picks, control, rows, excluded, notes, meta)


# ---------------------------------------------------------------- pairs for the scoreboard (written by rehearse_many.py --scout)
def write_pair(day: str, *, batch: str, rule: str, scout_stamp: str, picked_run: str, control_run: Optional[str],
               picked: list[str], control: list[str], out_dir: Path = SCOUT_DIR, bearish_run: Optional[str] = None,
               bearish: Optional[list[str]] = None, engine_start_et: Optional[str] = None) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rec = {"kind": "scout_pair", "day": day, "batch": batch, "rule": rule, "scout_stamp": scout_stamp, "picked_run": picked_run,
           "control_run": control_run, "picked": list(picked), "control": list(control), "written_utc": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
           "bearish_run": bearish_run, "bearish": list(bearish or []), "engine_start_et": engine_start_et}
    with open(out_dir / "pairs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


def read_pairs(out_dir: Path = SCOUT_DIR) -> list[dict]:
    p = Path(out_dir) / "pairs.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            j = json.loads(line)
            if j.get("kind") == "scout_pair":
                out.append(j)
        except ValueError:
            continue
    return out
