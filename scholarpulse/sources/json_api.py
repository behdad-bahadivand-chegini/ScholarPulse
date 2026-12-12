"""JSON API plugins: Hugging Face Daily Papers and the Hacker News Firebase API."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from scholarpulse.dedupe import extract_arxiv_id
from scholarpulse.sources.base import FetchOutcome, ParseError, RawItem, Source
from scholarpulse.sources.http import FetchError, HttpClient
from scholarpulse.textutil import normalize_ws, strip_html, truncate

log = logging.getLogger(__name__)


def _load_json(content: bytes):
    try:
        return json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParseError(f"invalid JSON: {exc}") from exc


def _parse_iso(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class HfDailyPapersSource(Source):
    accept = "application/json"

    def parse(self, content: bytes, now: datetime) -> list[RawItem]:
        data = _load_json(content)
        if not isinstance(data, list):
            raise ParseError("expected a JSON list of daily papers")
        items = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            paper = entry.get("paper") or {}
            pid = str(paper.get("id") or "").strip()
            title = normalize_ws(paper.get("title") or entry.get("title") or "")
            if not pid or not title:
                continue
            arxiv_id = extract_arxiv_id(pid)
            authors = ", ".join(
                a.get("name", "") for a in (paper.get("authors") or []) if isinstance(a, dict) and a.get("name")
            )
            summary = strip_html(paper.get("summary") or entry.get("summary") or "")
            items.append(
                RawItem(
                    source=self.name,
                    source_group=self.group,
                    guid=f"hf:{pid}",
                    title=title,
                    url=f"https://arxiv.org/abs/{arxiv_id or pid}",
                    category=self.cfg.category,
                    summary=truncate(summary, self.max_summary_chars),
                    authors=authors or None,
                    published_at=_parse_iso(paper.get("submittedOnDailyAt") or entry.get("publishedAt")),
                    arxiv_id=arxiv_id,
                    upvotes=_int(paper.get("upvotes")) or 0,
                    extra={"hf_url": f"https://huggingface.co/papers/{pid}"},
                )
            )
        return items


class HackerNewsApiSource(Source):
    """topstories.json + item/{id}.json, top N only, score >= min_score."""

    accept = "application/json"

    @property
    def top_n(self) -> int:
        return int(self.cfg.options.get("top_n", 30))

    @property
    def min_score(self) -> int:
        return int(self.cfg.options.get("min_score", 100))

    def item_url(self, item_id: int) -> str:
        base = self.cfg.url.rsplit("/", 1)[0]
        return f"{base}/item/{item_id}.json"

    def parse(self, content: bytes, now: datetime) -> list[RawItem]:
        """Parse a JSON list of *item objects* (used by tests and by fetch)."""
        data = _load_json(content)
        if not isinstance(data, list):
            raise ParseError("expected a list of HN items")
        return [it for it in (self.parse_item(d) for d in data) if it is not None]

    def parse_item(self, d) -> RawItem | None:
        if not isinstance(d, dict) or d.get("type") != "story" or d.get("dead") or d.get("deleted"):
            return None
        score = _int(d.get("score")) or 0
        if score < self.min_score or not d.get("title"):
            return None
        hn_link = f"https://news.ycombinator.com/item?id={d['id']}"
        url = d.get("url") or hn_link
        ts = _int(d.get("time"))
        return RawItem(
            source=self.name,
            source_group=self.group,
            # same guid as hnrss uses, so the two paths never double-insert
            guid=hn_link,
            title=normalize_ws(strip_html(d["title"])),
            url=url,
            category=self.cfg.category,
            summary=truncate(strip_html(d.get("text") or ""), self.max_summary_chars),
            authors=d.get("by"),
            published_at=datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None,
            arxiv_id=extract_arxiv_id(url),
            points=score,
            extra={"comments_url": hn_link},
        )

    def fetch(self, http: HttpClient, now: datetime, quick: bool = False) -> FetchOutcome:
        start = time.perf_counter()
        res = http.get(self.cfg.url, conditional=False, accept=self.accept)
        ids = _load_json(res.content)
        if not isinstance(ids, list):
            raise ParseError("topstories.json is not a list")
        limit = min(self.top_n, 5) if quick else self.top_n
        items: list[RawItem] = []
        errors = 0
        for item_id in ids[:limit]:
            try:
                r = http.get(self.item_url(int(item_id)), conditional=False, accept=self.accept)
                parsed = self.parse_item(_load_json(r.content))
            except (FetchError, ParseError, ValueError) as exc:
                errors += 1
                log.debug("%s: item %s failed: %s", self.name, item_id, exc)
                continue
            if parsed:
                items.append(parsed)
        if errors and errors == limit:
            raise FetchError(f"all {limit} item requests failed")
        return FetchOutcome(
            items=items,
            results=[],
            status=res.status,
            not_modified=False,
            latency=time.perf_counter() - start,
            robots=res.robots.detail if res.robots else "",
        )
