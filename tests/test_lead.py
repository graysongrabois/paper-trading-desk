"""The Lead agent: point-in-time headlines, the checks on what the model returns, the logs, the after-the-fact scoring. Fake client and fake bars: no network, no model."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pandas as pd
import pytest

import aise.lead as L
from aise.lead import agent as A
from aise.lead import news as N
from aise.lead.outcomes import day_returns, score_day

ASOF = "2026-11-06T14:25:00+00:00"          # 09:25 ET


def art(i, ts, headline, symbols, source="benzinga", summary=""):
    return {"id": i, "created_at": ts, "source": source, "headline": headline, "summary": summary, "symbols": symbols}


ARTS = [art(1, "2026-11-06T11:00:00Z", "Acme beats earnings estimates", ["ACME"]),
        art(2, "2026-11-06T12:00:00Z", "Acme beats earnings estimates!", ["ACME"]),           # same headline once punctuation is ignored
        art(3, "2026-11-06T13:00:00Z", "Rival Corp recalls product", ["RIVL", "ACME"]),
        art(4, "2026-11-06T14:26:00Z", "Published a minute AFTER the decision time", ["ACME"]),  # must never be shown
        art(5, "2026-11-06T13:30:00Z", "Market roundup", ["A", "B", "C", "D", "E", "F", "G"]),    # a roundup tagging 7 names
        art(6, "2026-11-06T13:40:00Z", "Unlisted name news", ["ZZZZ"]),
        {"id": 7, "headline": "no timestamp"}]


def row(sym, rank, **kw):
    r = {"symbol": sym, "rank": rank, "score": 0.5, "price": 50.0, "gap_pct": None, "relvol": None, "sector": "Tech", "sector_vs_spy_pct": 0.4, "half_spread_bp": 1.5, "prev_session_pct": 0.1}
    r.update(kw)
    return r


def scout_rec():
    inputs = [row("ACME", 1, gap_pct=2.0, relvol=3.0), row("RIVL", 2), row("QUIET", 3)]
    return {"kind": "scout", "version": "scout_v1", "day": "2026-11-06", "asof": ASOF, "inputs": inputs, "picks": [{"symbol": "QUIET"}], "control": [{"symbol": "RIVL"}],
            "meta": {"asof_et": "2026-11-06 09:25", "stamp": "20261107T000000Z"}}


GOOD = {"market_context": "Quiet.", "picks": [
    {"symbol": "acme", "direction": "up", "basis": "news", "horizon": "intraday", "thesis": "t", "catalyst": "c", "evidence": [{"article_id": "1", "why": "w"}, {"article_id": "999", "why": "made up"}],
     "second_order": "", "counter_evidence": "x", "invalidation": "y", "watch_for_at_open": "z", "data_gaps": "", "confidence": {k: "low" for k in ("event_real", "exposure", "impact_size", "not_priced_in", "timing")}},
    {"symbol": "NOPE", "direction": "up", "basis": "quant", "horizon": "intraday", "thesis": "t", "catalyst": "c", "evidence": [], "second_order": "", "counter_evidence": "x", "invalidation": "y",
     "data_gaps": "", "confidence": {k: "low" for k in ("event_real", "exposure", "impact_size", "not_priced_in", "timing")}}],
    "passed_over": [{"symbol": "RIVL", "why": "priced in"}, {"symbol": "GHOST", "why": "?"}]}


class FakeClient:
    def __init__(self, reply=None, raise_=None, stop="end_turn"):
        self.calls, self.reply, self.raise_, self.stop = [], reply, raise_, stop
        self.beta = NS(messages=NS(create=self._create))

    def with_options(self, **kw):
        return self

    def _create(self, **kw):
        self.calls.append(kw)
        if self.raise_:
            raise self.raise_
        txt = self.reply if isinstance(self.reply, str) else json.dumps(self.reply)
        return NS(content=[NS(type="text", text=txt)], stop_reason=self.stop, usage=NS(input_tokens=15000, output_tokens=5000, cache_read_input_tokens=0, cache_creation_input_tokens=0))


# ---------- headlines
def test_window_spans_the_weekend_on_a_monday_and_starts_at_the_previous_close():
    s, e = N.window("2026-11-09T14:25:00Z")                                   # Monday 09:25 ET
    assert s == pd.Timestamp("2026-11-06T21:00:00Z") and e == pd.Timestamp("2026-11-09T14:25:00Z")
    s2, _ = N.window(ASOF)                                                    # Friday: Thursday's close, 16:00 ET = 21:00 UTC
    assert s2 == pd.Timestamp("2026-11-05T21:00:00Z")


def test_clean_cuts_at_the_decision_time_and_drops_repeats_and_broken_rows():
    out = N.clean(ARTS, ASOF)
    ids = [a["id"] for a in out]
    assert "4" not in ids and "7" not in ids and "2" not in ids               # after the cut, no timestamp, duplicate headline
    assert ids == ["1", "3", "5", "6"] and all(pd.Timestamp(a["created_at"]) <= pd.Timestamp(ASOF) for a in out)


def test_brief_leaves_out_roundups_and_unlisted_names_and_ranks_by_coverage():
    b = N.brief(N.clean(ARTS, ASOF), {"ACME", "RIVL", "QUIET", "A"})
    assert list(b["names"]) == ["ACME", "RIVL"] and b["dropped_roundups"] == 1 and "A" not in b["names"] and "ZZZZ" not in b["names"]
    assert [a["id"] for a in b["names"]["ACME"]] == ["3", "1"]                # newest first


def test_fetch_filters_to_the_universe_pages_through_and_says_when_the_cap_cut_it_short():
    pages = [{"news": [art(i, "2026-11-06T11:00:00Z", f"h{i}", ["ACME"])], "next_page_token": "t"} for i in range(3)]
    seen = []

    def get(url, p):
        seen.append(p)
        return pages[len(seen) - 1]

    a, cut = N.fetch(get, pd.Timestamp("2026-11-05T21:00:00Z"), pd.Timestamp(ASOF), symbols=["ACME", "RIVL"], max_pages=3)
    assert len(a) == 3 and cut is True and seen[0]["symbols"] == "ACME,RIVL" and "page_token" not in seen[0] and seen[1]["page_token"] == "t"
    done = [{"news": [art(1, "2026-11-06T11:00:00Z", "h", ["ACME"])]}]
    assert N.fetch(lambda u, p: done[0], pd.Timestamp("2026-11-05T21:00:00Z"), pd.Timestamp(ASOF), max_pages=3)[1] is False


def test_a_cut_short_headline_read_is_said_in_the_input_and_the_log(tmp_path):
    out = A.run_lead("2026-11-06", scout_rec(), ARTS, client=FakeClient(GOOD), news_truncated=True, out_dir=tmp_path)
    assert out["news"]["truncated"] is True and "hit its size cap" in next(tmp_path.glob("input_*.txt")).read_text()


# ---------- checks on what the model returns
def test_validate_removes_what_the_input_does_not_support():
    rep, bad = A.validate(GOOD, {"ACME", "RIVL"}, {"1", "3"})
    assert [p["symbol"] for p in rep["picks"]] == ["ACME"]                    # symbol upper-cased; NOPE removed
    assert rep["picks"][0]["evidence"] == [{"article_id": "1", "why": "w"}]   # article 999 was never shown
    assert [q["symbol"] for q in rep["passed_over"]] == ["RIVL"]
    assert any("NOPE" in b for b in bad) and any("999" in b for b in bad) and any("GHOST" in b for b in bad)


def test_a_news_pick_with_no_valid_headline_is_removed_and_picks_are_capped():
    p = dict(GOOD["picks"][0], evidence=[{"article_id": "999", "why": "x"}])
    rep, bad = A.validate({"market_context": "", "picks": [p], "passed_over": []}, {"ACME"}, {"1"})
    assert rep["picks"] == [] and any("no valid headline" in b for b in bad)
    many = [dict(GOOD["picks"][1], symbol=f"S{i}") for i in range(12)]
    rep, bad = A.validate({"market_context": "", "picks": many, "passed_over": []}, {f"S{i}" for i in range(12)}, set())
    assert len(rep["picks"]) == A.MAX_PICKS and any("beyond" in b for b in bad)


# ---------- the run
def test_run_logs_the_input_the_report_the_cost_and_the_violations(tmp_path):
    c = FakeClient(GOOD)
    out = A.run_lead("2026-11-06", scout_rec(), ARTS, variant="v2", client=c, out_dir=tmp_path)
    assert out["status"] == "ok" and out["cost_usd"] == pytest.approx(15000 * 2e-6 + 5000 * 10e-6) and out["model"] == "claude-sonnet-5-5"
    assert [p["symbol"] for p in out["report"]["picks"]] == ["ACME"] and out["violations"]
    line = json.loads((tmp_path / "lead.jsonl").read_text().splitlines()[-1])
    assert line["input_sha256"] == out["input_sha256"] and line["prompt_sha256"] == A.PROMPT_SHA256
    text = next(tmp_path.glob("input_2026-11-06_*.txt")).read_text()
    assert "AFTER the decision time" not in text and "Rival Corp recalls product" in text and "Market roundup" not in text
    kw = c.calls[0]
    assert "tools" not in kw and kw["output_config"]["format"]["type"] == "json_schema" and kw["messages"][0]["content"] == text


def test_dry_run_and_over_budget_and_failures_never_raise_and_never_bill(tmp_path):
    c = FakeClient(GOOD)
    d = A.run_lead("2026-11-06", scout_rec(), ARTS, client=c, dry=True, out_dir=tmp_path)
    o = A.run_lead("2026-11-06", scout_rec(), ARTS, client=c, max_usd=0.0001, out_dir=tmp_path)
    assert d["status"] == "dry" and "prompt" in d and o["status"] == "over_budget" and not c.calls and not list(tmp_path.glob("*"))
    assert A.run_lead("2026-11-06", scout_rec(), ARTS, client=FakeClient(raise_=RuntimeError("boom")), out_dir=tmp_path)["status"] == "error"
    assert A.run_lead("2026-11-06", scout_rec(), ARTS, client=FakeClient("not json"), out_dir=tmp_path)["status"] == "bad_json"
    assert A.run_lead("2026-11-06", scout_rec(), ARTS, client=FakeClient(GOOD, stop="refusal"), out_dir=tmp_path)["status"] == "refused"
    assert A.run_lead("2026-11-06", scout_rec(), ARTS, client=FakeClient(GOOD, stop="max_tokens"), out_dir=tmp_path)["status"] == "truncated"


def test_scout_record_takes_the_newest_run_of_the_day(tmp_path):
    a, b = scout_rec(), scout_rec()
    b["meta"] = {"asof_et": "2026-11-06 09:25", "stamp": "20261108T000000Z"}
    b["version"] = "newer"
    (tmp_path / "scout.jsonl").write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n" + "{half")
    assert A.scout_record("2026-11-06", tmp_path)["version"] == "newer" and A.scout_record("2026-01-01", tmp_path) is None


# ---------- after-the-fact scoring
class FakeBars:
    def __init__(self, series):
        self.series = series

    def intraday(self, symbols, start, end):
        out = {}
        for s in symbols:
            if s in self.series:
                o, c = self.series[s]
                t = pd.to_datetime(["2026-11-06T14:30:00Z", "2026-11-06T15:25:00Z", "2026-11-06T20:55:00Z", "2026-11-06T22:00:00Z"], utc=True)   # last one is after the close
                out[s] = pd.DataFrame({"t": t, "o": [o, o, o, 1.0], "h": [o] * 4, "l": [o] * 4, "c": [o * 1.001, o * 1.002, c, 9.0], "v": [1.0] * 4})
        return out


def test_scoring_uses_regular_hours_only_and_subtracts_the_cost_and_is_logged(tmp_path):
    src = FakeBars({"ACME": (100.0, 101.0), "QUIET": (50.0, 49.5), "RIVL": (20.0, 20.0), "SPY": (600.0, 603.0)})
    r = day_returns(src, ["ACME"], "2026-11-06")
    assert r["ACME"]["ret_bp"] == 100.0 and r["ACME"]["bars"] == 3 and r["ACME"]["first_hour_bp"] == 20.0     # the 22:00 UTC bar is excluded
    lead = {"report": {"picks": [{"symbol": "ACME"}], "passed_over": [{"symbol": "RIVL"}]}}
    res = score_day("2026-11-06", src, scout_rec(), lead, out_dir=tmp_path)
    assert res["lead"]["names"][0]["net_bp"] == 97.0 and res["scout"]["mean_gross_bp"] == -100.0 and res["spy_bp"] == 50.0
    assert json.loads(next(tmp_path.glob("outcomes_2026-11-06_*.json")).read_text())["day"] == "2026-11-06" and res["directions_recorded"] is False     # this fake report has no direction


def test_down_calls_are_scored_as_shorts_and_unclear_ones_are_listed_but_not_scored(tmp_path):
    src = FakeBars({"ACME": (100.0, 101.0), "QUIET": (50.0, 49.5), "RIVL": (20.0, 20.0), "SPY": (600.0, 603.0)})
    picks = [{"symbol": "ACME", "direction": "down"}, {"symbol": "QUIET", "direction": "unclear"}, {"symbol": "RIVL", "direction": "up"}]
    res = score_day("2026-11-06", src, scout_rec(), {"stamp": "S1", "prompt_version": "lead_v2", "report": {"picks": picks, "passed_over": []}}, out_dir=tmp_path)
    g, by = res["lead"], {x["symbol"]: x for x in res["lead"]["names"]}
    assert res["directions_recorded"] is True and g["n"] == 2 and g["n_listed"] == 3
    assert by["ACME"]["signed_bp"] == -100.0 and by["ACME"]["net_bp"] == -103.0 and by["QUIET"]["net_bp"] is None
    assert by["ACME"]["vs_spy_bp"] == -50.0            # shorting ACME (-100) against shorting SPY (-50) on the same day


# ---------- v3: priority tiers, held names first, follow-up looks
from aise.lead import candidates as C


def rows3():
    return [row("ACME", 1, gap_pct=2.0, relvol=3.0, window_volume_avg=50.0, prev_session_pct=-3.0),          # early volume is 3x a 50-share baseline: not evidence
            row("RIVL", 2, relvol=2.0, window_volume_avg=900.0, sector_vs_spy_pct=-2.0),
            row("QUIET", 3, half_spread_bp=0.5),                                                                # nothing unusual except a cheap spread
            row("BIGGAP", 4, gap_pct=8.0)] + [row(f"F{i}", 5 + i, prev_session_pct=-2.0) for i in range(30)]


def test_unusual_numbers_count_and_a_cheap_spread_does_not_and_a_tiny_volume_baseline_is_not_trusted():
    r = {r["symbol"]: r for r in rows3()}
    assert C.usable_relvol(r["ACME"]) is None and C.usable_relvol(r["RIVL"]) == 2.0
    assert C.info_score(r["BIGGAP"]) > C.info_score(r["RIVL"]) > C.info_score(r["QUIET"])
    assert C.info_score(dict(r["QUIET"], half_spread_bp=0.1)) == C.info_score(dict(r["QUIET"], half_spread_bp=9.0))      # cost is a filter, not a reason to look


def test_tiers_come_out_held_then_watchlist_then_news_then_quant_and_each_name_is_in_one_tier():
    news = {"RIVL": [{"id": "1"}, {"id": "2"}], "ACME": [{"id": "3"}], "NOTLISTED": [{"id": "4"}]}
    out = C.select(rows3(), news, holdings=["zzz", "acme"], watchlist=["QUIET", "ACME"], max_quant=2)
    assert out[:4] == [("ACME", "held"), ("ZZZ", "held"), ("QUIET", "watch"), ("RIVL", "news")]               # held first, even a name the scout never saw; ACME is held, not news
    assert [t for _, t in out].count("quant") == 2 and len({s for s, _ in out}) == len(out) and "NOTLISTED" not in dict(out)
    assert out[-2][0] == "BIGGAP"                                                                                  # the strongest quant-only name leads its tier


def test_the_tape_line_describes_a_risk_off_session_and_declines_to_describe_a_thin_one():
    assert "risk-off" in C.tape(rows3()) and "too few" in C.tape(rows3()[:5])


def test_v3_input_puts_held_names_first_hides_a_tiny_baseline_and_never_shows_the_future(tmp_path):
    c = FakeClient(dict(GOOD, held_review=[{"symbol": "acme", "stance": "hold", "what_changed": "x", "why": "y"}, {"symbol": "OTHER", "stance": "exit", "what_changed": "", "why": ""}]))
    sr = scout_rec()
    sr["inputs"] = rows3()
    out = A.run_lead("2026-11-06", sr, ARTS, holdings=["acme"], watchlist=["QUIET"], client=c, out_dir=tmp_path)
    text = next(tmp_path.glob("input_*.txt")).read_text()
    assert text.index("HELD POSITIONS") < text.index("ON THE WATCHLIST") < text.index("NEW NEWS") < text.index("QUANT-LED")
    assert "THE TAPE:" in text and "AFTER the decision time" not in text and "early volume 3.0x" not in text            # ACME's 3x is hidden: its baseline is 50 shares
    assert out["variant"] == "v3" and out["prompt_version"] == A.PROMPT_VERSION_V3 and out["tiers"]["ACME"] == "held" and out["holdings"] == ["ACME"]
    assert [h["symbol"] for h in out["report"]["held_review"]] == ["ACME"] and any("OTHER" in v for v in out["violations"])
    props = c.calls[0]["output_config"]["format"]["schema"]["properties"]
    assert "held_review" in props and "rank" in props["picks"]["items"]["properties"]


def test_a_held_name_with_no_news_is_still_shown_and_a_missed_review_is_reported():
    rep, bad = A.validate_v3({"market_context": "", "picks": [], "passed_over": [], "held_review": []}, {"ACME"}, set(), {"ACME"})
    assert rep["held_review"] == [] and any("ACME was not reviewed" in b for b in bad)


def test_ranks_are_renumbered_one_to_n_in_the_order_the_agent_gave_them():
    two = [dict(GOOD["picks"][0], symbol="ACME", rank=7), dict(GOOD["picks"][0], symbol="RIVL", rank=2)]
    rep, _ = A.validate_v3({"market_context": "", "picks": two, "passed_over": [], "held_review": []}, {"ACME", "RIVL"}, {"1"}, set())
    assert [(p["symbol"], p["rank"]) for p in rep["picks"]] == [("RIVL", 1), ("ACME", 2)]


def test_a_follow_up_look_passes_only_what_is_new_and_a_summary_of_the_last_look_and_is_smaller(tmp_path):  # noqa: C901
    sr = scout_rec()
    sr["inputs"] = rows3()
    first = A.run_lead("2026-11-06", sr, ARTS, client=FakeClient(GOOD), out_dir=tmp_path)
    prior = {"asof_et": "08:30", "market_context": "earlier view", "picks": [{"symbol": "ACME", "rank": 1, "direction": "up", "thesis": "earlier thesis"}], "held_review": []}
    second = A.run_lead("2026-11-06", sr, ARTS, since="2026-11-06T12:30:00Z", prior=prior, look=2, client=FakeClient(GOOD), out_dir=tmp_path)
    t = sorted(tmp_path.glob("input_*.txt"), key=lambda p: p.stat().st_mtime)
    text2 = t[-1].read_text()
    assert "LAST LOOK (08:30 ET)" in text2 and "earlier thesis" in text2 and "Rival Corp recalls product" in text2          # published 13:00Z, after the earlier look
    assert "Acme beats earnings estimates" not in text2                                                                    # published 11:00Z, already seen at the earlier look
    assert second["look"] == {"index": 2, "since": "2026-11-06T12:30:00Z"} and second["est_input_tokens"] < first["est_input_tokens"] + 400


# ---------- it can only propose
def test_the_lead_package_cannot_reach_the_runner_the_console_or_the_broker():
    banned = ("aise.live", "live.", "event_engine", "broker", "console", "runner")
    for f in Path(L.__file__).parent.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [("." * node.level) + (node.module or "")] + [a.name for a in node.names]
            for m in mods:
                assert not any(b in m for b in banned), f"{f.name} imports {m}"
        src = f.read_text()
        for name in ("submit_order", "cancel_order", "close_position", "close_all_positions", "positions(", "account("):
            assert name not in src, (f.name, name)


# ---------- judging a variant across days
def _g(names):
    sc = [x for x in names if x["sign"]]
    return {"names": names, "n": len(sc), "n_listed": len(names), "mean_net_bp": sum(x["net_bp"] for x in sc) / len(sc) if sc else None}


def _n(sym, net, vs, sign=1):
    return {"symbol": sym, "sign": sign, "net_bp": net, "vs_spy_bp": vs, "signed_bp": net, "ret_bp": net}


def test_aggregation_uses_the_day_as_the_unit_and_reports_a_standard_error_and_the_pairing():
    from aise.lead.outcomes import aggregate

    d1 = {"day": "d1", "lead": _g([_n("A", 100.0, 50.0), _n("B", 300.0, 250.0)]), "control": _g([_n("C", 0.0, -50.0)]), "scout": _g([_n("S", 40.0, -10.0)]), "lead_top3": None, "passed_over": _g([])}
    d2 = {"day": "d2", "lead": _g([_n("A", -100.0, -50.0)]), "control": _g([_n("C", -200.0, -150.0)]), "scout": _g([_n("S", -100.0, -50.0)]), "lead_top3": None, "passed_over": _g([])}
    r = aggregate([d1, d2])
    assert r["n_days"] == 2 and r["lead"]["mean_net_bp"] == 50.0 and r["lead"]["names"] == 3                  # day means 200 and -100: averaged by day, not by name
    assert r["lead"]["se_net_bp"] == 150.0 and r["lead"]["mean_vs_spy_bp"] == pytest.approx(50.0) and r["lead"]["hit_rate_vs_spy"] == pytest.approx(2 / 3, abs=0.001)
    assert r["lead_minus_control"] == {"days": 2, "mean_bp": 150.0, "se_bp": 50.0} and r["lead_top3"]["days_with_picks"] == 0
    assert aggregate([d1])["lead"]["se_net_bp"] is None                                                      # one day: no standard error is claimed


# ---------- unusual price and volume (what retail traders watch), from sessions before the decision day only
from aise.lead import unusual as U


def daily(n=25, last_vol=100.0, last_close=100.0, base_close=100.0, last_high=None):
    dates = pd.bdate_range(end="2026-11-05", periods=n)
    c = [base_close + (0.5 if i % 2 else -0.5) for i in range(n)]          # a quiet stock: it wobbles by one point a day around 100
    c[-1] = last_close
    return pd.DataFrame({"date": dates, "o": c, "h": [x + 1.0 for x in c[:-1]] + [last_high or last_close + 1.0], "l": [x - 1.0 for x in c], "c": c, "v": [100.0] * (n - 1) + [last_vol]})


def test_unusual_volume_a_big_move_and_a_breakout_are_measured_against_the_stocks_own_history():
    f = U.unusual_facts({"X": daily(last_vol=400.0, last_close=108.0)}, "2026-11-06")["X"]
    assert f["vol_x"] == 4.0 and f["move_z"] > 5 and f["breakout"] == "20-day high" and f["sessions"] == 21
    quiet = U.unusual_facts({"Q": daily()}, "2026-11-06")["Q"]
    assert quiet["vol_x"] == 1.0 and abs(quiet["move_z"]) < 3 and quiet["breakout"] is None


def test_unusual_facts_use_only_sessions_before_the_decision_day():
    """Prefix equals full: rows on or after the decision day change nothing."""
    d = daily()
    future = pd.DataFrame({"date": pd.bdate_range(start="2026-11-06", periods=3), "o": 1.0, "h": 999.0, "l": 0.5, "c": 500.0, "v": 1e9})
    assert U.unusual_facts({"X": d}, "2026-11-06") == U.unusual_facts({"X": pd.concat([d, future], ignore_index=True)}, "2026-11-06")
    assert U.unusual_facts({"X": d.head(5)}, "2026-11-06") == {}                                                         # too little history: nothing is claimed


def test_only_a_notable_clause_is_written_and_an_ordinary_name_costs_no_tokens():
    big = U.unusual_facts({"X": daily(last_vol=400.0, last_close=108.0)}, "2026-11-06")["X"]
    s = U.describe(big)
    assert s.startswith("yesterday:") and "volume 4.0x" in s and "20-day high" in s
    assert U.describe(U.unusual_facts({"Q": daily()}, "2026-11-06")["Q"]) == "" and U.describe(None) == ""


def test_a_name_with_unusual_volume_and_a_breakout_but_no_gap_is_picked_up_as_quant_led():
    plain = row("PLAIN", 1)
    hot = dict(row("HOT", 2), unusual=U.unusual_facts({"X": daily(last_vol=400.0, last_close=108.0)}, "2026-11-06")["X"])
    assert C.info_score(hot) > C.info_score(plain)
    assert ("HOT", "quant") in C.select([plain, hot], {}, max_quant=3)


def test_the_agent_is_shown_the_unusual_clause_and_the_log_counts_how_many_names_had_one(tmp_path):
    sr = scout_rec()
    out = A.run_lead("2026-11-06", sr, ARTS, unusual={"ACME": U.unusual_facts({"X": daily(last_vol=400.0, last_close=108.0)}, "2026-11-06")["X"]}, client=FakeClient(GOOD), out_dir=tmp_path)
    text = next(tmp_path.glob("input_*.txt")).read_text()
    assert "yesterday: volume 4.0x its 20-day average" in text and out["unusual_names"] == 1
    assert "widely known and weak evidence" in A.SYSTEM_V3
    v2 = A.run_lead("2026-11-06", sr, ARTS, variant="v2", unusual={"ACME": {"vol_x": 9.0}}, client=FakeClient(GOOD), out_dir=tmp_path)
    assert v2["unusual_names"] == 0                                                                                          # the v2 baseline never sees it


def _crowd(n=30, spike=None):
    """n names that all had 4x volume yesterday (a market-wide spike), and optionally one that had `spike`x."""
    d = {f"N{i}": daily(last_vol=400.0, last_close=95.0) for i in range(n)}
    if spike:
        d["STAR"] = daily(last_vol=100.0 * spike, last_close=95.0)
    return U.unusual_facts(d, "2026-11-06")


def test_a_market_wide_spike_in_volume_and_breakouts_is_not_called_unusual_for_every_name():
    f = _crowd()
    assert f["N0"]["vol_x"] == 4.0 and f["N0"]["vol_rel"] == 1.0 and U.describe(f["N0"]).count("volume") == 0       # everyone had 4x: nothing stands out
    f = _crowd(spike=10)
    assert "volume 10.0x its 20-day average (2.5x the market's)" in U.describe(f["STAR"])                            # one name at 10x does
    lows = {f"L{i}": daily(last_close=80.0) for i in range(30)}                                                       # all 30 closed at a 20-day low: that is the market
    fl = U.unusual_facts(lows, "2026-11-06")["L0"]
    assert fl["breakout"] == "20-day low" and fl["breakout_common"] is True and "20-day low" not in U.describe(fl)


def test_candidate_scoring_uses_the_relative_numbers_so_a_crowd_of_spikes_does_not_swamp_the_one_that_matters():
    f = _crowd(spike=10)
    a = dict(row("N0", 1), unusual=f["N0"])
    star = dict(row("STAR", 2), unusual=f["STAR"])
    assert C.info_score(star) > C.info_score(a)


def test_a_follow_up_look_keeps_the_last_looks_picks_and_their_evidence_in_view_so_they_can_be_carried_over(tmp_path):
    """The flaw found by reading a real follow-up: picks with no new headline dropped out of the input, so the agent could not carry them and the validator removed them."""
    sr = scout_rec()
    sr["inputs"] = rows3()
    first = A.run_lead("2026-11-06", sr, ARTS, client=FakeClient(GOOD), out_dir=tmp_path)
    prior = A.summarize_prior(first)
    assert prior["picks"][0]["symbol"] == "ACME" and prior["picks"][0]["evidence"][0]["id"] == "1" and "Acme beats" in prior["picks"][0]["evidence"][0]["headline"]
    carry = dict(GOOD, picks=[dict(GOOD["picks"][0], evidence=[{"article_id": "1", "why": "still stands"}])])        # cites the EARLIER look's article
    second = A.run_lead("2026-11-06", sr, ARTS, since="2026-11-06T13:50:00Z", prior=prior, look=2, client=FakeClient(carry), out_dir=tmp_path)
    text = sorted(tmp_path.glob("input_*.txt"), key=lambda p: p.stat().st_mtime)[-1].read_text()
    assert "CARRIED FROM THE LAST LOOK" in text and second["tiers"]["ACME"] == "carried" and "evidence 1 |" in text
    assert [p["symbol"] for p in second["report"]["picks"]] == ["ACME"] and not any(("pick" in v and "passed_over" not in v) or "cited" in v for v in second["violations"])      # the carried pick and its old citation are valid (only the fixture's fake GHOST is removed)


def test_the_carried_tier_sits_after_held_and_watchlist_and_before_news():
    out = C.select(rows3(), {"RIVL": [{"id": "1"}]}, holdings=["ACME"], watchlist=["QUIET"], carried=["BIGGAP", "ACME"], max_quant=0)
    assert [t for _, t in out] == ["held", "watch", "carried", "news"] and dict(out)["BIGGAP"] == "carried"
