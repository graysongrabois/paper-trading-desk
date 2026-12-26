"""The run-reading layer (viewer/smallville.py, now used by the cockpit) and the rehearsal (no network).
The Smallville page and its local feed were retired on 2026-11-05; the cockpit server is tested in test_cockpit_server.py."""
import json
from datetime import timedelta

import pandas as pd
import pytest

from aise.live.rehearsal import group_bars, run_rehearsal
from aise.viewer import narrate, smallville


def synth(day, syms=("AAPL", "MSFT")):
    out = {s: [] for s in syms}
    for d in (day - timedelta(days=1), day):
        o = pd.Timestamp(d).tz_localize("America/New_York").replace(hour=9, minute=30).tz_convert("UTC")
        for i in range(78):
            for s in syms:
                # AAPL steps up twice on the rehearsal day. The first trigger (bar 25) meets the planted stale quote and is skipped; since the
                # Issue A fix (2026-11-07) a skipped entry is never retried, so the second trigger (bar 50) is the trade the test sees.
                p = (100.0 if s == "AAPL" else 200.0) + (5.0 if (s == "AAPL" and (25 <= i < 40 or 50 <= i < 65) and d == day) else 0.0)
                out[s].append({"t": (o + pd.Timedelta(minutes=5 * i)).isoformat().replace("+00:00", "Z"), "o": p, "h": p + .1, "l": p - .1, "c": p})
    return out


@pytest.fixture(scope="module")
def reh(tmp_path_factory):
    root = tmp_path_factory.mktemp("reh")
    day = pd.Timestamp("2026-11-05")
    run_id = run_rehearsal(group_bars(synth(day)), ["AAPL", "MSFT"], day=day, delay_s=0, root=root, run_id="rehearsal_test")
    return root, run_id


def test_rehearsal_log_shows_trades_checks_and_every_planted_problem(reh):
    root, run_id = reh
    d = smallville.snapshot(run_id, root)
    assert d["kind"] == "rehearsal" and "NOT live" in d["mode"] and d["log"]["chain_ok"]
    kinds = {e["kind"] for e in d["events"]}
    assert {"decision", "check", "order", "reconcile", "bar", "status", "problem"} <= kinds
    texts = " | ".join(e["text"] for e in d["events"])
    assert "BUY signal" in texts and "SELL" in texts and "pretend" in texts
    assert any(e["kind"] == "check" and not e["passed"] and "quote was" in e["text"] for e in d["events"])       # stale quote skipped
    assert any("arrived late" in e["text"] for e in d["events"]) and any("too late to act" in e["text"] or e["kind"] == "bar" and e["sev"] == "warn" for e in d["events"])
    assert any(e["kind"] == "reconcile" and not e["ok"] for e in d["events"]) and d["halted"]                   # phantom position halts
    t = d["totals"]
    assert t["soft"] >= 1 and t["critical"] >= 1 and t["reconcile_bad"] >= 1 and t["orders"] >= 2
    assert "Nothing here is live" in d["live"]["now_text"] or d["halted"]


def test_clean_rehearsal_has_no_problems(tmp_path):
    day = pd.Timestamp("2026-11-05")
    rid = run_rehearsal(group_bars(synth(day)), ["AAPL", "MSFT"], day=day, delay_s=0, problems=False, root=tmp_path, run_id="rehearsal_clean")
    d = smallville.snapshot(rid, tmp_path)
    assert d["totals"]["checks_failed"] == 0 and d["totals"]["reconcile_bad"] == 0 and not d["halted"] and d["totals"]["orders"] >= 2


def test_incremental_after_returns_only_new_events(reh):
    root, run_id = reh
    full = smallville.snapshot(run_id, root)
    part = smallville.snapshot(run_id, root, after=full["total_events"] - 3)
    assert [e["n"] for e in part["events"]] == [full["total_events"] - 2, full["total_events"] - 1]


def test_tampered_log_is_shown_as_broken_chain(reh, tmp_path):
    root, run_id = reh
    (tmp_path / run_id).mkdir()
    lines = (root / run_id / "events.jsonl").read_text().splitlines()
    rec = json.loads(lines[5]); rec["payload"]["x"] = 1; lines[5] = json.dumps(rec)
    (tmp_path / run_id / "events.jsonl").write_text("\n".join(lines) + "\n")
    assert smallville.snapshot(run_id, tmp_path)["log"]["chain_ok"] is False


def test_plain_english_for_every_guard_check_name():
    from aise.live import guard
    import inspect

    names = set(__import__("re").findall(r'c\("([a-z_]+)"', inspect.getsource(guard)))
    assert len(names) > 15
    for n in names:
        assert narrate.check_phrase({"name": n}) != "", n   # never raises, always returns something readable
    txt, sev, failed = narrate.check_text({"stage": "pre_trade", "symbol": "AAPL", "side": "BUY", "checks": [{"name": "quote_fresh", "ok": False, "severity": "soft", "age_s": 97.0}]})
    assert "97 s old" in txt and sev == "warn" and failed == ["quote_fresh"]


