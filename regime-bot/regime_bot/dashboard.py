"""Lokalni dashboard: http://127.0.0.1:8787/?t=<token>

Token se generira jednom i sprema u state/<mode>/dashboard_token.txt. Bez tokena
stranica i API ne rade (zaštita ako dashboard otvoriš na mreži / mobitelu).
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HTML_FILE = Path(__file__).with_name("dashboard.html")


def load_token(state_dir: Path) -> str:
    p = Path(state_dir) / "dashboard_token.txt"
    if p.exists():
        tok = p.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_urlsafe(18)
    p.write_text(tok, encoding="utf-8")
    return tok


def make_handler(engine, token: str, log: logging.Logger):
    html = HTML_FILE.read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "RegimeBot"

        def log_message(self, fmt, *args):  # tiho
            log.debug("dashboard: " + fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json")

        def _authorized(self) -> bool:
            q = parse_qs(urlparse(self.path).query)
            got = self.headers.get("X-Bot-Token") or (q.get("t") or [""])[0]
            return secrets.compare_digest(got, token)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if not self._authorized():
                return self._send(403, "Otvori točan link koji je bot ispisao u konzoli (s ?t=...).".encode(),
                                  "text/plain; charset=utf-8")
            if path == "/":
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._json(200, engine.snapshot)
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # Komande traže token u zaglavlju (stranica s drugog sitea ga ne može poslati)
            if urlparse(self.path).path != "/api/command" or not self.headers.get("X-Bot-Token"):
                return self._json(403, {"ok": False})
            if not self._authorized():
                return self._json(403, {"ok": False})
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 10_000)
                cmd = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._json(400, {"ok": False, "error": "neispravan JSON"})
            if cmd.get("type") not in ("lock", "pause", "flatten"):
                return self._json(400, {"ok": False, "error": "nepoznata komanda"})
            engine.commands.put(cmd)
            engine.wake.set()
            self._json(200, {"ok": True})

    return Handler


class Dashboard:
    def __init__(self, engine, host: str, port: int, state_dir: Path, log: logging.Logger):
        self.token = load_token(state_dir)
        self.host, self.port, self.log = host, port, log
        self.server = ThreadingHTTPServer((host, port), make_handler(engine, self.token, log))
        self.server.daemon_threads = True

    @property
    def url(self) -> str:
        shown = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{shown}:{self.port}/?t={self.token}"

    def start(self) -> None:
        threading.Thread(target=self.server.serve_forever, name="dashboard", daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
