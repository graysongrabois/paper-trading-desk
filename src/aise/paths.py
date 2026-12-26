"""Project paths and the disk-budget check (STORAGE_BUDGET.md)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "aise"
DATA = ROOT / "data"
RAW = DATA / "raw"
DERIVED = DATA / "derived"
LOGS = ROOT / "logs"
REGISTRY = ROOT / "registry"
SEALED = ROOT / "sealed"
DECLARATIONS = ROOT / "declarations"
KEYS_FILE = ROOT / "ApacaKeys" / ".env"

INGEST_MIN_FREE_GB = 1.5
LIVE_MIN_FREE_GB = 1.0


def ensure_dirs() -> None:
    for p in (RAW, DERIVED, LOGS, REGISTRY, DECLARATIONS):
        p.mkdir(parents=True, exist_ok=True)


def free_disk_gb(path: Path | str = ROOT) -> float:
    usage = shutil.disk_usage(str(path))
    return usage.free / 1e9


def dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


class DiskBudgetError(RuntimeError):
    pass


def require_free_disk(min_gb: float, what: str = "operation") -> float:
    free = free_disk_gb()
    if free < min_gb:
        raise DiskBudgetError(
            f"{what} refused: {free:.2f} GB free < {min_gb} GB required (STORAGE_BUDGET.md)"
        )
    return free
