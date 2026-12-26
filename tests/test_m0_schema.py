"""M0: event schema, hash chain, append-only registry, paper guard, clock scan, declarations."""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aise import paths
from aise.clock import SimClock, UTC
from aise.eventlog import EventLog, read_log, verify_chain
from aise.hashing import sha256_file
from aise.registry import Registry
from aise.schema import SchemaError, make_record, verify_record
from aise.secrets import Credentials, PaperGuardError, assert_paper

T0 = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)


def test_record_requires_payload_keys():
    with pytest.raises(SchemaError):
        make_record("decision", {"symbol": "AAPL"}, run_id="r", event_time=T0, available_at=T0, committed_at=T0)


def test_record_rejects_commit_before_available():
    with pytest.raises(SchemaError):
        make_record("decision", {"symbol": "AAPL", "bar_time": "x", "signal": 1, "action": "BUY", "reason_code": "SIGNAL"},
                    run_id="r", event_time=T0, available_at=T0 + timedelta(seconds=1), committed_at=T0)


def test_record_hash_roundtrip():
    rec = make_record("health", {"stage": "test"}, run_id="r", event_time=T0, available_at=T0, committed_at=T0)
    assert verify_record(rec)
    rec["payload"]["stage"] = "tampered"
    assert not verify_record(rec)


def test_eventlog_chain_and_tamper_detection(tmp_path):
    clock = SimClock(T0)
    log = EventLog("run1", clock, root=tmp_path, code_hash_value="abc", fsync=False)
    for i in range(5):
        clock.advance_to(T0 + timedelta(minutes=i))
        log.write("health", {"stage": f"s{i}"})
    log.close()
    assert verify_chain(log.path) == 5
    # resume appends with a continuing chain
    log2 = EventLog("run1", SimClock(T0 + timedelta(hours=1)), root=tmp_path, code_hash_value="abc", fsync=False)
    log2.write("health", {"stage": "after-restart"})
    log2.close()
    assert verify_chain(log.path) == 6
    # tamper with line 3
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["payload"]["stage"] = "evil"
    lines[2] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError):
        verify_chain(log.path)


def test_registry_is_append_only(tmp_path):
    reg = Registry(root=tmp_path)
    reg.add_run("r1", mode="test", track="daily", tag="TEST", code_hash="c", config={"a": 1})
    with pytest.raises(sqlite3.IntegrityError):
        reg.con.execute("UPDATE runs SET tag='x' WHERE run_id='r1'")
    with pytest.raises(sqlite3.IntegrityError):
        reg.con.execute("DELETE FROM runs WHERE run_id='r1'")
    reg.close()


def test_registry_trial_budget(tmp_path):
    reg = Registry(root=tmp_path)
    reg.add_run("r1", mode="test", track="daily", tag="TEST", code_hash="c", config={})
    common = dict(run_id="r1", family="f", params={}, track="daily", cost_multiplier=1.0, delay_bars=0,
                  criterion="sharpe", rationale="x", tag="exploratory", window_start="a", window_end="b", status="ok")
    for i in range(3):
        reg.add_trial(f"t{i}", rule_id=f"rule{i}", k_max=3, **common)
    with pytest.raises(RuntimeError):
        reg.add_trial("t4", rule_id="rule4", k_max=3, **common)
    assert reg.count_trials("daily") == 3
    reg.close()


def test_declaration_freeze_detects_change(tmp_path):
    reg = Registry(root=tmp_path)
    f = tmp_path / "decl.md"
    f.write_text("frozen")
    h = reg.declare("decl", f)
    assert h == sha256_file(f)
    assert reg.declare("decl", f) == h
    f.write_text("edited after the fact")
    with pytest.raises(RuntimeError):
        reg.declare("decl", f)
    reg.close()


def test_paper_guard_refuses_wrong_host_without_network():
    bad = Credentials(endpoint="https://api.alpaca.markets", key="PKXXXX", secret="s")
    with pytest.raises(PaperGuardError):
        assert_paper(bad)
    bad2 = Credentials(endpoint="https://paper-api.alpaca.markets", key="AKXXXX", secret="s")
    with pytest.raises(PaperGuardError):
        assert_paper(bad2)
    ok = Credentials(endpoint="https://paper-api.alpaca.markets", key="PKXXXX", secret="s")
    assert_paper(ok)
    assert "s" not in repr(ok).split("key_prefix")[0] or "secret" not in repr(ok)
    assert "PKXXXX" not in repr(ok)


def test_simclock_never_goes_backwards():
    c = SimClock(T0)
    c.advance_to(T0 + timedelta(seconds=1))
    with pytest.raises(ValueError):
        c.advance_to(T0)


WALL_CLOCK = re.compile(r"datetime\.now\(|datetime\.utcnow\(|time\.time\(|Timestamp\.now\(|Timestamp\.utcnow\(|date\.today\(|perf_counter\(")


def test_no_wall_clock_in_engine_modules():
    """R15.6: decision/cost/accounting/breaker code reads only the simulation clock."""
    offenders = []
    for sub in ("engine", "costs"):
        d = paths.SRC / sub
        if not d.exists():
            continue
        for p in d.rglob("*.py"):
            src = p.read_text()
            for i, line in enumerate(src.splitlines(), 1):
                if WALL_CLOCK.search(line) and "# wallclock-ok" not in line:
                    offenders.append(f"{p.relative_to(paths.ROOT)}:{i}: {line.strip()}")
    assert not offenders, "wall-clock calls in engine code:\n" + "\n".join(offenders)


def test_declarations_exist():
    for name in ("ARCHITECTURE.md", "EVENT_SCHEMA.md", "STORAGE_BUDGET.md", "EXPERIMENT_01.md"):
        assert (paths.DECLARATIONS / name).exists()
