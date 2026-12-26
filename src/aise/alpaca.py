"""Thin Alpaca REST client: data (bars, quotes, calendar, assets) and paper trading.

Rate-limited to the documented 200 requests a minute. Credentials are read
from the file and never logged. Every trading call re-asserts the paper guard.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

import requests

from .secrets import DATA_HOST, Credentials, assert_paper, load_credentials
from .datafeed import feed as data_feed

RATE_LIMIT_PER_MIN = 200


class AlpacaError(RuntimeError):
    pass


class _RateLimiter:
    """Process-wide limiter shared by every client (thread-safe), so parallel workers stay under the cap."""

    def __init__(self, per_minute: int = RATE_LIMIT_PER_MIN):
        self.min_interval = 60.0 / per_minute
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.min_interval
        delay = slot - time.monotonic()
        if delay > 0:
            time.sleep(delay)


_SHARED_LIMITER = _RateLimiter(int(os.environ.get("AISE_RATE_PER_MIN", "190")))


class Alpaca:
    def __init__(self, creds: Optional[Credentials] = None, timeout: float = 30.0):
        self.creds = creds or load_credentials()
        assert_paper(self.creds)
        self.timeout = timeout
        self._rl = _SHARED_LIMITER
        self.s = requests.Session()
        self.s.headers.update({
            "APCA-API-KEY-ID": self.creds.key,
            "APCA-API-SECRET-KEY": self.creds.secret,
            "Accept": "application/json",
        })
        self.requests_made = 0

    # ----- low level -----
    def _get(self, url: str, params: Optional[dict[str, Any]] = None, retries: int = 8) -> Any:
        for attempt in range(retries):
            self._rl.wait()
            self.requests_made += 1
            r = self.s.get(url, params=params, timeout=self.timeout)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60.0, 3.0 * 2 ** attempt))  # several processes may share the 200/min cap
                continue
            if r.status_code >= 400:
                raise AlpacaError(f"GET {url.split('?')[0]} -> {r.status_code}: {r.text[:300]}")
            return r.json()
        raise AlpacaError(f"GET {url} failed after {retries} retries (last status {r.status_code})")

    def _trading(self, method: str, path: str, json: Optional[dict[str, Any]] = None, params: Optional[dict[str, Any]] = None) -> Any:
        assert_paper(self.creds)
        self._rl.wait()
        self.requests_made += 1
        r = self.s.request(method, f"{self.creds.endpoint}{path}", json=json, params=params, timeout=self.timeout)
        if r.status_code >= 400:
            raise AlpacaError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        if r.text.strip() == "":
            return None
        return r.json()

    # ----- data: paged helpers -----
    def _paged(self, url: str, params: dict[str, Any], key: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
        token = None
        while True:
            p = dict(params)
            if token:
                p["page_token"] = token
            js = self._get(url, p)
            data = js.get(key) or {}
            if isinstance(data, dict):
                for sym, rows in data.items():
                    yield sym, rows
            else:
                yield params.get("symbols", ""), data
            token = js.get("next_page_token")
            if not token:
                break

    def bars(self, symbols: list[str], timeframe: str, start: str, end: str, *, feed: str = "sip",
             adjustment: str = "raw", limit: int = 10000) -> dict[str, list[dict[str, Any]]]:
        """Historical bars, vendor start-of-bar stamps, all hours (filtered later)."""
        out: dict[str, list[dict[str, Any]]] = {}
        params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end,
                  "feed": feed, "adjustment": adjustment, "limit": limit, "sort": "asc"}
        for sym, rows in self._paged(f"{DATA_HOST}/v2/stocks/bars", params, "bars"):
            out.setdefault(sym, []).extend(rows)
        return out

    def quotes(self, symbol: str, start: str, end: str, *, feed: str = "sip", limit: int = 10000,
               max_pages: int = 5) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        params = {"start": start, "end": end, "feed": feed, "limit": limit, "sort": "asc"}
        pages = 0
        token = None
        while True:
            p = dict(params)
            if token:
                p["page_token"] = token
            js = self._get(f"{DATA_HOST}/v2/stocks/{symbol}/quotes", p)
            out.extend(js.get("quotes") or [])
            token = js.get("next_page_token")
            pages += 1
            if not token or pages >= max_pages:
                break
        return out

    def latest_quotes(self, symbols: list[str], feed: Optional[str] = None) -> dict[str, dict[str, Any]]:
        js = self._get(f"{DATA_HOST}/v2/stocks/quotes/latest", {"symbols": ",".join(symbols), "feed": feed or data_feed()})
        return js.get("quotes") or {}

    def latest_bars(self, symbols: list[str], feed: Optional[str] = None) -> dict[str, dict[str, Any]]:
        js = self._get(f"{DATA_HOST}/v2/stocks/bars/latest", {"symbols": ",".join(symbols), "feed": feed or data_feed()})
        return js.get("bars") or {}

    def calendar(self, start: str, end: str) -> list[dict[str, Any]]:
        return self._trading("GET", "/v2/calendar", params={"start": start, "end": end})

    def clock(self) -> dict[str, Any]:
        return self._trading("GET", "/v2/clock")

    def assets(self, status: Optional[str] = None, asset_class: str = "us_equity") -> list[dict[str, Any]]:
        params = {"asset_class": asset_class}
        if status:
            params["status"] = status
        return self._trading("GET", "/v2/assets", params=params)

    # ----- trading (paper only; guard re-asserted in _trading) -----
    def account(self) -> dict[str, Any]:
        return self._trading("GET", "/v2/account")

    def positions(self) -> list[dict[str, Any]]:
        return self._trading("GET", "/v2/positions") or []

    def orders(self, status: str = "open", limit: int = 500, after: Optional[str] = None) -> list[dict[str, Any]]:
        params = {"status": status, "limit": limit, "direction": "asc"}
        if after:
            params["after"] = after
        return self._trading("GET", "/v2/orders", params=params) or []

    def get_order(self, order_id: str) -> dict[str, Any]:
        return self._trading("GET", f"/v2/orders/{order_id}")

    def submit_order(self, order: dict[str, Any]) -> dict[str, Any]:
        return self._trading("POST", "/v2/orders", json=order)

    def cancel_order(self, order_id: str) -> None:
        self._trading("DELETE", f"/v2/orders/{order_id}")

    def cancel_all_orders(self) -> Any:
        return self._trading("DELETE", "/v2/orders")

    def close_position(self, symbol: str) -> Any:
        return self._trading("DELETE", f"/v2/positions/{symbol}")

    def close_all_positions(self) -> Any:
        return self._trading("DELETE", "/v2/positions", params={"cancel_orders": "true"})


def utc_now_iso() -> str:
    """Only for request parameters (what to download), never for decisions (R15.6)."""
    return datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")
