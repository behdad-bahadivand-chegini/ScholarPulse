"""PUBLISH stage and the data behind the web page.

Judged items with ``score >= reader.min_score`` become ``shown`` (they appear
on the page); the rest are skipped. ``shown`` is final, so an item is added
to the page once and never twice.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from scholarpulse.config import AppConfig, ReaderConfig
from scholarpulse.db import Database, iso, utcnow
from scholarpulse.textutil import first_sentences

log = logging.getLogger(__name__)

GROUP_LABEL = {
    "arxiv": "arXiv",
    "hf_daily": "HF Papers",
    "hackernews": "Hacker News",
    "mit_tech_review": "MIT Tech Review",
    "ieee_spectrum": "IEEE Spectrum",
    "quanta": "Quanta",
    "nature": "Nature",
    "mit_news_ai": "MIT News",
    "google_research": "Google Research",
    "deepmind": "Google DeepMind",
    "microsoft_research": "Microsoft Research",
    "openai": "OpenAI",
    "hf_blog": "Hugging Face blog",
    "conference_deadlines": "ccf-deadlines",
}


def label_for(group: str) -> str:
    return GROUP_LABEL.get(group, group.replace("_", " ").title())


def safe_url(url: str | None) -> str | None:
    """Only http(s) links reach the page (no javascript:, data:, ...)."""
    url = (url or "").strip()
    return url if url.lower().startswith(("http://", "https://")) else None


def story_links(db: Database, story_id: int, main_url: str) -> list[dict[str, str]]:
    """One entry per source group: label plus its own link when it differs
    from the main one (HN discussion, HF paper page, ...)."""
    rows = db.query("SELECT source_group, url, extra FROM items WHERE story_id=? ORDER BY id", (story_id,))
    out: list[dict[str, str]] = []
    seen_groups: set[str] = set()
    for r in rows:
        if r["source_group"] in seen_groups:
            continue
        seen_groups.add(r["source_group"])
        url = r["url"]
        try:
            extra = json.loads(r["extra"] or "{}")
        except ValueError:
            extra = {}
        if r["source_group"] == "hackernews" and extra.get("comments_url"):
            url = extra["comments_url"]
        elif r["source_group"] == "hf_daily" and extra.get("hf_url"):
            url = extra["hf_url"]
        link = safe_url(url)
        out.append({"label": label_for(r["source_group"]), "url": link if link and link != main_url else ""})
    return out


# -- the stage -------------------------------------------------------------------------

def publish_profile(db: Database, cfg: AppConfig, reader: ReaderConfig, now: datetime | None = None) -> list[int]:
    """Move judged rows to shown/skipped. Returns the ids that became visible."""
    now = now or utcnow()
    rows = db.query(
        "SELECT story_id, score FROM story_profile WHERE profile=? AND state='judged'", (reader.name,)
    )
    shown: list[int] = []
    with db.tx() as conn:
        for r in rows:
            if (r["score"] or 0) >= reader.min_score:
                db.set_state(conn, r["story_id"], reader.name, "shown", now, shown_at=iso(now))
                shown.append(r["story_id"])
            else:
                db.set_state(conn, r["story_id"], reader.name, "skipped", now, skip_reason="low_score")
    return shown


def initial_picks(db: Database, cfg: AppConfig, reader: ReaderConfig, scorer, judge=None,
                  now: datetime | None = None) -> int:
    """First run: everything already in the feeds is old news (baseline), so
    the page starts with the best ``initial_items`` recent stories instead of
    thousands of old ones. Runs once."""
    from scholarpulse.judge import fallback_judgement

    now = now or utcnow()
    if db.get_meta("initial_picks_done"):
        return 0
    since = iso(now - timedelta(days=cfg.pipeline.dedupe_window_days))
    cats = list(reader.categories)
    rows = db.query(
        f"SELECT * FROM stories WHERE embedded_at IS NOT NULL AND created_at>=? "
        f"AND category IN ({','.join('?' * len(cats))}) AND category<>'deadline' "
        "AND (published_at IS NULL OR published_at>=?)",  # big feeds carry years-old posts
        (since, *cats, since),
    )
    if not rows:
        return 0  # nothing collected yet (e.g. no network): try again next cycle
    ranked = sorted(((scorer.score(r), r) for r in rows), key=lambda t: t[0].score, reverse=True)
    top = ranked[: cfg.pipeline.initial_items]
    for rel, r in top:
        j = None
        if judge is not None:
            try:
                sources = [label_for(g["source_group"]) for g in db.query(
                    "SELECT DISTINCT source_group FROM items WHERE story_id=?", (r["id"],))]
                j = judge.judge(reader, reader.interests, r, sources, rel.score, rel.matched_interest,
                                scorer.threshold)
            except Exception as exc:  # LLM trouble must not block the first page
                log.warning("first-run judge failed: %s", exc)
        if j is None:
            j = fallback_judgement(r, rel.score, rel.matched_interest, scorer.threshold)
        with db.tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO story_profile(story_id, profile, state, updated_at) VALUES(?,?,?,?)",
                (r["id"], reader.name, "new", iso(now)),
            )
            db.set_state(
                conn, r["id"], reader.name, "shown", now, shown_at=iso(now),
                prefilter_score=round(rel.score, 4), matched_interest=rel.matched_interest,
                score=max(j.score, reader.min_score), urgent=int(j.urgent), reason=j.reason,
                summary=j.summary, judged_category=j.category, judge_mode=j.mode,
            )
    db.set_meta("initial_picks_done", iso(now))
    return len(top)


# -- reading the page's data --------------------------------------------------------------

def item_dict(db: Database, row, reader: ReaderConfig) -> dict:
    main = safe_url(row["url"]) or ""
    deadline = None
    if row["category"] == "deadline":
        extra = db.query_one("SELECT extra FROM items WHERE story_id=? ORDER BY id LIMIT 1", (row["id"],))
        try:
            deadline = json.loads(extra["extra"] or "{}").get("deadline_utc") if extra else None
        except ValueError:
            deadline = None
    return {
        "id": row["id"],
        "title": row["title"],
        "url": main,
        "category": row["category"],
        "score": row["score"],
        "top": (row["score"] or 0) >= reader.highlight_score,
        "urgent": bool(row["urgent"]),
        "summary": row["judged_summary"] or first_sentences(row["story_summary"] or "", 3, 450),
        "reason": row["reason"] or "",
        "links": story_links(db, row["id"], main),
        "published_at": row["published_at"],
        "shown_at": row["shown_at"],
        "seen": row["seen_at"] is not None,
        "deadline": deadline,
        "judge": row["judge_mode"],
    }


def list_items(db: Database, cfg: AppConfig, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    reader = cfg.reader
    since = iso(now - timedelta(days=cfg.ui.keep_days))
    rows = db.query(
        "SELECT s.id, s.title, s.url, s.category, s.published_at, s.summary AS story_summary, "
        "sp.score, sp.urgent, sp.reason, sp.summary AS judged_summary, sp.shown_at, sp.seen_at, "
        "sp.judge_mode FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
        "WHERE sp.profile=? AND sp.state='shown' AND sp.shown_at>=? "
        "ORDER BY sp.shown_at DESC, sp.score DESC, s.id DESC LIMIT ?",
        (reader.name, since, cfg.ui.max_items),
    )
    return [item_dict(db, r, reader) for r in rows]


def mark_seen(db: Database, reader: ReaderConfig, ids: list[int] | None = None,
              now: datetime | None = None) -> int:
    now = now or utcnow()
    if ids is None:
        cur = db.execute(
            "UPDATE story_profile SET seen_at=? WHERE profile=? AND state='shown' AND seen_at IS NULL",
            (iso(now), reader.name),
        )
        return cur.rowcount
    n = 0
    with db.tx() as conn:
        for i in ids:
            n += conn.execute(
                "UPDATE story_profile SET seen_at=? WHERE profile=? AND story_id=? AND seen_at IS NULL",
                (iso(now), reader.name, int(i)),
            ).rowcount
    return n
