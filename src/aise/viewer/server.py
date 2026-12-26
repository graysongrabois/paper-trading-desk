"""Cockpit server (COCKPIT_PLAN.md §8): one local page, its read-only data, and the operator's control channel.

    GET  /                      the cockpit page (static files from viewer/cockpit/)
    GET  /api/...               read-only JSON built from the run logs (viewer/cockpit.py). These handlers cannot write.
    POST /control/...           the ONE write path (viewer/control.py): operator commands, logged as operator events.

Bound to 127.0.0.1 only. No cross-origin header is ever sent, and the Host header must be this server's own address,
so no other web page can read the data or press a control. Run:  ./scripts/start_cockpit.sh
"""
from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..paths import LOGS
from . import cockpit
from .deskview import DeskView, default_history_factory
from .screens import Screens
from .scoutview import ScoutView, valid_day
from .trendview import TrendView

STATIC = Path(__file__).resolve().parent / "cockpit"
_RUN_OK = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_ID_OK = re.compile(r"^[A-Za-z0-9_]{1,120}$")
_SYMS_OK = re.compile(r"^[A-Za-z.,]{1,300}$")
_SYM_OK = re.compile(r"^[A-Z][A-Z.]{0,7}$")
_TO_OK = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:?\d{2})?$")
DEFAULT_PORT = 8770
PAGES = {"/command": "command.html", "/stock": "stock.html", "/rehearsal": "rehearsal.html"}      # the makeover screens (read-only pages)


