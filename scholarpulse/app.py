"""Background worker: runs a collect/process cycle every few minutes."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from scholarpulse.db import from_iso, iso, utcnow
from scholarpulse.ollama import OllamaError, model_present
from scholarpulse.pipeline import Services, run_cycle

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, svc: Services):
        self.svc = svc
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state = {
            "busy": False,
            "last_cycle": None,
            "next_cycle": None,
            "last_new": 0,
            "errors": [],
            "ai": "unknown",
        }

    # -- control ------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def trigger(self) -> bool:
        """Ask for a cycle now. False if one is already running."""
        with self._lock:
            if self._state["busy"]:
                return False
        self._wake.set()
        return True

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    # -- loop -------------------------------------------------------------------------------
    def check_ai(self) -> str:
        client = self.svc.ollama
        if client is None:
            return "off"
        try:
            models = client.list_models()
        except OllamaError:
            return "unreachable"
        o = self.svc.cfg.ollama
        missing = [m for m in (o.llm_model, o.embed_model) if not model_present(m, models)]
        return "ok" if not missing else "missing " + ", ".join(missing)

    def run_once(self, now: datetime | None = None) -> None:
        with self._lock:
            self._state["busy"] = True
        ai = self.check_ai()
        errors: list[str] = []
        new = 0
        try:
            rep = run_cycle(self.svc, now=now)
            errors = rep.errors
            new = len(rep.new_ids)
        except Exception as exc:  # never kill the worker
            log.exception("cycle failed")
            errors = [f"{type(exc).__name__}: {exc}"]
        finished = now or utcnow()
        with self._lock:
            self._state.update(
                busy=False,
                last_cycle=iso(finished),
                next_cycle=iso(finished + timedelta(minutes=self.svc.cfg.pipeline.cycle_minutes)),
                last_new=new,
                errors=errors,
                ai=ai,
            )

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self.run_once()
            nxt = from_iso(self.status()["next_cycle"]) or utcnow()
            wait = max(1.0, (nxt - utcnow()).total_seconds())
            self._wake.wait(wait)  # a "Check now" click wakes it early
