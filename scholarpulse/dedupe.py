"""Deduplication: exact keys (canonical URL, arXiv id) and semantic merging.

Every item maps to a *story*. Items with a shared key (same arXiv id ignoring
the version, or the same canonical URL) join the same story at ingest time.
Later, when a story is embedded, it is compared with stories from the last
``dedupe_window_days``; at cosine >= threshold the new story is merged into the
older one, keeping every source link and boosting its importance.
"""
from __future__ import annotations

import json
import logging
import operator
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from scholarpulse.db import Database, from_iso, iso, unpack_vector

log = logging.getLogger(__name__)

_ARXIV_NEW = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)")
_ARXIV_OLD = re.compile(r"\b([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?\b")
_ARXIV_HOSTS = ("arxiv.org", "export.arxiv.org", "huggingface.co", "alphaxiv.org")
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ref|ref_src|source|ncid|cmpid)$", re.I)


def canonical_url(url: str) -> str:
    """Normalise a URL so trivially different links compare equal."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.endswith(":443") or host.endswith(":80"):
        host = host.rsplit(":", 1)[0]
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)]
    query.sort()
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def extract_arxiv_id(*texts: str | None) -> str | None:
    """Find an arXiv identifier (without version) in URLs or text."""
    for text in texts:
        if not text:
            continue
        if "://" in text:
            parts = urlsplit(text)
            host = parts.netloc.lower().removeprefix("www.")
            if not any(host == h or host.endswith("." + h) for h in _ARXIV_HOSTS):
                continue
            path = parts.path
            if host.endswith("huggingface.co") and not path.startswith("/papers/"):
                continue
            m = _ARXIV_NEW.search(path) or _ARXIV_OLD.search(path.lstrip("/").split("/", 1)[-1])
        else:
            m = _ARXIV_NEW.search(text) or _ARXIV_OLD.search(text)
        if m:
            return m.group(1)
    return None


def item_keys(arxiv_id: str | None, url: str, guid_key: str, by_url: bool) -> list[str]:
    keys = []
    if arxiv_id:
        keys.append(f"arxiv:{arxiv_id}")
    if by_url:
        cu = canonical_url(url)
        if cu:
            keys.append(f"url:{cu}")
    keys.append(f"guid:{guid_key}")
    return keys


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine of two vectors that are already L2-normalised (a dot product)."""
    return sum(map(operator.mul, a, b))


def refresh_story_stats(conn: sqlite3.Connection, story_id: int) -> None:
    row = conn.execute(
        "SELECT COUNT(DISTINCT source_group) n, MAX(COALESCE(upvotes,0)) up, "
        "MAX(COALESCE(points,0)) pts FROM items WHERE story_id=?",
        (story_id,),
    ).fetchone()
    conn.execute(
        "UPDATE stories SET source_count=?, upvotes=?, points=? WHERE id=?",
        (max(1, row["n"] or 1), row["up"] or 0, row["pts"] or 0, story_id),
    )


def reopen_for_reevaluation(conn: sqlite3.Connection, story_id: int, now: datetime) -> int:
    """A story that gained sources gets another prefilter pass if it had been
    skipped only for being below the threshold."""
    cur = conn.execute(
        "UPDATE story_profile SET state='embedded', skip_reason=NULL, updated_at=? "
        "WHERE story_id=? AND state='skipped' AND skip_reason='below_prefilter' "
        "AND EXISTS (SELECT 1 FROM stories s WHERE s.id=story_id AND s.baseline=0 "
        "AND s.embedded_at IS NOT NULL)",
        (iso(now), story_id),
    )
    return cur.rowcount


