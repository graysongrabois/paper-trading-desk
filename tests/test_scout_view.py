"""The Scout tab's data (viewer/scoutview.py) and its route. Fake scout.jsonl in tmp; no network, no model. Read-only is checked too."""
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from aise.viewer import server
from aise.viewer.scoutview import ScoutView, valid_day


def row(sym, rank, score, parts=None, **kw):
    r = {"symbol": sym, "rank": rank, "score": score, "price": 50.0, "price_bucket": "50-100", "gap_pct": None, "relvol": None, "sector": None, "sector_basis": None,
         "sector_fund": None, "sector_vs_spy_pct": None, "half_spread_bp": 1.5, "prev_session_pct": 0.1, "rank_parts": parts or {"spread": 0.9}, "inputs_missing": [],
         "pre_open_bars": 0, "sentence": f"{sym}: test sentence."}
    r.update(kw)
    return r


def rec(day, stamp, picks, inputs=None, excluded=None):
    inputs = inputs if inputs is not None else picks
    return {"kind": "scout", "version": "scout_v1", "day": day, "asof": day + "T14:25:00+00:00", "picks": picks, "control": [row("ZZZ", 40, 0.4)], "inputs": inputs,
            "excluded": excluded or [], "notes": [],
            "meta": {"asof_et": day + " 09:25", "stamp": stamp, "n_universe": 100, "n_eligible": len(inputs), "n_picks": len(picks), "source": "alpaca", "weights": {"gap": .3, "relvol": .3, "sector": .2, "spread": .2},
                     "price_limits": [20, 800], "window_et": "08:00-09:25", "seconds": 3.0, "label": "description, not evidence of an edge", "control_rule": "random"}}


@pytest.fixture()
def sdir(tmp_path):
    d = tmp_path / "scout"
    d.mkdir()
    a = rec("2026-11-05", "20261106T000000Z", [row("OLD", 1, 0.5)])
    b = rec("2026-11-05", "20261106T010000Z", [row("NEW", 1, 0.9, {"gap": 1.0, "relvol": 0.8, "sector": 0.7, "spread": 0.6}, gap_pct=1.2, relvol=2.0, sector_vs_spy_pct=0.4, sector="Tech", sector_fund="XLK")],
            inputs=[row("NEW", 1, 0.9, {"gap": 1.0, "relvol": 0.8, "sector": 0.7, "spread": 0.6}, gap_pct=1.2, relvol=2.0, sector_vs_spy_pct=0.4), row("MID", 2, 0.4)],
            excluded=[{"symbol": "AAA", "why": "price 14.99 outside $20-$800"}, {"symbol": "BBB", "why": "price 3204.34 outside $20-$800"}, {"symbol": "CCC", "why": "no completed daily bars"}])
    c = rec("2026-11-06", "20261107T000000Z", [row("LATE", 1, 0.8)])
    (d / "scout.jsonl").write_text("\n".join(json.dumps(x) for x in (a, b, c)) + "\n" + '{"kind": "scout", "day": "2026-11-07", "pic')       # last line half-written
    return d


def test_newest_run_of_a_day_wins_and_a_half_written_line_is_skipped(sdir):
    v = ScoutView(sdir, scoreboard=lambda: {"paired_days": 0, "min_paired_days": 20, "enough": False, "days": []})
    days = v.days()
    assert [d["day"] for d in days] == ["2026-11-06", "2026-11-05"]          # newest first, no row for the broken line
    assert [d["picks"] for d in days] == [["LATE"], ["NEW"]]


def test_detail_has_coverage_exclusion_groups_and_only_the_fields_the_tab_uses(sdir):
    d = ScoutView(sdir).day("2026-11-05")
    assert d["coverage"] == {"n": 2, "gap": 1, "relvol": 1, "sector": 1, "spread": 2}
    ex = {g["reason"]: g for g in d["excluded"]}
    assert ex["price outside $20-$800"]["n"] == 2 and ex["price outside $20-$800"]["examples"] == ["AAA", "BBB"] and ex["no completed daily bars"]["n"] == 1
    assert d["excluded"][0]["n"] == 2                                          # biggest group first
    assert [r["symbol"] for r in d["ranked"]] == ["NEW", "MID"] and "inputs" not in d and "sessions" not in d["picks"][0]
    assert d["n_eligible"] == 2 and d["label"].startswith("description")


