"""Load the Alpaca PAPER credentials and enforce the paper-only guard (R17.1).

The values are never logged, printed or returned in reprs. Only the host name
and the key prefix are ever exposed, for the guard's own report.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlparse

from .paths import KEYS_FILE

PAPER_HOST = "paper-api.alpaca.markets"
DATA_HOST = "https://data.alpaca.markets"
PAPER_KEY_PREFIX = "PK"


class PaperGuardError(RuntimeError):
    pass


@dataclass
class Credentials:
    endpoint: str = field(repr=False)
    key: str = field(repr=False)
    secret: str = field(repr=False)

    def __repr__(self) -> str:  # never leak values
        return f"Credentials(host={self.host!r}, key_prefix={self.key[:2]!r})"

    __str__ = __repr__

    @property
    def host(self) -> str:
        return urlparse(self.endpoint).hostname or ""


def _parse_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        out[k.strip()] = v
    return out


def load_credentials(path: Path = KEYS_FILE) -> Credentials:
    if os.environ.get("AISE_HEADERS_INJECTED") == "1" and not path.exists():
        # cloud environment: the platform injects APCA-API-KEY-ID / APCA-API-SECRET-KEY on every request
        # to *.alpaca.markets; our own headers are placeholders. The paper-only host guard still applies.
        creds = Credentials(endpoint=os.environ.get("ENDPOINT", "https://paper-api.alpaca.markets").rstrip("/").removesuffix("/v2"),
                            key="PK-injected-by-platform", secret="injected-by-platform")
        assert_paper(creds)
        return creds
    if not path.exists():
        raise FileNotFoundError(f"credentials file not found at {path}")
    env = _parse_env(path)
    for k in ("ENDPOINT", "KEY", "SECRET"):
        if k not in env or not env[k]:
            raise PaperGuardError(f"credentials file is missing {k}")
    endpoint = env["ENDPOINT"].rstrip("/")
    if endpoint.endswith("/v2"):  # the file may hold the versioned base; paths add /v2 themselves
        endpoint = endpoint[: -len("/v2")]
    creds = Credentials(endpoint=endpoint, key=env["KEY"], secret=env["SECRET"])
    assert_paper(creds)
    return creds


def assert_paper(creds: Credentials) -> None:
    """Raise unless the endpoint host is Alpaca's paper API and the key is paper-style (R17.1)."""
    host = creds.host
    if host != PAPER_HOST:
        raise PaperGuardError(f"refusing to run: endpoint host {host!r} is not {PAPER_HOST!r} (paper only)")
    if not creds.key.startswith(PAPER_KEY_PREFIX):
        raise PaperGuardError("refusing to run: API key is not paper-style (expected prefix 'PK')")
    if not creds.endpoint.startswith("https://"):
        raise PaperGuardError("refusing to run: endpoint must use https")
