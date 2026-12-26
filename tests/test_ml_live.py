"""Stage 6: ML rules in the live path: volume reaches the engine, the auditor recomputes ML decisions, planted ML mistakes are caught."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from ml_synth import SCHED, make_panel, train_into  # noqa: E402

from aise.clock import SimClock  # noqa: E402
from aise.engine.event_engine import EventEngine, ReplayFeed  # noqa: E402
from aise.eventlog import EventLog, read_log  # noqa: E402
from aise.live.runner import bar_tuple, finalized_groups  # noqa: E402
from aise.ml import rules_ml  # noqa: E402
from aise.viewer import narrate  # noqa: E402


def test_bar_tuple_and_finalized_groups_carry_volume():
    r = {"t": "2026-11-04T15:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 1234}
    assert bar_tuple(r) == (1.0, 2.0, 0.5, 1.5, 1234.0)
    assert bar_tuple({k: v for k, v in r.items() if k != "v"}) == (1.0, 2.0, 0.5, 1.5)
    g = finalized_groups({"AAPL": [r]}, datetime(2026, 11, 4, 16, 0, tzinfo=timezone.utc), {})
    assert list(g.values())[0]["AAPL"][4] == 1234.0


def test_narration_for_ml_decision():
    p = {"symbol": "AAPL", "action": "BUY", "reason_code": "SIGNAL", "rule_id": "ml_gbt_q05",
         "features": {"close": 100.0, "ml_probability": 0.61, "ml_threshold": 0.58}}
    text, sev = narrate.decision_text(p)
    assert "61% chance" in text and "needs 58%" in text and sev == "ok"
    p["features"] = {"close": 100.0}
    assert "no opinion" in narrate.decision_text(p)[0]
    assert "boosted-trees" in narrate.describe_rule("ml_gbt_q05", {"model": "gbt", "quantile": "q05", "hold": 12})


@pytest.fixture(scope="module")
def ml_run(tmp_path_factory):
    d = tmp_path_factory.mktemp("ml_live")
    panel = make_panel(True)
    train_into(d, panel, names=("gbt",))
    rule = rules_ml.ml_family(d, SCHED)[1]      # ml_gbt_q05
    sub = {s: df[(df["date"] >= "2020-12-21") & (df["date"] <= "2021-01-12")].reset_index(drop=True) for s, df in list(panel.items())[:2]}
    clock = SimClock(datetime(2020, 1, 1, tzinfo=timezone.utc))
    root = d / "logs"
    log = EventLog("ml_test_run", clock, root=root, fsync=False)
    log.write("run", {"mode": "sandbox", "track": "sandbox", "tag": "SANDBOX", "declaration_hash": "", "config": {"rule": rule.rule_id, "qty": 1.0, "dry_run": True}})
    eng = EventEngine(rule, track="5min", schedule=SCHED, clock=clock, log=log)
    eng.run_replay(ReplayFeed(sub))
    log.close()
    return d, rule, sub, log.path


def test_decisions_carry_model_inputs_probability_threshold_and_hash(ml_run):
    d, rule, sub, path = ml_run
    recs = [r for r in read_log(path) if r["record_type"] == "decision"]
    assert recs
    f = [r["payload"]["features"] for r in recs if r["payload"]["features"].get("ml_threshold") is not None]
    assert f, "no decision in the model's test period"
    x = f[-1]
    assert len(x["ml_inputs"]) == 18 and len(x["ml_model_sha256"]) == 64 and x["ml_probability"] is not None
    from aise.hashing import sha256_file
    assert x["ml_model_sha256"] == sha256_file(d / x["ml_model_file"])


def test_event_engine_signal_uses_volume(ml_run):
    d, rule, sub, path = ml_run
    df = sub["S0"]
    with pytest.raises(ValueError):
        rule.signal(df.o.values, df.h.values, df.l.values, df.c.values)   # no volume -> refuses


# ---------------------------------------------------------------- auditor on an ML run (dry run through the real pipeline) ----------------------
import copy  # noqa: E402
import json  # noqa: E402

from aise import auditor  # noqa: E402
from aise.auditor import audit_run  # noqa: E402
from aise.live.rehearsal import run_rehearsal  # noqa: E402
from test_auditor import rewrite  # noqa: E402

DAY = pd.Timestamp("2021-01-11")
ET = "America/New_York"


def _session_fn(day):
    base = pd.Timestamp(day).tz_localize(ET)
    return base.replace(hour=9, minute=30).tz_convert("UTC"), base.replace(hour=16).tz_convert("UTC")


@pytest.fixture(scope="module")
def ml_audit_run(tmp_path_factory):
    d = tmp_path_factory.mktemp("ml_audit")
    panel = make_panel(True)
    train_into(d, panel, names=("gbt",))
    rule = rules_ml.ml_family(d, SCHED)[1]                     # ml_gbt_q05
    syms = ["S0", "S1", "S2"]
    sub = {s: panel[s][(panel[s]["date"] >= "2020-12-01") & (panel[s]["date"] <= "2021-01-12")].reset_index(drop=True) for s in syms}
    groups, raw = {}, {}
    for s, df in sub.items():
        raw[s] = [{"t": t.isoformat().replace("+00:00", "Z"), "o": o, "h": h, "l": l, "c": c, "v": v} for t, o, h, l, c, v in zip(df.t, df.o, df.h, df.l, df.c, df.v)]
        for t, o, h, l, c, v in zip(df.t, df.o, df.h, df.l, df.c, df.v):
            groups.setdefault(pd.Timestamp(t), {})[s] = (o, h, l, c, v)
    root = d / "logs"
    run_id = run_rehearsal(groups, syms, day=DAY, delay_s=0, problems=False, audit=False, root=root, run_id="rehearsal_ml_test", rule_obj=rule)
    return d, root, run_id, raw


def _bars_fn(raw):
    def fn(symbols, start, end):
        return {s: [r for r in raw[s] if pd.Timestamp(start) <= pd.Timestamp(r["t"]) <= pd.Timestamp(end)] for s in symbols}
    return fn


def _audit(monkeypatch, d, root, run_id, raw, run_root=None):
    monkeypatch.setattr(rules_ml, "MODELS_DIR", d)
    return audit_run(run_id, root=run_root or root, bars_fn=_bars_fn(raw), session_fn=_session_fn, use_broker=False,
                     registry_db=d / "none.sqlite", now=_session_fn(DAY)[1] + pd.Timedelta(hours=1), write=False)


def _high(res):
    return [f for f in res["findings"] if f["severity"] in ("critical", "high")]


def test_clean_ml_run_audits_clean_and_decisions_are_recomputed(ml_audit_run, monkeypatch):
    d, root, run_id, raw = ml_audit_run
    res = _audit(monkeypatch, d, root, run_id, raw)
    assert not _high(res), _high(res)
    assert res["checks"]["decision_signal_matches_recompute"]["tested"] > 100
    assert res["checks"]["decision_signal_matches_recompute"]["failed"] == 0
    assert res["checks"]["ml_model_hash_matches_file"]["tested"] > 100
    assert res["checks"]["ml_buy_probability_at_or_above_threshold"]["tested"] >= 1, "the run must contain at least one ML BUY"


def _plant(ml_audit_run, tmp_path, mutate):
    d, root, run_id, raw = ml_audit_run
    recs = [json.loads(l) for l in (root / run_id / "events.jsonl").read_text().splitlines()]
    mutate(recs)
    (tmp_path / run_id).mkdir()
    rewrite(tmp_path / run_id / "events.jsonl", recs)
    return tmp_path


def _first_buy_decision(recs):
    for r in recs:
        if r["record_type"] == "decision" and r["payload"]["action"] == "BUY":
            return r["payload"]
    raise AssertionError("no BUY in the run")


def test_planted_mistake_ml_wrong_model_file_hash_is_caught(ml_audit_run, tmp_path, monkeypatch):
    def mutate(recs):
        _first_buy_decision(recs)["features"]["ml_model_sha256"] = "0" * 64
    root = _plant(ml_audit_run, tmp_path, mutate)
    d, _, run_id, raw = ml_audit_run
    res = _audit(monkeypatch, d, root, run_id, raw, run_root=root)
    assert [f for f in res["findings"] if f["check"] == "ml_model_hash_matches_file" and f["severity"] == "critical"]
    assert res["verdict"] == "FAIL"


def test_planted_mistake_ml_buy_with_probability_below_threshold_is_caught(ml_audit_run, tmp_path, monkeypatch):
    def mutate(recs):
        p = _first_buy_decision(recs)
        p["features"]["ml_probability"] = p["features"]["ml_threshold"] - 0.2
    root = _plant(ml_audit_run, tmp_path, mutate)
    d, _, run_id, raw = ml_audit_run
    res = _audit(monkeypatch, d, root, run_id, raw, run_root=root)
    assert [f for f in res["findings"] if f["check"] == "ml_buy_probability_at_or_above_threshold" and f["severity"] == "critical"]
    assert res["verdict"] == "FAIL"