def test_payload_picks_the_newest_day_by_default_and_ignores_an_unknown_day(sdir):
    v = ScoutView(sdir, scoreboard=lambda: {"paired_days": 3, "min_paired_days": 20, "enough": False, "days": []})
    assert v.payload()["selected"] == "2026-11-06" and v.payload("2026-11-05")["detail"]["picks"][0]["symbol"] == "NEW"
    assert v.payload("1999-01-01")["selected"] == "2026-11-06"
    assert v.payload()["scoreboard"]["paired_days"] == 3


def test_no_scout_runs_yet_is_an_empty_payload_not_an_error(tmp_path):
    p = ScoutView(tmp_path / "nothing").payload()
    assert p["days"] == [] and p["selected"] is None and p["detail"] is None
    assert p["scoreboard"]["paired_days"] == 0 and p["scoreboard"]["enough"] is False          # the real scoreboard builder on an empty folder


def test_a_broken_scoreboard_is_a_message_and_the_rest_still_loads(sdir):
    def boom():
        raise ValueError("pairs file is broken")

    p = ScoutView(sdir, scoreboard=boom).payload()
    assert "pairs file is broken" in p["scoreboard"]["error"] and p["detail"]["day"] == "2026-11-06"


def test_valid_day():
    assert valid_day("2026-11-06") and not valid_day("../x") and not valid_day("2026-11-6") and not valid_day("")


# ---------- the route and the page
def call(url, headers=None, data=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}, data=data)) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_route_is_read_only_and_validates_the_day(sdir, tmp_path):
    logs = sdir.parent
    s, port, _ = server.start(logs, port=0)
    try:
        base = f"http://127.0.0.1:{port}"
        code, j = call(base + "/api/scout")
        assert code == 200 and j["selected"] == "2026-11-06" and len(j["days"]) == 2
        assert call(base + "/api/scout?day=2026-11-05")[1]["detail"]["picks"][0]["symbol"] == "NEW"
        assert call(base + "/api/scout?day=../../etc")[0] == 400
        assert call(base + "/api/scout", headers={"Host": "evil.example"})[0] == 403
        assert call(base + "/api/scout", data=b"{}")[0] == 405               # nothing can be written through this address
    finally:
        s.shutdown()


def test_every_control_in_the_scout_tab_has_a_learn_tip():
    js = Path(server.STATIC) / "js"
    tips = set(re.findall(r"data-tip=\"([\w-]+)\"", (js / "scout.js").read_text())) | {"tab-scout"}
    known = set(re.findall(r"^\s*'?([\w-]+)'?:\s*\[", (js / "learn.js").read_text(), flags=re.M))
    assert "scout-picks" in tips and not (tips - known), tips - known


def test_the_scout_tab_writes_only_through_the_cockpits_own_control_helpers_and_the_only_buy_is_the_owners_two_click_buy_now():
    """Revised 2026-11-08 (OVERNIGHT_CARRY_SCOPE.md §4c, owner's request): owner.js has ONE buy, BUY_NOW (one share, armed then confirmed), and the
    overnight carry calls; the Scout tab still has no buy at all."""
    js = Path(server.STATIC) / "js"
    src, own = (js / "scout.js").read_text(), (js / "owner.js").read_text()
    for name, text in (("scout.js", src), ("owner.js", own)):
        assert "fetch(" not in text and "/control/" not in text and "XMLHttpRequest" not in text and "method:" not in text, name       # neither can call the server itself
    assert src.count("CT.") == 1 and "CT.setWatchlist(" in src                                                                           # the Scout tab's own write: the list
    assert own.count("CT.") == 2 and "CT.ownerCall(" in own and "CT.carryCall(" in own                                                   # owner.js: the per-stock call and the overnight call
    ctl = (js / "controls.js").read_text()
    assert ctl.count("post('/control/watchlist'") >= 2 and "export async function setWatchlist" in ctl
    assert ctl.count("post('/control/owner_call'") == 1 and "export async function ownerCall" in ctl
    assert ctl.count("post('/control/carry'") == 1 and "export async function carryCall" in ctl
    assert not re.search(r'data-act="[a-z-]*buy', src)
    assert set(re.findall(r"call\('([A-Z_]+)'", own)) == {"SELL_NOW", "BUY_NOW", "HOLD", "RELEASE_HOLD", "NEVER_BUY", "ALLOW_BUY"}     # only the calls the server accepts
    assert "case 'owner-arm-buy'" in own and "Confirm: buy 1" in own                                                                      # the buy is armed first, then confirmed