def merge_stories(conn: sqlite3.Connection, keep_id: int, drop_id: int, now: datetime) -> None:
    """Move everything from ``drop_id`` into ``keep_id`` (inside a transaction)."""
    if keep_id == drop_id:
        return
    conn.execute("UPDATE items SET story_id=? WHERE story_id=?", (keep_id, drop_id))
    conn.execute("UPDATE OR IGNORE story_keys SET story_id=? WHERE story_id=?", (keep_id, drop_id))
    conn.execute("DELETE FROM story_keys WHERE story_id=?", (drop_id,))
    drop = conn.execute("SELECT * FROM stories WHERE id=?", (drop_id,)).fetchone()
    keep = conn.execute("SELECT * FROM stories WHERE id=?", (keep_id,)).fetchone()
    if drop is not None and keep is not None:
        if not keep["arxiv_id"] and drop["arxiv_id"]:
            conn.execute("UPDATE stories SET arxiv_id=? WHERE id=?", (drop["arxiv_id"], keep_id))
        if len(drop["summary"] or "") > len(keep["summary"] or "") and keep["embedded_at"] is None:
            conn.execute("UPDATE stories SET summary=? WHERE id=?", (drop["summary"], keep_id))
        if drop["urgent_hint"]:
            conn.execute("UPDATE stories SET urgent_hint=1 WHERE id=?", (keep_id,))
    # rows of the dropped story are still early in the pipeline; never keep two
    conn.execute("DELETE FROM story_profile WHERE story_id=?", (drop_id,))
    conn.execute("DELETE FROM stories WHERE id=?", (drop_id,))
    refresh_story_stats(conn, keep_id)
    reopen_for_reevaluation(conn, keep_id, now)


class SemanticIndex:
    """In-memory vectors of recent stories, loaded once per embedding pass.

    Pairs of stories with *different* arXiv ids are skipped before any
    arithmetic, so a new paper is only compared with non-arXiv stories (news,
    blogs), which keeps the pure-Python cost small."""

    def __init__(self, entries: list[tuple[int, str | None, list[float]]] | None = None):
        self.entries = entries or []

    @classmethod
    def load(cls, db: Database, model: str, window_days: int, now: datetime) -> "SemanticIndex":
        since = iso(now - timedelta(days=window_days))
        rows = db.query(
            "SELECT id, arxiv_id, embedding FROM stories WHERE embedding IS NOT NULL "
            "AND embedding_model=? AND category<>'deadline' AND created_at>=?",
            (model, since),
        )
        return cls([(r["id"], r["arxiv_id"], unpack_vector(r["embedding"])) for r in rows])

    def add(self, story_id: int, arxiv_id: str | None, vec: Sequence[float]) -> None:
        self.entries.append((story_id, arxiv_id, list(vec)))

    def best_match(self, story: sqlite3.Row, vec: Sequence[float], threshold: float) -> tuple[int, float] | None:
        if story["category"] == "deadline":
            return None  # reminders for one conference look alike but are distinct
        best: tuple[int, float] | None = None
        mine = story["arxiv_id"]
        for sid, arxiv_id, other in self.entries:
            if sid == story["id"] or (mine and arxiv_id and mine != arxiv_id):
                continue  # two different papers are never the same story
            if len(other) != len(vec):
                continue
            sim = cosine(vec, other)
            if sim >= threshold and (best is None or sim > best[1]):
                best = (sid, sim)
        return best


def find_semantic_duplicate(
    db: Database,
    story: sqlite3.Row,
    vector: Sequence[float],
    model: str,
    threshold: float,
    window_days: int,
    now: datetime,
) -> tuple[int, float] | None:
    """Best earlier story with cosine >= threshold (convenience wrapper)."""
    return SemanticIndex.load(db, model, window_days, now).best_match(story, vector, threshold)


def story_links(db: Database, story_id: int) -> list[dict[str, str]]:
    """One link per source group, in the order the story was seen."""
    seen: set[str] = set()
    out = []
    for r in db.story_sources(story_id):
        if r["source_group"] in seen:
            continue
        seen.add(r["source_group"])
        out.append({"source": r["source_group"], "url": r["url"]})
    return out


def dumps(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


__all__ = [
    "canonical_url",
    "extract_arxiv_id",
    "item_keys",
    "cosine",
    "merge_stories",
    "find_semantic_duplicate",
    "refresh_story_stats",
    "reopen_for_reevaluation",
    "story_links",
    "from_iso",
]
