"""SQLite storage (WAL mode).

Processing state for the reader lives in ``story_profile.state``::

    new -> embedded -> prefiltered -> judged -> shown
                    \\-> skipped                \\-> skipped

Every stage selects rows by state and moves them forward inside a
transaction, so a crash at any point leaves rows in a state from which the
next run simply continues. ``shown`` is final: an item appears on the page
once and is never re-added.
"""
from __future__ import annotations

import sqlite3
import threading
from array import array
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA_VERSION = 2

STATES = ("new", "embedded", "prefiltered", "judged", "shown", "skipped")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS source_health (
    name                 TEXT PRIMARY KEY,
    last_attempt         TEXT,
    last_success         TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    last_status          INTEGER,
    items_last           INTEGER,
    ever_succeeded       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS http_cache (
    url           TEXT PRIMARY KEY,
    etag          TEXT,
    last_modified TEXT,
    body          BLOB,
    updated_at    TEXT
);
CREATE TABLE IF NOT EXISTS robots (
    host       TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    status     INTEGER,
    body       TEXT
);
CREATE TABLE IF NOT EXISTS stories (
    id              INTEGER PRIMARY KEY,
    title           TEXT NOT NULL,
    summary         TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL,
    category        TEXT NOT NULL,
    arxiv_id        TEXT,
    created_at      TEXT NOT NULL,
    published_at    TEXT,
    embedding       BLOB,
    embedding_model TEXT,
    embedded_at     TEXT,
    source_count    INTEGER NOT NULL DEFAULT 1,
    upvotes         INTEGER NOT NULL DEFAULT 0,
    points          INTEGER NOT NULL DEFAULT 0,
    urgent_hint     INTEGER NOT NULL DEFAULT 0,
    baseline        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_stories_created ON stories(created_at);
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,
    source_group  TEXT NOT NULL,
    guid          TEXT NOT NULL,
    story_id      INTEGER NOT NULL,
    title         TEXT NOT NULL,
    summary       TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL,
    canonical_url TEXT,
    arxiv_id      TEXT,
    authors       TEXT,
    published_at  TEXT,
    fetched_at    TEXT NOT NULL,
    category      TEXT NOT NULL,
    upvotes       INTEGER,
    points        INTEGER,
    extra         TEXT,
    baseline      INTEGER NOT NULL DEFAULT 0,
    UNIQUE(source, guid)
);
CREATE INDEX IF NOT EXISTS ix_items_story ON items(story_id);
CREATE TABLE IF NOT EXISTS story_keys (
    key      TEXT PRIMARY KEY,
    story_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_story_keys_story ON story_keys(story_id);
CREATE TABLE IF NOT EXISTS story_profile (
    story_id         INTEGER NOT NULL,
    profile          TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'new',
    prefilter_score  REAL,
    matched_interest TEXT,
    score            INTEGER,
    urgent           INTEGER,
    reason           TEXT,
    summary          TEXT,
    judged_category  TEXT,
    judge_mode       TEXT,
    judge_attempts   INTEGER NOT NULL DEFAULT 0,
    judge_latency    REAL,
    skip_reason      TEXT,
    shown_at         TEXT,
    seen_at          TEXT,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (story_id, profile)
);
CREATE INDEX IF NOT EXISTS ix_sp_state ON story_profile(profile, state);
CREATE INDEX IF NOT EXISTS ix_sp_shown ON story_profile(shown_at);
CREATE TABLE IF NOT EXISTS interest_embeddings (
    model     TEXT NOT NULL,
    text      TEXT NOT NULL,
    embedding BLOB NOT NULL,
    PRIMARY KEY (model, text)
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def pack_vector(vec: Sequence[float]) -> bytes:
    return array("f", vec).tobytes()


def unpack_vector(blob: bytes | None) -> list[float] | None:
    if blob is None:
        return None
    arr = array("f")
    arr.frombytes(blob)
    return arr.tolist()


class Database:
    """Thin wrapper that hands each thread its own connection."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.init_schema()

    # -- connections -----------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """IMMEDIATE transaction: commit on success, roll back on any error."""
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")

    def execute(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Cursor:
        return self.conn().execute(sql, params)

    def query(self, sql: str, params: Sequence[Any] | dict = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Row | None:
        return self.conn().execute(sql, params).fetchone()

    def init_schema(self) -> None:
        c = self.conn()
        has_meta = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if has_meta:
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row and row["value"] != str(SCHEMA_VERSION):
                raise RuntimeError(
                    f"{self.path} was created by an older ScholarPulse version (schema {row['value']}); "
                    "delete it (or the data folder) and start again"
                )
        c.executescript(SCHEMA)
        if self.get_meta("schema_version") is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))

    # -- meta --------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # -- states ----------------------------------------------------------------
    def set_state(
        self,
        conn: sqlite3.Connection,
        story_id: int,
        profile: str,
        state: str,
        now: datetime | None = None,
        **fields: Any,
    ) -> None:
        if state not in STATES:
            raise ValueError(f"bad state {state}")
        cols = ["state=?", "updated_at=?"]
        vals: list[Any] = [state, iso(now or utcnow())]
        for k, v in fields.items():
            cols.append(f"{k}=?")
            vals.append(v)
        vals += [story_id, profile]
        conn.execute(
            f"UPDATE story_profile SET {', '.join(cols)} WHERE story_id=? AND profile=?", vals
        )

    def state_counts(self, profile: str | None = None) -> dict[str, int]:
        if profile:
            rows = self.query(
                "SELECT state, COUNT(*) n FROM story_profile WHERE profile=? GROUP BY state",
                (profile,),
            )
        else:
            rows = self.query("SELECT state, COUNT(*) n FROM story_profile GROUP BY state")
        return {r["state"]: r["n"] for r in rows}

    def story_sources(self, story_id: int) -> list[sqlite3.Row]:
        return self.query(
            "SELECT source, source_group, url, title FROM items WHERE story_id=? ORDER BY id",
            (story_id,),
        )

    def backup_to(self, dest: str | Path) -> None:
        dst = sqlite3.connect(str(dest))
        try:
            self.conn().backup(dst)
        finally:
            dst.close()
