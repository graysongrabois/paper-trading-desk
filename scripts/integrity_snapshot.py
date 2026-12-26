"""Record the test-suite status for the integrity dashboard (V8)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
r = subprocess.run([sys.executable, "-m", "pytest", "tests/", "-p", "no:warnings"], cwd=ROOT, capture_output=True, text=True)
tail = next((l for l in reversed(r.stdout.splitlines()) if "passed" in l or "failed" in l), "")
passed = int(m.group(1)) if (m := re.search(r"(\d+) passed", tail)) else 0
failed = int(m.group(1)) if (m := re.search(r"(\d+) failed", tail)) else 0
seeded = subprocess.run([sys.executable, "-m", "pytest", "tests/test_m3_engine.py", "-p", "no:warnings", "-k", "seeded_bug"], cwd=ROOT, capture_output=True, text=True).stdout
st = next((l for l in reversed(seeded.splitlines()) if "passed" in l or "failed" in l), "")
sc = int(m.group(1)) if (m := re.search(r"(\d+) passed", st)) else 0
sf = int(m.group(1)) if (m := re.search(r"(\d+) failed", st)) else 0
aud = subprocess.run([sys.executable, "-m", "pytest", "tests/test_auditor.py", "-p", "no:warnings", "-k", "planted_mistake"], cwd=ROOT, capture_output=True, text=True).stdout
at = next((l for l in reversed(aud.splitlines()) if "passed" in l or "failed" in l), "")
ac = int(m.group(1)) if (m := re.search(r"(\d+) passed", at)) else 0
af = int(m.group(1)) if (m := re.search(r"(\d+) failed", at)) else 0
out = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "passed": passed, "failed": failed, "summary": tail,
       "seeded_caught": sc, "seeded_total": sc + sf,
       "auditor_caught": ac, "auditor_total": ac + af}   # independent auditor: planted order/decision/broker mistakes it flags
p = ROOT / "declarations" / "results" / "integrity.json"
p.parent.mkdir(exist_ok=True)
p.write_text(json.dumps(out, indent=1))
print(json.dumps(out))
