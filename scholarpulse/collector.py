"""COLLECT stage: fetch due sources, store new items, track source health."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from scholarpulse.config import AppConfig, SourceConfig
from scholarpulse.db import Database, from_iso, iso, utcnow
from scholarpulse.dedupe import item_keys, refresh_story_stats, reopen_for_reevaluation
from scholarpulse.sources import RawItem, Source, build_source
from scholarpulse.sources.http import HttpClient

log = logging.getLogger(__name__)


@dataclass
class IngestStats:
    seen: int = 0
    new_items: int = 0
    new_stories: int = 0
    merged: int = 0


@dataclass
class CollectReport:
    fetched: dict[str, int] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    ingest: IngestStats = field(default_factory=IngestStats)


def _keys_for(item: RawItem) -> list[str]:
    return item_keys(item.arxiv_id, item.url, item.guid, item.dedupe_by_url)


def _find_story(conn: sqlite3.Connection, keys: list[str]) -> int | None:
    for key in keys:
        row = conn.execute("SELECT story_id FROM story_keys WHERE key=?", (key,)).fetchone()
        if row:
            return row["story_id"]
    return None


def ingest_items(
    db: Database,
    cfg: AppConfig,
    items: list[RawItem],
    baseline: bool,
    now: datetime | None = None,
) -> IngestStats:
    """Store items, attaching each to a story. Idempotent: re-ingesting the
    same items changes nothing except refreshed popularity counters."""
    now = now or utcnow()
    stats = IngestStats()
    for item in items:
        with db.tx() as conn:
            existing = conn.execute(
                "SELECT id, story_id FROM items WHERE source=? AND guid=?", (item.source, item.guid)
            ).fetchone()
            if existing:
                stats.seen += 1
                if item.upvotes is not None or item.points is not None:
                    conn.execute(
                        "UPDATE items SET upvotes=COALESCE(?, upvotes), points=COALESCE(?, points) WHERE id=?",
                        (item.upvotes, item.points, existing["id"]),
                    )
                    refresh_story_stats(conn, existing["story_id"])
                continue
            keys = _keys_for(item)
            story_id = _find_story(conn, keys)
            created = story_id is None
            if created:
                cur = conn.execute(
                    "INSERT INTO stories(title, summary, url, category, arxiv_id, created_at, "
                    "published_at, urgent_hint, baseline) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        item.title,
                        item.summary,
                        item.url,
                        item.category,
                        item.arxiv_id,
                        iso(now),
                        iso(item.published_at),
                        int(item.urgent_hint),
                        int(baseline),
                    ),
                )
                story_id = cur.lastrowid
                for p in cfg.profiles:
                    if item.category in p.categories:
                        conn.execute(
                            "INSERT OR IGNORE INTO story_profile(story_id, profile, state, updated_at) "
                            "VALUES(?,?,'new',?)",
                            (story_id, p.name, iso(now)),
                        )
                stats.new_stories += 1
            else:
                stats.merged += 1
                story = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
                # Prefer the richest text while the story has not been embedded yet.
                if story["embedded_at"] is None and len(item.summary) > len(story["summary"] or ""):
                    conn.execute("UPDATE stories SET summary=? WHERE id=?", (item.summary, story_id))
                if item.arxiv_id and not story["arxiv_id"]:
                    conn.execute("UPDATE stories SET arxiv_id=? WHERE id=?", (item.arxiv_id, story_id))
            conn.execute(
                "INSERT INTO items(source, source_group, guid, story_id, title, summary, url, "
                "canonical_url, arxiv_id, authors, published_at, fetched_at, category, upvotes, "
                "points, extra, baseline) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item.source,
                    item.source_group,
                    item.guid,
                    story_id,
                    item.title,
                    item.summary,
                    item.url,
                    next((k[4:] for k in keys if k.startswith("url:")), None),
                    item.arxiv_id,
                    item.authors,
                    iso(item.published_at),
                    iso(now),
                    item.category,
                    item.upvotes,
                    item.points,
                    json.dumps(item.extra, ensure_ascii=False, default=str),
                    int(baseline),
                ),
            )
            for key in keys:
                conn.execute("INSERT OR IGNORE INTO story_keys(key, story_id) VALUES(?,?)", (key, story_id))
            if not created:
                refresh_story_stats(conn, story_id)
                reopen_for_reevaluation(conn, story_id, now)
            stats.new_items += 1
    return stats


# -- source health -------------------------------------------------------------

def health_row(db: Database, name: str) -> sqlite3.Row | None:
    return db.query_one("SELECT * FROM source_health WHERE name=?", (name,))


def record_success(db: Database, name: str, status: int | None, n_items: int, now: datetime) -> None:
    db.execute(
        "INSERT INTO source_health(name, last_attempt, last_success, consecutive_failures, "
        "last_error, last_status, items_last, ever_succeeded) VALUES(?,?,?,0,NULL,?,?,1) "
        "ON CONFLICT(name) DO UPDATE SET last_attempt=excluded.last_attempt, "
        "last_success=excluded.last_success, consecutive_failures=0, last_error=NULL, "
        "last_status=excluded.last_status, items_last=excluded.items_last, ever_succeeded=1",
        (name, iso(now), iso(now), status, n_items),
    )


def record_failure(db: Database, name: str, error: str, status: int | None, now: datetime) -> None:
    db.execute(
        "INSERT INTO source_health(name, last_attempt, consecutive_failures, last_error, last_status) "
        "VALUES(?,?,1,?,?) ON CONFLICT(name) DO UPDATE SET last_attempt=excluded.last_attempt, "
        "consecutive_failures=source_health.consecutive_failures+1, last_error=excluded.last_error, "
        "last_status=excluded.last_status",
        (name, iso(now), error[:500], status),
    )


def backoff_factor(cfg: AppConfig, failures: int) -> int:
    n = cfg.pipeline.source_failure_threshold
    if failures < n:
        return 1
    return min(2 ** (failures - n + 1), cfg.pipeline.source_max_backoff_factor)


def is_due(db: Database, cfg: AppConfig, src: SourceConfig, now: datetime) -> tuple[bool, str]:
    if not src.enabled:
        return False, "disabled"
    if src.fallback_for:
        primary = cfg.source(src.fallback_for)
        ph = health_row(db, primary.name)
        if primary.enabled and (ph is None or ph["consecutive_failures"] == 0):
            return False, f"fallback for healthy {primary.name}"
    h = health_row(db, src.name)
    if h is None or not h["last_attempt"]:
        return True, "never fetched"
    last = from_iso(h["last_attempt"])
    wait = timedelta(minutes=src.interval_minutes) * backoff_factor(cfg, h["consecutive_failures"])
    if now >= last + wait:
        return True, "due"
    return False, f"next at {iso(last + wait)}"


def fetch_and_ingest(
    db: Database,
    cfg: AppConfig,
    http: HttpClient,
    src_cfg: SourceConfig,
    now: datetime,
    baseline_mode: str = "auto",
    source: Source | None = None,
) -> tuple[int, IngestStats]:
    """Fetch one source and store its items. Raises on fetch/parse failure
    (after recording it in source_health)."""
    source = source or build_source(src_cfg)
    try:
        outcome = source.fetch(http, now)
    except Exception as exc:
        status = getattr(exc, "status", None)
        record_failure(db, src_cfg.name, f"{type(exc).__name__}: {exc}", status, now)
        raise
    h = health_row(db, src_cfg.name)
    first_time = h is None or not h["ever_succeeded"]
    # A source seen for the first time is a baseline: its backlog is old news.
    # Deadline reminders are time-based, so they are never baselined.
    if baseline_mode == "none":
        baseline = False
    else:
        baseline = (baseline_mode == "all" or first_time) and src_cfg.category != "deadline"
    stats = ingest_items(db, cfg, outcome.items, baseline=baseline, now=now)
    for res in outcome.results:
        http.save_validators(res)
    record_success(db, src_cfg.name, outcome.status, len(outcome.items), now)
    return len(outcome.items), stats


def collect(
    db: Database,
    cfg: AppConfig,
    http: HttpClient,
    now: datetime | None = None,
    force: bool = False,
    baseline_mode: str = "auto",
    only: list[str] | None = None,
) -> CollectReport:
    now = now or utcnow()
    report = CollectReport()
    for src in cfg.sources:
        if only and src.name not in only:
            continue
        due, why = is_due(db, cfg, src, now)
        if not src.enabled or (not due and not (force and not src.fallback_for)):
            report.skipped.append(f"{src.name}: {why}")
            continue
        try:
            n, stats = fetch_and_ingest(db, cfg, http, src, now, baseline_mode=baseline_mode)
        except Exception as exc:  # one source failing never stops the cycle
            log.warning("source %s failed: %s", src.name, exc)
            report.failed[src.name] = str(exc)
            continue
        report.fetched[src.name] = n
        for k in ("seen", "new_items", "new_stories", "merged"):
            setattr(report.ingest, k, getattr(report.ingest, k) + getattr(stats, k))
        log.info("source %s: %d items (%d new, %d merged)", src.name, n, stats.new_items, stats.merged)
    return report
