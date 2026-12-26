"""The Scout tab's data (read-only): what the Scout picked each day, the facts behind every pick, how complete its inputs were, and the scoreboard.

Reads `logs/scout/scout.jsonl` (one record per Scout run; the newest run of a day wins) and `scout/pairs.jsonl` through the Scout's own
scoreboard builder. Nothing here can write, call a model, or reach the console: the cockpit only shows what the Scout already logged.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable, Optional

from ..scout.score import MIN_PAIRED_DAYS, build_scout_scoreboard
from ..scout.scout import read_pairs

TOP_N = 30                                   # ranked rows shown below the picks
PICK_KEYS = ("symbol", "rank", "score", "sentence", "price", "price_bucket", "gap_pct", "relvol", "sector", "sector_basis", "sector_fund",
             "sector_vs_spy_pct", "half_spread_bp", "prev_session_pct", "rank_parts", "inputs_missing", "pre_open_bars")
FACTORS = ("gap", "relvol", "sector", "spread")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def valid_day(day: str) -> bool:
    return bool(_DAY.match(day or ""))


def _read(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            j = json.loads(line)
        except ValueError:                   # a half-written last line must not hide the rest
            continue
        if isinstance(j, dict) and j.get("kind") == "scout" and j.get("day"):
            out.append(j)
    return out


def _slim(row: dict) -> dict:
    return {k: row.get(k) for k in PICK_KEYS}


def _reason(why: str) -> str:
    """Group exclusions by cause: the price itself varies per name, the allowed range does not ("price 14.99 outside $20-$800" -> "price outside $20-$800")."""
    return re.sub(r"^price [\d.,]+ ", "price ", why or "unknown").strip()


LEAD_KEYS = ("stamp", "prompt_version", "model", "effort", "status", "note", "cost_usd", "seconds", "usage", "coverage", "news", "report", "violations", "asof_et", "created_at_caveat", "variant", "look", "holdings", "watchlist", "tiers", "unusual_names", "est_input_tokens")


def _read_jsonl(path: Path, kind: str) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if isinstance(j, dict) and j.get("kind") == kind:
            out.append(j)
    return out


class ScoutView:
    def __init__(self, scout_dir: Path, scoreboard: Optional[Callable[[], dict]] = None, lead_dir: Optional[Path] = None):
        self.dir = Path(scout_dir)
        self.lead_dir = Path(lead_dir) if lead_dir else self.dir.parent / "lead"
        self._scoreboard = scoreboard or (lambda: build_scout_scoreboard(read_pairs(self.dir)))

    # ---- one record per day (the newest run wins)
    @staticmethod
    def _stamp(path: Path):
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _latest(self) -> dict[str, dict]:
        """One record per day, the newest run winning. Cached on the log's (mtime, size): the file is 8 MB after a few batches and a
        request used to parse it twice; while a batch ran on the 1-CPU server the tab took over 50 s to answer (2026-11-08)."""
        key = self._stamp(self.dir / "scout.jsonl")
        cache = getattr(self, "_latest_cache", None)
        if cache is not None and cache[0] == key:
            return cache[1]
        best: dict[str, dict] = {}
        for r in _read(self.dir / "scout.jsonl"):
            cur = best.get(r["day"])
            if cur is None or str((r.get("meta") or {}).get("stamp", "")) >= str((cur.get("meta") or {}).get("stamp", "")):
                best[r["day"]] = r
        self._latest_cache = (key, best)
        return best

    def days(self) -> list[dict]:
        out = []
        for day, r in sorted(self._latest().items(), reverse=True):
            m = r.get("meta") or {}
            out.append({"day": day, "asof_et": m.get("asof_et"), "picks": [p["symbol"] for p in r.get("picks") or []],
                        "n_eligible": m.get("n_eligible"), "n_universe": m.get("n_universe"), "source": m.get("source")})
        return out

    def warm(self) -> None:
        """Fill the caches once, off the request thread (called at cockpit start). Any error is swallowed: the tab will say so itself."""
        try:
            self._latest()
            self.scoreboard()
        except Exception:  # noqa: BLE001
            pass

    def scoreboard(self) -> dict:
        key = self._stamp(self.dir / "pairs.jsonl")
        cache = getattr(self, "_sb_cache", None)
        if cache is not None and cache[0] == key and key is not None:
            return cache[1]
        try:
            sb = self._scoreboard()
        except Exception as e:  # noqa: BLE001  (a missing or half-written pairs file: the tab says so)
            return {"error": f"{type(e).__name__}: {str(e)[:120]}", "paired_days": 0, "min_paired_days": MIN_PAIRED_DAYS, "enough": False, "days": []}
        out = self._slim_scoreboard(sb)
        self._sb_cache = (key, out)
        return out

    def _slim_scoreboard(self, sb: dict) -> dict:
        keep = ("paired_days", "min_paired_days", "enough", "pairs_seen", "pairs_without_control", "mean_diff_bp_per_name", "days_picked_better",
                "picked_trades", "control_trades", "mean_diff_hold_bp_per_name", "days_picked_better_hold", "bearish_days",
                "mean_bearish_bp_per_name", "mean_bearish_hold_bp_per_name", "mean_picked_hold_bp_per_name", "mean_control_hold_bp_per_name")
        cols = ("day", "picked_bp_per_name", "control_bp_per_name", "diff_bp_per_name", "diff_hold_bp_per_name", "bearish_hold_bp_per_name", "engine_start_et")
        return {**{k: sb.get(k) for k in keep}, "days": [{k: d.get(k) for k in cols} for d in sb.get("days") or []]}

    def leads(self, day: str) -> list[dict]:
        """Every Lead agent report for `day`, newest first, each with the after-the-fact scoring when it exists. The raw model text is not sent."""
        out = []
        recs = sorted((x for x in _read_jsonl(self.lead_dir / "lead.jsonl", "lead") if x.get("day") == day), key=lambda x: str(x.get("stamp", "")), reverse=True)
        pool = {a["id"]: {"headline": a["headline"], "created_at": a["created_at"], "source": a["source"], "symbol": sym}          # every look of the day: a carried pick cites an earlier look's headline
                for x in recs for sym, arts in (x.get("shown") or {}).items() for a in arts}
        for j in recs:
            rec = {k: j.get(k) for k in LEAD_KEYS}
            rec["prompt_version"] = rec["prompt_version"] or "lead_v1"
            cited = {str(e["article_id"]) for p in (j.get("report") or {}).get("picks", []) for e in p.get("evidence", [])}
            rec["headlines"] = {i: pool[i] for i in cited if i in pool}
            try:
                rec["outcomes"] = json.loads((self.lead_dir / f"outcomes_{day}_{j.get('stamp')}.json").read_text())
            except (OSError, ValueError):
                rec["outcomes"] = None
            out.append(rec)
        return out

    def day(self, day: str) -> Optional[dict]:
        r = self._latest().get(day)
        if r is None:
            return None
        m, inputs = r.get("meta") or {}, sorted(r.get("inputs") or [], key=lambda x: x.get("rank") or 1e9)
        n = len(inputs)
        # how complete the Scout's inputs were: the share of eligible names that had each fact
        have = {"gap": sum(1 for i in inputs if i.get("gap_pct") is not None), "relvol": sum(1 for i in inputs if i.get("relvol") is not None),
                "sector": sum(1 for i in inputs if i.get("sector_vs_spy_pct") is not None), "spread": sum(1 for i in inputs if i.get("half_spread_bp") is not None)}
        groups: dict[str, dict] = {}
        for x in r.get("excluded") or []:
            g = groups.setdefault(_reason(x.get("why")), {"reason": _reason(x.get("why")), "n": 0, "examples": []})
            g["n"] += 1
            if len(g["examples"]) < 4:
                g["examples"].append(x.get("symbol"))
        return {"day": day, "asof_et": m.get("asof_et"), "window_et": m.get("window_et"), "version": r.get("version") or m.get("version"), "source": m.get("source"),
                "label": m.get("label"), "weights": m.get("weights"), "price_limits": m.get("price_limits"), "seconds": m.get("seconds"),
                "n_universe": m.get("n_universe"), "n_eligible": m.get("n_eligible"), "n_picks": m.get("n_picks"), "stamp": m.get("stamp"),
                "control_rule": m.get("control_rule"), "notes": r.get("notes") or [],
                "picks": [_slim(p) for p in r.get("picks") or []], "control": [_slim(p) for p in r.get("control") or []],
                "ranked": [_slim(i) for i in inputs[:TOP_N]], "coverage": {"n": n, **{k: have[k] for k in FACTORS}},
                "excluded": sorted(groups.values(), key=lambda g: -g["n"]), "leads": self.leads(day)}

    def payload(self, day: Optional[str] = None) -> dict:
        days = self.days()
        pick = day if day and any(d["day"] == day for d in days) else (days[0]["day"] if days else None)
        return {"days": days, "selected": pick, "detail": self.day(pick) if pick else None, "scoreboard": self.scoreboard()}