# ---------- the Lead agent's reports
def lead_rec(day, stamp, version=None, picks=None):
    r = {"kind": "lead", "day": day, "stamp": stamp, "model": "claude-sonnet-5-5", "effort": "high", "status": "ok", "cost_usd": 0.1, "seconds": 9.0, "usage": {}, "coverage": {}, "asof_et": day + " 09:25",
         "news": {"n_articles": 300, "newest_headline": day + "T14:20:00Z"}, "violations": [], "raw": "SECRET-RAW-TEXT",
         "report": {"market_context": "ctx", "passed_over": [], "picks": picks if picks is not None else [{"symbol": "ACME", "evidence": [{"article_id": "1", "why": "w"}]}]},
         "shown": {"ACME": [{"id": "1", "created_at": day + "T13:00:00Z", "source": "benzinga", "headline": "Acme beats"}, {"id": "2", "created_at": day + "T13:05:00Z", "source": "benzinga", "headline": "never cited"}]}}
    if version:
        r["prompt_version"] = version
    return r


def test_lead_reports_come_newest_first_with_outcomes_cited_headlines_only_and_no_raw_text(sdir):
    lead_dir = sdir.parent / "lead"
    lead_dir.mkdir()
    (lead_dir / "lead.jsonl").write_text("\n".join(json.dumps(x) for x in (lead_rec("2026-11-05", "A1"), lead_rec("2026-11-05", "B2", "lead_v2_x"), lead_rec("2026-11-06", "C3"))) + "\n{half")
    (lead_dir / "outcomes_2026-11-05_B2.json").write_text(json.dumps({"spy_bp": -10.0, "lead": {"names": []}}))
    v = ScoutView(sdir, lead_dir=lead_dir)
    L = v.day("2026-11-05")["leads"]
    assert [x["stamp"] for x in L] == ["B2", "A1"] and [x["prompt_version"] for x in L] == ["lead_v2_x", "lead_v1"]     # an old report has no version field: it is v1
    assert L[0]["outcomes"]["spy_bp"] == -10.0 and L[1]["outcomes"] is None
    assert list(L[0]["headlines"]) == ["1"] and L[0]["headlines"]["1"]["headline"] == "Acme beats"                       # the uncited headline is not sent
    assert "SECRET-RAW-TEXT" not in json.dumps(v.payload("2026-11-05")) and "raw" not in L[0]
    assert v.day("2026-11-06")["leads"][0]["stamp"] == "C3"


def test_no_lead_folder_means_an_empty_list_not_an_error(sdir):
    assert ScoutView(sdir, lead_dir=sdir.parent / "nothing").day("2026-11-05")["leads"] == []


def test_v3_fields_reach_the_tab_rank_tiers_held_review_look_and_token_count(sdir):
    lead_dir = sdir.parent / "lead"
    lead_dir.mkdir(exist_ok=True)
    r = lead_rec("2026-11-05", "D4", "lead_v3_2026-11-07")
    r.update({"variant": "v3", "look": {"index": 2, "since": "2026-11-05T12:30:00Z"}, "holdings": ["ACME"], "tiers": {"ACME": "held"}, "unusual_names": 12, "est_input_tokens": 8094})
    r["report"]["held_review"] = [{"symbol": "ACME", "stance": "hold", "what_changed": "x", "why": "y"}]
    (lead_dir / "lead.jsonl").write_text(json.dumps(r) + "\n")
    L = ScoutView(sdir, lead_dir=lead_dir).day("2026-11-05")["leads"][0]
    assert L["look"]["index"] == 2 and L["tiers"] == {"ACME": "held"} and L["est_input_tokens"] == 8094 and L["report"]["held_review"][0]["stance"] == "hold"


def test_a_carried_pick_finds_its_headline_in_an_earlier_look_of_the_same_day(sdir):
    lead_dir = sdir.parent / "lead"
    lead_dir.mkdir(exist_ok=True)
    first = lead_rec("2026-11-05", "E1")                                                     # shows headline 1 and 2
    second = lead_rec("2026-11-05", "E2", "lead_v3_2026-11-07")
    second["shown"] = {"ACME": [{"id": "9", "created_at": "2026-11-05T14:00:00Z", "source": "benzinga", "headline": "newer"}]}      # this look did not show headline 1 again
    (lead_dir / "lead.jsonl").write_text(json.dumps(first) + "\n" + json.dumps(second) + "\n")
    L = {x["stamp"]: x for x in ScoutView(sdir, lead_dir=lead_dir).day("2026-11-05")["leads"]}
    assert L["E2"]["headlines"]["1"]["headline"] == "Acme beats"                              # found in the earlier look
