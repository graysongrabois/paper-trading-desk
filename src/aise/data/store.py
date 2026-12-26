"""Hashed, versioned snapshots on disk (R2.7, R2.8, R2.11).

A snapshot is a directory with data files plus `manifest.json` listing every
file's sha256, the vendor, parameters, filters and retrieval time. The manifest
hash is the snapshot's identity and is written to the registry.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from ..hashing import manifest_hash, sha256_file
from ..paths import INGEST_MIN_FREE_GB, RAW, require_free_disk
from ..registry import Registry


def write_parquet(df: pd.DataFrame, path: Path) -> Path:
    require_free_disk(INGEST_MIN_FREE_GB, "ingest write")
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, compression="zstd", index=False)
    return path


def finalize_snapshot(snap_dir: Path, *, name: str, vendor: str, params: dict[str, Any],
                      filters: dict[str, Any], rows: int, note: str = "",
                      registry: Optional[Registry] = None, recursive: bool = False) -> str:
    it = snap_dir.rglob("*") if recursive else snap_dir.glob("*")
    files = [p for p in it if p.is_file() and p.name != "manifest.json" and not p.name.startswith(".")]
    rel = dict(sorted((str(p.relative_to(snap_dir)), sha256_file(p)) for p in files))
    mh = manifest_hash(rel)
    manifest = {
        "name": name, "vendor": vendor, "params": params, "filters": filters, "rows": rows,
        "retrieved_at": datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "files": rel, "manifest_hash": mh, "note": note,
    }
    (snap_dir / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    if registry is not None:
        registry.add_snapshot(mh, name=name, vendor=vendor, rows=rows, files=rel, params=params, filters=filters, note=note)
    return mh


def read_manifest(snap_dir: Path) -> dict[str, Any]:
    return json.loads((snap_dir / "manifest.json").read_text())


def verify_snapshot(snap_dir: Path) -> bool:
    """Every file named in the manifest still has its recorded hash (files added later are not part of it)."""
    m = read_manifest(snap_dir)
    if not all((snap_dir / k).exists() for k in m["files"]):
        return False
    current = dict(sorted((k, sha256_file(snap_dir / k)) for k in m["files"]))
    return manifest_hash(current) == m["manifest_hash"]


def snapshot_dir(name: str) -> Path:
    return RAW / name
