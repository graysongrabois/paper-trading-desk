"""Content hashes: canonical JSON, files, directory trees, the code tree."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .paths import SRC


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default, ensure_ascii=False)


def _default(o: Any):
    # numpy / pandas scalars and timestamps
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if hasattr(o, "item"):
        return o.item()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, bytes):
        return o.hex()
    raise TypeError(f"not JSON serializable: {type(o)}")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_text(s: str) -> str:
    return sha256_bytes(s.encode("utf-8"))


def sha256_json(obj: Any) -> str:
    return sha256_text(canonical_json(obj))


def sha256_file(path: Path | str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha256_files(paths: Iterable[Path]) -> dict[str, str]:
    """Map of relative path -> sha256, sorted by path."""
    out = {}
    for p in sorted(paths, key=lambda x: str(x)):
        out[str(p)] = sha256_file(p)
    return out


def manifest_hash(file_hashes: dict[str, str]) -> str:
    """One hash over a {path: sha256} map (order-independent)."""
    return sha256_json(dict(sorted(file_hashes.items())))


def code_hash(root: Path = SRC) -> str:
    """sha256 over every .py file under src/aise (path + content)."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        rel = str(p.relative_to(root))
        h.update(rel.encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()
