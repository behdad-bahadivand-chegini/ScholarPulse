"""Local web page: a tiny JSON API plus one static HTML page.

Only the Python standard library is used. The server listens on 127.0.0.1 by
default, and requests whose Host header is not this machine are refused (a
defence against DNS-rebinding pages in the same browser).
"""
from __future__ import annotations

import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from scholarpulse.config import AppConfig
from scholarpulse.db import Database
from scholarpulse.publish import list_items, mark_seen

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"


def source_problems(db: Database, cfg: AppConfig) -> list[dict]:
    rows = db.query(
        "SELECT name, consecutive_failures, last_error FROM source_health WHERE consecutive_failures>0 "
        "ORDER BY consecutive_failures DESC"
    )
    return [{"name": r["name"], "failures": r["consecutive_failures"], "error": (r["last_error"] or "")[:160]}
            for r in rows]


class Api:
    """Everything the page needs, independent of HTTP (easy to test)."""

    def __init__(self, db: Database, cfg: AppConfig, worker=None):
        self.db, self.cfg, self.worker = db, cfg, worker

    def items(self) -> dict:
        items = list_items(self.db, self.cfg)
        return {"items": items, "unseen": sum(1 for i in items if not i["seen"])}

    def status(self) -> dict:
        st = self.worker.status() if self.worker else {}
        enabled = sum(1 for s in self.cfg.sources if s.enabled)
        return {
            **st,
            "timezone": self.cfg.timezone,
            "cycle_minutes": self.cfg.pipeline.cycle_minutes,
            "poll_seconds": self.cfg.ui.poll_seconds,
            "sources_enabled": enabled,
            "source_problems": source_problems(self.db, self.cfg),
            "interests": self.cfg.reader.interests,
        }

    def refresh(self) -> dict:
        started = self.worker.trigger() if self.worker else False
        return {"started": started}

    def seen(self, body: dict) -> dict:
        ids = body.get("ids")
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, int) for i in ids)):
            raise ValueError("ids must be a list of integers")
        return {"updated": mark_seen(self.db, self.cfg.reader, ids)}


def make_handler(api: Api, allowed_hosts: set[str]):
    files = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/index.html": ("index.html", "text/html; charset=utf-8"),
        "/app.js": ("app.js", "text/javascript; charset=utf-8"),
        "/style.css": ("style.css", "text/css; charset=utf-8"),
    }
    static = {path: ((STATIC / name).read_bytes(), ctype) for path, (name, ctype) in files.items()}

    class Handler(BaseHTTPRequestHandler):
        server_version = "ScholarPulse"

        def log_message(self, fmt, *args):  # route to logging instead of stderr
            log.debug("ui %s - " + fmt, self.address_string(), *args)

        # -- helpers --------------------------------------------------------------------
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in allowed_hosts

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if ctype.startswith("text/html"):
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: HTTPStatus, message: str) -> None:
            self._json({"error": message}, status)

        # -- routes -------------------------------------------------------------------------
        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "bad host")
            path = urlsplit(self.path).path
            try:
                if path in static:
                    body, ctype = static[path]
                    return self._send(200, body, ctype)
                if path == "/api/items":
                    return self._json(api.items())
                if path == "/api/status":
                    return self._json(api.status())
            except Exception as exc:
                log.exception("ui GET %s failed", path)
                return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
            return self._error(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "bad host")
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc.lower() not in allowed_hosts:
                return self._error(HTTPStatus.FORBIDDEN, "bad origin")
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send JSON")
            length = min(int(self.headers.get("Content-Length") or 0), 100_000)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as exc:
                return self._error(HTTPStatus.BAD_REQUEST, str(exc))
            path = urlsplit(self.path).path
            try:
                if path == "/api/refresh":
                    return self._json(api.refresh())
                if path == "/api/seen":
                    return self._json(api.seen(body))
            except ValueError as exc:
                return self._error(HTTPStatus.BAD_REQUEST, str(exc))
            except Exception as exc:
                log.exception("ui POST %s failed", path)
                return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
            return self._error(HTTPStatus.NOT_FOUND, "not found")

    return Handler


def allowed_hosts_for(host: str, port: int) -> set[str]:
    names = {"localhost", "127.0.0.1", "[::1]", host.lower()}
    return {f"{n}:{port}" for n in names}


class WebServer:
    def __init__(self, cfg: AppConfig, api: Api, port: int | None = None):
        port = cfg.ui.port if port is None else port
        self.httpd = ThreadingHTTPServer((cfg.ui.host, port), make_handler(api, set()))
        self.port = self.httpd.server_address[1]
        # build the handler again now that the real port (port 0 in tests) is known
        self.httpd.RequestHandlerClass = make_handler(api, allowed_hosts_for(cfg.ui.host, self.port))
        self.httpd.daemon_threads = True
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="web", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
