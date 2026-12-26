"""Cockpit data layer (viewer/cockpit.py): candles come from the log, money matches the Smallville numbers, and the
entry at bar k never depends on anything after bar k (so the page can show any moment without leaking the future). No network."""
import json
import math
from datetime import timedelta

import pandas as pd
import pytest

from aise.engine.rules import declared_family
from aise.live.rehearsal import group_bars, run_rehearsal
from aise.viewer import cockpit, smallville


def synth(day, syms=("AAPL", "MSFT")):
    out = {s: [] for s in syms}
    for d in (day - timedelta(days=1), day):
        o = pd.Timestamp(d).tz_localize("America/New_York").replace(hour=9, minute=30).tz_convert("UTC")
        for i in range(78):
            for s in syms:
                p = (100.0 if s == "AAPL" else 200.0) + (5.0 if (s == "AAPL" and 25 <= i < 40 and d == day) else 0.0) + (3.0 if (s == "MSFT" and 50 <= i < 60 and d == day) else 0.0)
                out[s].append({"t": (o + pd.Timedelta(minutes=5 * i)).isoformat().replace("+00:00", "Z"), "o": p - .05, "h": p + .1, "l": p - .1, "c": p, "v": 1000 + i})
    return out


@pytest.fixture(scope="module")
def reh(tmp_path_factory):
    root = tmp_path_factory.mktemp("cockpit")
    day = pd.Timestamp("2026-11-05")
    return root, run_rehearsal(group_bars(synth(day)), ["AAPL", "MSFT"], day=day, delay_s=0, root=root, run_id="rehearsal_cockpit")


def test_decisions_log_the_bar_and_the_cockpit_draws_exactly_that(reh):
    root, run_id = reh
    recs = [json.loads(x) for x in (root / run_id / "events.jsonl").read_text().splitlines()]
    dec = [r for r in recs if r["record_type"] == "decision"]
    assert dec and all(set(r["payload"]["context"]["bar"]) == {"o", "h", "l", "v"} for r in dec)
    b = cockpit.build(run_id, root)
    assert b["has_ohlc"] and b["n_bars"] == len({r["payload"]["bar_time"] for r in dec}) and b["clock"]["et"][0] == "09:30"
    A = b["symbols"]["AAPL"]
    for k in (0, 10, 30):
        assert (A["o"][k], A["h"][k], A["l"][k], A["v"][k]) == (A["c"][k] - .05, A["c"][k] + .1, A["c"][k] - .1, 1000 + k)
    assert b["clock"]["ts"] == sorted(set(b["clock"]["ts"]))          # strictly increasing: the chart needs it
    json.dumps(b, allow_nan=False)                                    # no NaN or infinity can reach the page


def test_money_and_positions_match_the_log(reh):
    root, run_id = reh
    b, d = cockpit.build(run_id, root), smallville.snapshot(run_id, root)
    P = b["portfolio"]
    assert b["trades"] and len(b["trades"]) == d["money"]["trades"] == P["trades"][-1]
    assert abs(P["realized"][-1] - d["money"]["realized_net_usd"]) < 1e-9 and abs(P["costs"][-1] - d["money"]["costs_usd"]) < 1e-9
    assert abs(P["realized"][-1] - sum(t["net_usd"] for t in b["trades"])) < 1e-9
    for k in range(b["n_bars"]):
        assert abs(P["net"][k] - (P["realized"][k] + P["open"][k])) < 1e-9
        assert P["held"][k] == sum(A["pos"][k] for A in b["symbols"].values())
        for A in b["symbols"].values():
            if A["pos"][k]:
                assert A["entry"][k] is not None and A["be"][k] > A["entry"][k] and abs(A["total"][k] - (A["real"][k] + A["open"][k])) < 1e-9
            else:
                assert A["entry"][k] is None and A["open"][k] is None
    buys = [m for m in b["markers"] if m["kind"] == "buy"]
    assert buys and all(b["symbols"][m["symbol"]]["pos"][m["k"]] == 1 for m in buys)
    for t in b["trades"]:
        assert t["entry_k"] is not None and t["entry_k"] <= t["exit_k"]
    kinds = {m["kind"] for m in b["markers"]}
    assert {"buy", "sell", "blocked", "late", "halt"} <= kinds       # the three planted problems are all on the timeline


