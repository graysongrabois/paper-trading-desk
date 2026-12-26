"""M9 governed learning loop (R16.8): one release cycle.

Usage:
  python scripts/release.py diagnose <run_id>                 -> diagnostics pack JSON (slow path)
  python scripts/release.py propose "<what>" "<rationale>" "<motivated_by>"   -> a change record; counts as a trial
  python scripts/release.py release <version> "<note>"        -> versioned release record with code/config hashes

Rules enforced: every proposal is a ledger entry and a trial (K accounting); a change is adopted only
through a release record; the proposer never reads the sealed sample (the gatekeeper is separate).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aise.clock import WallClock  # noqa: E402
from aise.eventlog import EventLog  # noqa: E402
from aise.hashing import code_hash, sha256_json  # noqa: E402
from aise.paths import DECLARATIONS, LOGS  # noqa: E402
from aise.registry import Registry  # noqa: E402
from aise.stats.diagnostics import pack  # noqa: E402

RELEASES = DECLARATIONS / "RELEASES.json"


def _releases() -> list:
    return json.loads(RELEASES.read_text()) if RELEASES.exists() else []


def diagnose(run_id: str):
    out = pack(run_id, LOGS)
    p = DECLARATIONS / "results" / f"diagnostics_{run_id}.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1)[:3000])
    print(f"written {p}")


def propose(what: str, rationale: str, motivated_by: str):
    if len(rationale) < 20:
        raise SystemExit("a proposal needs a one-line economic rationale (R5.13)")
    reg = Registry()
    log = EventLog("changes", WallClock(), root=LOGS)
    rec = log.write("change", {"what": what, "rationale": rationale, "motivated_by": motivated_by, "counts_as_trial": True,
                               "before_hash": code_hash(), "status": "proposed"})
    reg.ledger_add("proposer", what, slices=motivated_by, motivates=rationale, counts_as_trial=True)
    print(json.dumps({"record_id": rec["record_id"], "note": "proposal logged; it counts toward K when evaluated; validate on data not used to motivate it"}, indent=1))


def release(version: str, note: str):
    rels = _releases()
    rec = {"version": version, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "code_hash": code_hash(), "note": note,
           "declarations": {p.name: sha256_json(p.read_text()) for p in DECLARATIONS.glob("*.md")}}
    rels.append(rec)
    RELEASES.write_text(json.dumps(rels, indent=1))
    log = EventLog("changes", WallClock(), root=LOGS)
    log.write("change", {"what": f"release {version}", "motivated_by": note, "counts_as_trial": False, "after_hash": rec["code_hash"],
                         "release_version": version, "status": "released"})
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "diagnose":
        diagnose(sys.argv[2])
    elif cmd == "propose":
        propose(*sys.argv[2:5])
    elif cmd == "release":
        release(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    else:
        print(__doc__)
