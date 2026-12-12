"""PREFILTER stage: a cheap relevance score per story.

    score = max cosine(story, interest_i)
          + popularity boosts (HF upvotes, HN points, number of source groups)

Stories above the threshold are ranked and the best
``max_candidates_per_cycle`` go on to the LLM judge.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from scholarpulse.config import AppConfig, ReaderConfig
from scholarpulse.db import Database, from_iso, iso, pack_vector, unpack_vector, utcnow
from scholarpulse.dedupe import cosine
from scholarpulse.embeddings import Embedder, interest_vectors, story_text

log = logging.getLogger(__name__)

MAX_UPVOTE_BOOST = 0.04
MAX_POINTS_BOOST = 0.04
PER_EXTRA_SOURCE_BOOST = 0.03
MAX_SOURCE_BOOST = 0.06


@dataclass
class Relevance:
    score: float
    interest_sim: float
    matched_interest: str
    popularity: float


def popularity_boost(upvotes: int, points: int, source_count: int) -> float:
    b = 0.0
    if upvotes and upvotes > 0:
        b += min(MAX_UPVOTE_BOOST, 0.015 * math.log10(1 + upvotes))
    if points and points > 0:
        b += min(MAX_POINTS_BOOST, 0.02 * math.log10(1 + points / 100))
    if source_count and source_count > 1:
        b += min(MAX_SOURCE_BOOST, PER_EXTRA_SOURCE_BOOST * (source_count - 1))
    return b


def score_story(
    vec: list[float],
    interests: dict[str, list[float]],
    upvotes: int,
    points: int,
    source_count: int,
) -> Relevance:
    best_text, best = "", 0.0
    for text, iv in interests.items():
        s = cosine(vec, iv)
        if s > best or not best_text:
            best_text, best = text, s
    pop = popularity_boost(upvotes, points, source_count)
    return Relevance(best + pop, best, best_text, pop)


def effective_threshold(cfg: AppConfig, reader: ReaderConfig, model: str | None = None) -> float:
    if model and model.startswith("hashing:"):
        return cfg.pipeline.hashing_prefilter_threshold
    return cfg.prefilter_threshold(reader)


def story_vector(db: Database, cfg: AppConfig, embedder: Embedder, story: sqlite3.Row) -> list[float]:
    """The story's vector for the current embedding model (re-embedded if the
    model was changed in the config since it was stored)."""
    if story["embedding"] is not None and story["embedding_model"] == embedder.model_name:
        return unpack_vector(story["embedding"])  # type: ignore[return-value]
    vec = embedder.embed_documents([story_text(story["title"], story["summary"], cfg.pipeline.embed_text_chars)])[0]
    db.execute(
        "UPDATE stories SET embedding=?, embedding_model=? WHERE id=?",
        (pack_vector(vec), embedder.model_name, story["id"]),
    )
    return vec


class ProfileScorer:
    """Scores arbitrary stories for the reader (used by prefilter, first run, eval)."""

    def __init__(self, db: Database, cfg: AppConfig, reader: ReaderConfig, embedder: Embedder):
        self.db, self.cfg, self.reader, self.embedder = db, cfg, reader, embedder
        self.interests = interest_vectors(db, embedder, reader.interests)
        self.threshold = effective_threshold(cfg, reader, embedder.model_name)

    def score(self, story: sqlite3.Row) -> Relevance:
        vec = story_vector(self.db, self.cfg, self.embedder, story)
        return score_story(vec, self.interests, story["upvotes"], story["points"], story["source_count"])


def prefilter_profile(
    db: Database, cfg: AppConfig, reader: ReaderConfig, embedder: Embedder, now: datetime | None = None
) -> dict[str, int]:
    now = now or utcnow()
    p = cfg.pipeline
    stats = {"candidates": 0, "below": 0, "baseline": 0, "over_cap": 0, "waiting": 0}
    rows = db.query(
        "SELECT s.*, sp.state FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
        "WHERE sp.profile=? AND sp.state='embedded' ORDER BY s.id",
        (reader.name,),
    )
    if not rows:
        return stats
    scorer = ProfileScorer(db, cfg, reader, embedder)
    scored: list[tuple[float, sqlite3.Row, Relevance]] = []
    with db.tx() as conn:
        for row in rows:
            if row["baseline"]:
                db.set_state(conn, row["id"], reader.name, "skipped", now, skip_reason="baseline")
                stats["baseline"] += 1
                continue
            rel = scorer.score(row)
            if rel.score < scorer.threshold:
                db.set_state(conn, row["id"], reader.name, "skipped", now, skip_reason="below_prefilter",
                             prefilter_score=round(rel.score, 4), matched_interest=rel.matched_interest)
                stats["below"] += 1
            else:
                scored.append((rel.score, row, rel))
        scored.sort(key=lambda t: t[0], reverse=True)
        max_age = timedelta(hours=p.candidate_max_age_hours)
        for rank, (score, row, rel) in enumerate(scored):
            fields = dict(prefilter_score=round(score, 4), matched_interest=rel.matched_interest)
            if rank < p.max_candidates_per_cycle:
                db.set_state(conn, row["id"], reader.name, "prefiltered", now, **fields)
                stats["candidates"] += 1
            elif now - (from_iso(row["created_at"]) or now) > max_age:
                db.set_state(conn, row["id"], reader.name, "skipped", now, skip_reason="over_cap", **fields)
                stats["over_cap"] += 1
            else:
                # stays 'embedded' and competes again next cycle
                conn.execute(
                    "UPDATE story_profile SET prefilter_score=?, matched_interest=?, updated_at=? "
                    "WHERE story_id=? AND profile=?",
                    (round(score, 4), rel.matched_interest, iso(now), row["id"], reader.name),
                )
                stats["waiting"] += 1
    return stats
