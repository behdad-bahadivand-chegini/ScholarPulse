"""Wires the stages together: collect -> embed/dedupe -> prefilter -> judge -> publish."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from scholarpulse.collector import collect
from scholarpulse.config import AppConfig
from scholarpulse.db import Database, utcnow
from scholarpulse.embeddings import Embedder, HashingEmbedder, OllamaEmbedder, embed_pending
from scholarpulse.judge import Judge, judge_profile
from scholarpulse.ollama import OllamaClient, OllamaError
from scholarpulse.prefilter import ProfileScorer, prefilter_profile
from scholarpulse.publish import initial_picks, publish_profile
from scholarpulse.sources.http import HttpClient

log = logging.getLogger(__name__)


@dataclass
class Services:
    cfg: AppConfig
    db: Database
    http: HttpClient
    embedder: Embedder
    judge: Judge | None
    ollama: Any = None
    degraded: bool = False


@dataclass
class CycleReport:
    collect: dict[str, Any] = field(default_factory=dict)
    embed: dict[str, int] = field(default_factory=dict)
    stages: dict[str, Any] = field(default_factory=dict)
    new_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def build_services(cfg: AppConfig, db: Database, degraded: bool = False, ollama=None) -> Services:
    http = HttpClient(cfg.http, cfg.user_agent, db)
    if degraded:
        return Services(cfg, db, http, HashingEmbedder(), None, ollama, True)
    ollama = ollama or OllamaClient(cfg.ollama.base_url, cfg.ollama.timeout_seconds, cfg.ollama.keep_alive)
    embedder = OllamaEmbedder(ollama, cfg.ollama.embed_model, cfg.ollama.embed_batch_size)
    return Services(cfg, db, http, embedder, Judge(ollama, cfg), ollama, False)


def process(svc: Services, now: datetime | None = None) -> CycleReport:
    """Run every stage after collection. Each stage is resumable on its own,
    so an error in one stage (e.g. Ollama down) does not lose anything."""
    now = now or utcnow()
    cfg, db, reader = svc.cfg, svc.db, svc.cfg.reader
    rep = CycleReport()
    try:
        rep.embed = embed_pending(db, cfg, svc.embedder, now=now)
        if not db.get_meta("initial_picks_done"):
            scorer = ProfileScorer(db, cfg, reader, svc.embedder)
            rep.stages["initial"] = initial_picks(db, cfg, reader, scorer, svc.judge, now=now)
        rep.stages["prefilter"] = prefilter_profile(db, cfg, reader, svc.embedder, now=now)
        rep.stages["judge"] = judge_profile(db, cfg, reader, svc.judge, now=now,
                                            embed_model=svc.embedder.model_name)
    except (OllamaError, OSError) as exc:
        rep.errors.append(f"AI stages skipped: {exc}")
        log.warning("AI stages skipped (items wait for the next cycle): %s", exc)
    except Exception as exc:  # keep the app alive; the next cycle resumes
        rep.errors.append(f"{type(exc).__name__}: {exc}")
        log.exception("processing failed")
    try:
        rep.new_ids = publish_profile(db, cfg, reader, now=now)
    except Exception as exc:
        rep.errors.append(f"publish: {exc}")
        log.exception("publish failed")
    return rep


def run_cycle(svc: Services, now: datetime | None = None, force: bool = False,
              baseline_mode: str = "auto") -> CycleReport:
    now = now or utcnow()
    c = collect(svc.db, svc.cfg, svc.http, now=now, force=force, baseline_mode=baseline_mode)
    rep = process(svc, now=now)
    rep.collect = {
        "fetched": c.fetched,
        "failed": c.failed,
        "new_items": c.ingest.new_items,
        "new_stories": c.ingest.new_stories,
        "merged": c.ingest.merged,
    }
    log.info(
        "cycle: %d sources ok, %d failed, %d new items -> %d new stories, %d shown",
        len(c.fetched), len(c.failed), c.ingest.new_items, c.ingest.new_stories, len(rep.new_ids),
    )
    return rep