def test_nothing_at_bar_k_depends_on_what_came_later(reh, tmp_path):
    """Cut the log just before bar k+1's first decision: every array must equal the first k+1 entries of the full run."""
    root, run_id = reh
    full = cockpit.build(run_id, root)
    lines = (root / run_id / "events.jsonl").read_text().splitlines()
    for K in (0, 7, 26, 41, full["n_bars"] - 2):
        seen, cut = [], len(lines)
        for i, line in enumerate(lines):
            r = json.loads(line)
            if r["record_type"] == "decision" and r["payload"]["bar_time"] not in seen:
                seen.append(r["payload"]["bar_time"])
                if len(seen) == K + 2:
                    cut = i
                    break
        d = tmp_path / f"k{K}" / run_id
        d.mkdir(parents=True)
        (d / "events.jsonl").write_text("\n".join(lines[:cut]) + "\n")
        part = cockpit.build(run_id, tmp_path / f"k{K}")
        assert part["n_bars"] == K + 1 and part["log"]["chain_ok"]
        for s, A in part["symbols"].items():
            F = full["symbols"][s]
            for key in ("o", "h", "l", "c", "v", "action", "reason", "yes", "met", "pos", "entry", "be", "open", "real", "total", "chg", "text"):
                assert A[key] == F[key][:K + 1], (K, s, key)
            for key in A["ov"]:
                assert A["ov"][key] == F["ov"][key][:K + 1]
            for key in A["pane"]:
                assert A["pane"][key] == F["pane"][key][:K + 1]
            for key in A["cond"]:
                assert A["cond"][key] == {x: v[:K + 1] for x, v in F["cond"][key].items()}
        for key, arr in part["portfolio"].items():
            assert arr == full["portfolio"][key][:K + 1], (K, key)
        assert part["trades"] == [t for t in full["trades"] if t["exit_k"] <= K]
        assert part["markers"] == [m for m in full["markers"] if m["k"] <= K]


def test_decision_chain_has_checks_order_and_result(reh):
    root, run_id = reh
    b = cockpit.build(run_id, root)
    t = b["trades"][0]
    c = cockpit.decision(run_id, t["entry_decision_id"], root)
    assert c["action"] == "BUY" and c["trade_role"] == "entry" and c["k"] == t["entry_k"] and c["bar"]["o"] is not None
    assert c["checks"] and c["checks"][0]["passed"] and c["checks"][0]["subs"] and all(x["phrase"] for x in c["checks"][0]["subs"])
    assert c["orders"] and c["orders"][0]["side"] == "BUY" and c["orders"][0]["cost_usd"] > 0 and len(c["hash"]) == 16
    blocked = next(m for m in b["markers"] if m["kind"] == "blocked")
    cb = cockpit.decision(run_id, blocked["id"], root)
    assert any(not x["passed"] for x in cb["checks"]) and not cb["orders"]
    assert cockpit.decision(run_id, "decision_nope", root)["error"]


def test_every_declared_rule_has_something_to_draw():
    f = {"close": 100.0, "n_bars": 300, "vol1_prev60": 0.002}
    for w in (5, 10, 20, 50, 100, 200):
        f[f"sma_{w}"] = 100.0 + w / 100
    for w in (10, 20, 50, 100):
        f[f"hh_prev_{w}"], f[f"ll_prev_{w // 2}"] = 101.0, 99.0
    for L in (1, 5, 20, 60, 120):
        f[f"ret_{L}"] = -0.01
    for r in declared_family():
        spec = cockpit.rule_spec(r.rule_id, r.params)
        assert spec["conditions"] and all(c["short"] for c in spec["conditions"]) and spec["text"] and (spec["lines"] or spec["pane"]), r.rule_id
        a = cockpit.analyse(spec["family"], r.params, f, 0)
        assert set(a["cond"]) == {c["key"] for c in spec["conditions"]} and all(v[2] is not None for v in a["cond"].values()), r.rule_id
        if spec["pane"]:
            assert all(a["pane"].get(s["key"]) is not None for s in spec["pane"]["series"]), r.rule_id