def test_default_run_prefers_the_alive_runner(tmp_path, monkeypatch):
    for n in ("sandbox_dry_a", "sandbox_dry_b", "replay_x"):
        (tmp_path / n).mkdir(); (tmp_path / n / "events.jsonl").write_text("")
    import aise.live.console as C
    monkeypatch.setattr(C, "read_heartbeat", lambda *a, **k: {"alive": True, "run_id": "sandbox_dry_a"})
    assert smallville.default_run(tmp_path) == "sandbox_dry_a"
    monkeypatch.setattr(C, "read_heartbeat", lambda *a, **k: {"alive": False})
    assert smallville.default_run(tmp_path) == "sandbox_dry_b"


def test_money_trades_and_costs_are_computed_from_the_log(reh):
    root, run_id = reh
    d = smallville.snapshot(run_id, root)
    trades = [e for e in d["events"] if e["kind"] == "trade"]
    assert trades and d["money"]["trades"] == len(trades)
    for t in trades:
        assert abs(t["net_usd"] - (t["gross_usd"] - t["cost_usd"])) < 1e-9 and t["cost_usd"] > 0 and t["why"]
        assert abs(t["net_pct"] - t["net_usd"] / (t["entry_px"] * t["qty"]) * 100) < 1e-9
    assert abs(d["money"]["realized_net_usd"] - sum(t["net_usd"] for t in trades)) < 1e-9
    orders = [e for e in d["events"] if e["kind"] == "order" and e["dry"] and e["status"] == "not_sent"]
    assert all(o["cost_est"] and o["cost_usd"] > 0 for o in orders if o["px"])     # dry runs charge the measured spread, labelled as an estimate


def test_no_raw_program_text_on_screen(reh):
    root, run_id = reh
    for e in smallville.snapshot(run_id, root)["events"]:
        assert "{" not in e["text"] and "integrity_violation" not in e["text"] and "breaker:" not in e["text"], e["text"]
    assert "integrity guard" in narrate.breaker_text({"name": "integrity_violation"})
    assert narrate.why_text("breaker:integrity_violation").startswith("the integrity guard")


def test_halt_is_reported_once_and_friendly_names_are_readable(reh):
    root, run_id = reh
    d = smallville.snapshot(run_id, root)
    assert d["halted"] and d["halted"].startswith("the integrity guard")
    assert "HALTED" in d["live"]["now_text"] and "HALTED" not in d["live"]["now_text_nohalt"]
    assert smallville.friendly("sandbox_dry_20261105T152019Z", root).startswith("Dry run · Thu Nov 5")
    assert run_id not in smallville.friendly(run_id, root)


def test_runner_dead_while_console_running_raises_an_alert(monkeypatch):
    from aise.viewer import smallville as sv

    d = {"kind": "dry", "log": {"chain_ok": True}, "halted": None, "last_bar_at": None}
    live = {"runner": {"alive": False}, "console": {"status": "RUNNING"}, "market": {"open": True}}
    monkeypatch.setattr(sv, "default_run_name", lambda: "sandbox_dry_x")
    assert any("STOPPED" in a for a in sv.alerts_for("sandbox_dry_x", d, live))
    live["runner"]["alive"] = True
    assert not sv.alerts_for("sandbox_dry_x", d, live)
    assert any("BROKEN" in a for a in sv.alerts_for("x", {**d, "log": {"chain_ok": False}}, live))


def test_suggested_watchlist_has_badges():
    from aise.live.watch import suggest_watchlist

    s = suggest_watchlist(5)
    assert s and all(r["badge"] in ("Well known", "Some history", "New to us") and r["why"] for r in s)


def test_help_guide_explains_every_guard_check_and_matches_its_severity():
    import inspect
    import re

    from aise.live import guard

    src = inspect.getsource(guard)
    found = dict(re.findall(r'c\("([a-z_]+)",\s*[^\n]*?,\s*(CRITICAL|SOFT)', src))
    names = set(re.findall(r'c\("([a-z_]+)"', src))
    missing = names - set(narrate.CHECK_HELP)
    assert not missing, f"help guide is missing: {missing}"
    for n, sev in found.items():
        assert narrate.CHECK_HELP[n][3] == sev.lower(), (n, sev)


def test_run_history_export_is_complete_idempotent_and_comparable(reh, tmp_path):
    import json

    from aise.runexport import export_run

    root, run_id = reh
    p = export_run(run_id, root=root, out_dir=tmp_path)
    doc = json.loads(p.read_text())
    for k in ("document", "run", "summary", "learned", "decisions", "checks", "orders", "trades", "mistakes_and_problems", "audit", "integrity", "raw_records"):
        assert k in doc
    assert doc["raw_records"]["omitted"] and doc["integrity"]["records"] == doc["raw_records"]["records"] and doc["run"]["git"]["commit"] is not None
    full = json.loads(export_run(run_id, root=root, out_dir=tmp_path / "full", include_raw=True).read_text())
    assert len(full["raw_records"]) == full["integrity"]["records"]
    assert doc["learned"]["safety_layer"]["blocked_by_check"].get("quote_fresh") and len(doc["decisions"]) == doc["summary"]["totals"]["decisions"]
    export_run(run_id, root=root, out_dir=tmp_path)                       # re-export replaces its line, never duplicates it
    rows = [json.loads(l) for l in (tmp_path / "index.jsonl").read_text().splitlines()]
    assert [r["run_id"] for r in rows] == [run_id]
    for k in ("git_commit", "code_hash", "decisions", "checks_failed", "blocked_by_check", "decision_lag_median_s", "pretend_net_usd", "audit", "problems", "uncommitted_files"):
        assert k in rows[0]