def make_handler(root: Path, token: str, port_box: dict, desk: DeskView | None = None, static: Path = STATIC):
    desk = desk or DeskView(history_factory=default_history_factory)
    screens = Screens(root, desk)
    scout = ScoutView(Path(root) / "scout", lead_dir=Path(root) / "lead")
    trend = TrendView()
    if os.environ.get("AISE_SCOUT_WARM") == "1":    # off by default: on the 2 GB server the warm-up held about 1.2 GB and the box ran out of memory (2026-11-08)
        threading.Thread(target=scout.warm, name="scout-warm", daemon=True).start()     # the scoreboard reads every run log once (1.7 s each on the server)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # ---- plumbing ----
        def _send(self, code: int, body, ctype: str = "application/json", etag: str = "") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body, default=str, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store" if not etag else "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self) -> bool:
            port = port_box["port"]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _run(self, q) -> str:
            run = (q.get("run") or [""])[0]
            return run if _RUN_OK.match(run) and run not in ("console", "changes") else ""

        # ---- read-only side ----
        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, {"error": "wrong host"})
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                if u.path.startswith("/api/"):
                    return self._api(u.path, q)
                if u.path.startswith("/control/"):
                    return self._send(405, {"error": "controls accept POST only"})
                return self._static(u.path)
            except Exception as e:  # noqa: BLE001  (a half-written last line or a missing file must not kill the server)
                return self._send(503, {"error": str(e)[:200]})

        def _api(self, path: str, q) -> None:
            if path == "/api/runs":
                return self._send(200, {"runs": cockpit.runs(root), "default": cockpit.smallville.default_run(root)})
            if path == "/api/rules":
                return self._send(200, {"rules": cockpit.rules()})
            if path == "/api/help":
                return self._send(200, cockpit.help_content())
            if path == "/api/watchlist/suggest":
                from ..live.watch import suggest_watchlist

                return self._send(200, {"suggest": suggest_watchlist(12)})
            if path == "/api/watchlist/check":
                syms = (q.get("symbols") or [""])[0]
                if not _SYMS_OK.match(syms):
                    return self._send(400, {"error": "bad symbols"})
                from ..live.watch import check_watchlist      # a read-only quote lookup

                return self._send(200, {"checks": check_watchlist([s.strip().upper() for s in syms.split(",") if s.strip()][:30])})
            if path == "/api/command":                                 # makeover screens (viewer/screens.py): read-only
                return self._send(200, screens.command())
            if path == "/api/feed":
                after = (q.get("after") or ["0"])[0]
                return self._send(200, screens.feed(int(after))) if after.isdigit() and len(after) < 10 else self._send(400, {"error": "bad after"})
            if path == "/api/batches":
                return self._send(200, screens.batches())
            if path == "/api/batch":
                bid = (q.get("id") or [""])[0]
                d = screens.batch(bid) if _RUN_OK.match(bid) else None
                return self._send(200, d) if d else self._send(404, {"error": "no such batch"})
            if path == "/api/fan":
                sym = (q.get("symbol") or [""])[0]
                return self._send(200, screens.fan(sym)) if sym == "" or _SYM_OK.match(sym) else self._send(400, {"error": "bad symbol"})
            if path == "/api/stock":
                run, sym = self._run(q), (q.get("symbol") or [""])[0]
                if not run or (sym and not _SYM_OK.match(sym)):
                    return self._send(400, {"error": "bad run or symbol"})
                d = screens.stock(run, sym)
                return self._send(200, d) if d else self._send(404, {"error": "no such run or symbol"})
            if path == "/api/trend":                                 # bullish / sideways / bearish labels for the Start sheet and the Stocks picker (viewer/trendview.py)
                syms = [x for x in (q.get("symbols") or [""])[0].split(",") if x.strip()]
                return self._send(200, trend.labels(syms)) if 0 < len(syms) <= 30 else self._send(400, {"error": "symbols: 1 to 30 tickers"})
            if path == "/api/scout":                                 # the Scout tab: what it picked and why (viewer/scoutview.py), read-only
                day = (q.get("day") or [""])[0]
                return self._send(200, scout.payload(day or None)) if not day or valid_day(day) else self._send(400, {"error": "bad day"})
            if path == "/api/desk":                                  # the analyst desk: read-only (viewer/deskview.py)
                run = self._run(q)
                return self._send(200, desk.sessions(run)) if run else self._send(400, {"error": "bad run id"})
            if path == "/api/desk/session":
                sid = (q.get("id") or [""])[0]
                d = desk.session(int(sid)) if sid.isdigit() and len(sid) < 10 else None
                return self._send(200, d) if d else self._send(404, {"error": "no such session"})
            if path == "/api/history":                               # bars before the run started, from the data source (never from the run)
                sym, tf, to = ((q.get(k) or [""])[0] for k in ("symbol", "tf", "to"))
                if not (_SYM_OK.match(sym) and tf in ("5min", "daily") and _TO_OK.match(to)):
                    return self._send(400, {"error": "bad symbol, tf or to"})
                try:
                    return self._send(200, desk.bars(sym, tf, to))
                except Exception as e:  # noqa: BLE001  (no keys, no network, a bad window: the page shows the message)
                    return self._send(503, {"error": f"history unavailable: {type(e).__name__}: {str(e)[:160]}"})
            run = self._run(q)
            if path == "/api/status":
                return self._send(200, cockpit.status(run or None, root))
            if not run:
                return self._send(400, {"error": "bad run id"})
            if path == "/api/cockpit":
                d = cockpit.build(run, root)
                if d.get("error"):
                    return self._send(404, d)
                tag = '"' + d["etag"] + '"'
                if self.headers.get("If-None-Match") == tag:
                    self.send_response(304)
                    self.send_header("ETag", tag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return self._send(200, d, etag=tag)
            if path == "/api/decision":
                did = (q.get("id") or [""])[0]
                if not _ID_OK.match(did):
                    return self._send(400, {"error": "bad decision id"})
                d = cockpit.decision(run, did, root)
                return self._send(404 if d.get("error") else 200, d)
            return self._send(404, {"error": "not found"})

        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("", "/") else PAGES.get(path.rstrip("/"), path.lstrip("/"))
            f = (static / rel).resolve()
            if not f.is_relative_to(static.resolve()) or not f.is_file():
                return self._send(404, {"error": "not found"})
            data = f.read_bytes()
            if rel == "index.html":
                data = data.replace(b"__TOKEN__", token.encode())
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".js":
                ctype = "text/javascript"
            return self._send(200, data, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

        # ---- the control channel ----
        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            if not self._host_ok():
                return self._send(403, {"error": "wrong host"})
            if not u.path.startswith("/control/"):
                return self._send(405, {"error": "this address is read-only"})
            port = port_box["port"]
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return self._send(403, {"error": "wrong origin"})
            if not hmac.compare_digest(self.headers.get("X-Cockpit-Token", ""), token):
                return self._send(403, {"error": "missing or wrong control token; reload the cockpit page"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "controls need a JSON body"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be an object")
            except ValueError as e:
                return self._send(400, {"error": f"bad request body: {e}"})
            from . import control      # imported only here: nothing on the read-only side can reach it

            try:
                code, out = control.handle(u.path, body)
            except Exception as e:  # noqa: BLE001
                code, out = 500, {"error": str(e)[:300]}
            return self._send(code, out)

        def log_message(self, *a):  # quiet
            pass

    return H


def start(root: Path = LOGS, port: int = DEFAULT_PORT, desk: DeskView | None = None, static: Path = STATIC) -> tuple[ThreadingHTTPServer, int, str]:
    """Start the cockpit on 127.0.0.1:`port` (0 = any free port). Returns (server, port, control token)."""
    token = secrets.token_urlsafe(24)
    box = {"port": port}
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Path(root), token, box, desk, Path(static)))
    srv.daemon_threads = True
    box["port"] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, box["port"], token


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--open", action="store_true", help="open the page in the default browser")
    a = ap.parse_args(argv)
    srv, port, _ = start(LOGS, a.port)
    url = f"http://127.0.0.1:{port}/"
    print(f"Cockpit running at {url}  (this Mac only; Ctrl-C to stop)", flush=True)
    if a.open:
        webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
