"""Startup health check (Ollama and models) and the `check --sources` table."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from scholarpulse.config import AppConfig
from scholarpulse.db import Database, utcnow
from scholarpulse.ollama import OllamaClient, OllamaError, model_present
from scholarpulse.sources import build_source
from scholarpulse.sources.http import HttpClient, RobotsBlocked


@dataclass
class HealthResult:
    ollama_ok: bool = False
    models_ok: bool = False
    problems: list[str] | None = None

    @property
    def ok(self) -> bool:
        return self.ollama_ok and self.models_ok


def health_check(cfg: AppConfig, out: Callable[[str], None] = print, ollama=None) -> HealthResult:
    res = HealthResult(problems=[])
    o = cfg.ollama
    client = ollama or OllamaClient(o.base_url, timeout=15)
    try:
        models = client.list_models()
        res.ollama_ok = True
        out(f"[ OK ] Ollama reachable at {o.base_url} ({len(models)} models)")
        missing = [m for m in (o.llm_model, o.embed_model) if not model_present(m, models)]
        if missing:
            for m in missing:
                out(f"[FAIL] model {m} is not pulled. Run:  ollama pull {m}")
                res.problems.append(f"missing model {m}")
        else:
            res.models_ok = True
            out(f"[ OK ] models present: {o.llm_model}, {o.embed_model}")
    except OllamaError as exc:
        out(f"[FAIL] Ollama not reachable at {o.base_url}: {exc}")
        out("       Start the Ollama app (or run `ollama serve`), then: "
            f"ollama pull {o.llm_model}  and  ollama pull {o.embed_model}")
        res.problems.append("ollama unreachable")

    enabled = [s for s in cfg.sources if s.enabled]
    out(f"[INFO] {len(enabled)} of {len(cfg.sources)} sources enabled, {len(cfg.reader.interests)} interests, "
        f"time zone {cfg.timezone}")
    return res


@dataclass
class SourceCheck:
    name: str
    ok: bool
    status: str
    items: int
    latency_ms: int
    robots: str
    error: str = ""


def check_sources(cfg: AppConfig, db: Database, http: HttpClient | None = None,
                  now: datetime | None = None, include_disabled: bool = False,
                  progress: Callable[[str], None] | None = None) -> list[SourceCheck]:
    """Fetch each source once (no conditional GET, nothing stored)."""
    now = now or utcnow()
    http = http or HttpClient(cfg.http, cfg.user_agent, db)
    results = []
    for s in cfg.sources:
        if not s.enabled and not include_disabled:
            continue
        if progress:
            progress(f"checking {s.name} ...")
        src = build_source(s)
        start = time.perf_counter()
        robots = ""
        try:
            robots = http.check_robots(s.url.replace("{file}", (s.options.get("files") or ["x"])[0])).detail
            outcome = src.fetch(http, now, quick=True)
            results.append(SourceCheck(s.name, True, str(outcome.status or ""), len(outcome.items),
                                       int((time.perf_counter() - start) * 1000), outcome.robots or robots))
        except RobotsBlocked as exc:
            results.append(SourceCheck(s.name, False, "-", 0, int((time.perf_counter() - start) * 1000),
                                       "DISALLOWED", str(exc)))
        except Exception as exc:
            status = getattr(exc, "status", None)
            results.append(SourceCheck(s.name, False, str(status or "-"), 0,
                                       int((time.perf_counter() - start) * 1000), robots or "?",
                                       f"{type(exc).__name__}: {exc}"[:120]))
    return results


def format_source_table(rows: list[SourceCheck]) -> str:
    headers = ["SOURCE", "RESULT", "HTTP", "ITEMS", "LATENCY", "ROBOTS.TXT", "ERROR"]
    data = [[r.name, "OK" if r.ok else "FAIL", r.status, str(r.items), f"{r.latency_ms} ms", r.robots, r.error]
            for r in rows]
    widths = [max(len(h), *(len(d[i]) for d in data)) if data else len(h) for i, h in enumerate(headers)]
    widths[-1] = min(widths[-1], 60)

    def line(cells):
        return "  ".join(c[: widths[i]].ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    out = [line(headers), line(["-" * w for w in widths])]
    out += [line(d) for d in data]
    ok = sum(r.ok for r in rows)
    out.append("")
    out.append(f"{ok}/{len(rows)} sources OK. Disable failing ones in config.yaml (enabled: false).")
    return "\n".join(out)
