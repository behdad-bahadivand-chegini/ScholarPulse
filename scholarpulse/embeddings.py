"""Embedders and the EMBED stage (with semantic story merging).

``OllamaEmbedder`` uses nomic-embed-text with its task prefixes:
``search_query: `` for interests and ``search_document: `` for items.
``HashingEmbedder`` is a dependency-free bag-of-words fallback used by the
tests, by ``eval``'s keyword-ish comparisons, and by ``once --dry-run`` when
Ollama is not reachable. Vectors from different models are never compared:
each stored vector carries its model name.
"""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import datetime
from typing import Protocol, Sequence

from scholarpulse.config import AppConfig
from scholarpulse.db import Database, iso, pack_vector, unpack_vector, utcnow
from scholarpulse.dedupe import SemanticIndex, merge_stories
from scholarpulse.ollama import OllamaClient
from scholarpulse.textutil import tokens, truncate

log = logging.getLogger(__name__)


def normalize(vec: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec))
    if n == 0:
        return [0.0] * len(vec)
    return [x / n for x in vec]


class Embedder(Protocol):
    model_name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_queries(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    def __init__(self, client: OllamaClient, model: str, batch_size: int = 32):
        self.client = client
        self.model = model
        self.model_name = f"ollama:{model}"
        self.batch_size = batch_size
        self._nomic = "nomic" in model

    def _embed(self, texts: list[str], prefix: str) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            if self._nomic:
                batch = [prefix + t for t in batch]
            out.extend(normalize(v) for v in self.client.embed(self.model, batch))
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, "search_document: ")

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, "search_query: ")


class HashingEmbedder:
    """Feature-hashed unigrams + bigrams with sub-linear TF. Deterministic."""

    def __init__(self, dim: int = 512):
        self.dim = dim
        self.model_name = f"hashing:{dim}"

    def _vec(self, text: str) -> list[float]:
        toks = tokens(text)
        feats = toks + [a + "_" + b for a, b in zip(toks, toks[1:])]
        v = [0.0] * self.dim
        counts: dict[str, int] = {}
        for f in feats:
            counts[f] = counts.get(f, 0) + 1
        for f, c in counts.items():
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            sign = 1.0 if (h >> 63) & 1 else -1.0
            v[h % self.dim] += sign * (1 + math.log(c))
        return normalize(v)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


def story_text(title: str, summary: str, limit: int) -> str:
    return truncate(f"{title}. {summary}".strip(), limit)


# -- EMBED stage --------------------------------------------------------------------

def embed_pending(db: Database, cfg: AppConfig, embedder: Embedder, now: datetime | None = None,
                  limit: int = 2000) -> dict[str, int]:
    """Embed stories that have no vector yet, merging near-duplicates.

    Stories are processed oldest first so a later duplicate is folded into the
    earlier story. Each story is handled in its own transaction: a crash leaves
    already-processed stories embedded and the rest untouched.
    """
    now = now or utcnow()
    p = cfg.pipeline
    rows = db.query(
        "SELECT * FROM stories WHERE embedded_at IS NULL ORDER BY id LIMIT ?", (limit,)
    )
    stats = {"embedded": 0, "merged": 0}
    if not rows:
        return stats
    batch = max(1, cfg.ollama.embed_batch_size)
    index = SemanticIndex.load(db, embedder.model_name, p.dedupe_window_days, now)
    for i in range(0, len(rows), batch):
        chunk = rows[i : i + batch]
        vectors = embedder.embed_documents([story_text(r["title"], r["summary"], p.embed_text_chars) for r in chunk])
        for row, vec in zip(chunk, vectors):
            # Baseline stories are old news: they are merge *targets* but are not
            # deduplicated among themselves (that would be O(n^2) on a first run).
            dup = None if row["baseline"] else index.best_match(row, vec, p.semantic_dedupe_threshold)
            with db.tx() as conn:
                if conn.execute("SELECT 1 FROM stories WHERE id=?", (row["id"],)).fetchone() is None:
                    continue
                if dup is not None:
                    merge_stories(conn, dup[0], row["id"], now)
                    stats["merged"] += 1
                    log.info("merged story %s into %s (cos %.3f)", row["id"], dup[0], dup[1])
                    continue
                conn.execute(
                    "UPDATE stories SET embedding=?, embedding_model=?, embedded_at=? WHERE id=?",
                    (pack_vector(vec), embedder.model_name, iso(now), row["id"]),
                )
                conn.execute(
                    "UPDATE story_profile SET state='embedded', updated_at=? WHERE story_id=? AND state='new'",
                    (iso(now), row["id"]),
                )
                stats["embedded"] += 1
            if row["category"] != "deadline":
                index.add(row["id"], row["arxiv_id"], vec)
    return stats


def interest_vectors(db: Database, embedder: Embedder, texts: list[str]) -> dict[str, list[float]]:
    """Embeddings for interest phrases, cached in the DB per model."""
    out: dict[str, list[float]] = {}
    missing: list[str] = []
    for t in texts:
        row = db.query_one(
            "SELECT embedding FROM interest_embeddings WHERE model=? AND text=?", (embedder.model_name, t)
        )
        if row:
            out[t] = unpack_vector(row["embedding"])  # type: ignore[assignment]
        else:
            missing.append(t)
    if missing:
        for t, v in zip(missing, embedder.embed_queries(missing)):
            db.execute(
                "INSERT OR REPLACE INTO interest_embeddings(model, text, embedding) VALUES(?,?,?)",
                (embedder.model_name, t, pack_vector(v)),
            )
            out[t] = v
    return out