def test_model_brains_show_confidence_against_threshold_and_never_a_price_forecast():
    one = cockpit.analyse("ml", {"model": "gbt"}, {"close": 50.0, "ml_probability": 0.61, "ml_threshold": 0.58, "ml_inputs": {"close_vwap": 0.01}}, 1)
    assert one["yes"] and one["pane"] == {"p": 61.0, "thr": 58.0} and one["cond"]["model"] == (61.0, 58.0, True) and abs(one["ov"]["vwap"] - 50 / 1.01) < 1e-3
    f = {"close": 50.0, "ens_gbt": {"probability": 0.5, "threshold": 0.49, "agrees": True}, "ens_rf": {"probability": 0.44, "threshold": 0.47, "agrees": False},
         "ens_cost_bp": 1.5, "ens_max_cost_bp": 3.0, "ens_cost_ok": True, "ens_entry_now": False}
    both = cockpit.analyse("ens", {"hold": 12}, f, 0)
    assert not both["yes"] and [both["cond"][k][2] for k in ("gbt", "rf", "cost")] == [True, False, True] and both["pane"]["cost_ok"] == 1
    spec = cockpit.rule_spec("ens_h12_q05", {"hold": 12, "quantile": "q05"})
    assert [c["key"] for c in spec["conditions"]] == ["gbt", "rf", "cost"] and len(spec["pane"]["series"]) == 4 and not spec["lines"] and spec["hold_bars"] == 12
    missing = cockpit.analyse("ml", {"model": "rf"}, {"close": 50.0, "ml_probability": float("nan"), "ml_threshold": None}, 0)
    assert missing["pane"] == {"p": None, "thr": None} and not missing["yes"] and not math.isnan(50.0)


def test_how_close_meter_is_full_only_when_the_condition_is_met(reh):
    n = cockpit.near
    assert n(48.0, 49.0, False, "%", ">=") == 98.0 and n(49.5, 49.0, True, "%", ">=") == 100.0
    assert n(60.0, 49.0, False, "%", ">=") == 99.0                    # not met never reads full, whatever the numbers say
    assert n(4.5, 3.0, False, "bp", "<=") == 66.7 and n(2.0, 3.0, True, "bp", "<=") == 100.0
    assert n(99.8, 100.0, False, "$", ">") == 80.0 and n(98.0, 100.0, False, "$", ">") == 0.0
    assert n(-10.0, -20.0, False, "bp", "<") == 50.0 and n(5.0, -20.0, False, "bp", "<") == 0.0
    assert n(None, 49.0, None, "%", ">=") is None
    root, run_id = reh
    b = cockpit.build(run_id, root)
    assert all(c.get("short") for c in b["rule"]["conditions"])
    for A in b["symbols"].values():
        for c in A["cond"].values():
            for k in range(b["n_bars"]):
                assert (c["near"][k] == 100.0) == (c["met"][k] is True) or c["met"][k] is None


def test_runs_list_status_and_rules_are_readable(reh):
    root, run_id = reh
    assert [r["run_id"] for r in cockpit.runs(root)] == [run_id] and cockpit.runs(root)[0]["rule"] == "ma_5_20"
    st = cockpit.status(run_id, root)
    assert st["console"]["status"] and "alive" in st["runner"] and st["limits"]["max_gross_exposure"] > 0 and st["live"]["now_text"]
    rules = cockpit.rules()
    ids = {r["id"] for r in rules}
    assert "ma_5_20" in ids and len([r for r in rules if r["group"] == "Simple rules"]) == 29 and all(r["text"] for r in rules)
