"""RSS 2.0 / RSS 1.0 (RDF) / Atom plugin, with arXiv and hnrss specialisations."""
from __future__ import annotations

import calendar
import logging
import re
from datetime import datetime, timezone

import feedparser

from scholarpulse.dedupe import extract_arxiv_id
from scholarpulse.sources.base import ParseError, RawItem, Source, stable_guid
from scholarpulse.textutil import normalize_ws, strip_html, truncate

log = logging.getLogger(__name__)

_ARXIV_HEADER = re.compile(r"^\s*arXiv:\S+\s+Announce Type:\s*\S+\s*", re.I)
_HN_POINTS = re.compile(r"Points:\s*(\d+)", re.I)
_HN_META = re.compile(r"(Article URL|Comments URL|Points|# Comments):\s*\S*", re.I)

ARXIV_KEEP = {"new", "cross"}


def _entry_time(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        st = entry.get(key)
        if st:
            try:
                return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)
            except (OverflowError, ValueError):
                continue
    return None


def _entry_text(entry) -> str:
    raw = entry.get("summary") or ""
    if not raw and entry.get("content"):
        raw = entry["content"][0].get("value", "")
    return strip_html(raw)


def parse_feed(content: bytes):
    parsed = feedparser.parse(content)
    if parsed.get("bozo") and not parsed.entries:
        exc = parsed.get("bozo_exception")
        raise ParseError(f"not a valid feed: {exc}")
    return parsed


class RssSource(Source):
    accept = "application/rss+xml, application/rdf+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"

    @property
    def flavor(self) -> str:
        if self.cfg.parser:
            return self.cfg.parser
        if "arxiv.org" in self.cfg.url:
            return "arxiv"
        if "hnrss.org" in self.cfg.url:
            return "hnrss"
        return "generic"

    def parse(self, content: bytes, now: datetime) -> list[RawItem]:
        feed = parse_feed(content)
        flavor = self.flavor
        items: list[RawItem] = []
        for entry in feed.entries:
            try:
                item = self._parse_entry(entry, flavor)
            except Exception as exc:  # one broken entry must not drop the feed
                log.debug("%s: skipping entry: %s", self.name, exc)
                continue
            if item is not None:
                items.append(item)
        return items

    def _parse_entry(self, entry, flavor: str) -> RawItem | None:
        title = normalize_ws(strip_html(entry.get("title") or ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            return None
        guid = (entry.get("id") or link).strip()
        summary = _entry_text(entry)
        authors = None
        if entry.get("authors"):
            authors = ", ".join(a.get("name", "") for a in entry["authors"] if a.get("name")) or None
        elif entry.get("author"):
            authors = entry.get("author")
        item = RawItem(
            source=self.name,
            source_group=self.group,
            guid=guid,
            title=title,
            url=link,
            category=self.cfg.category,
            summary="",
            authors=authors,
            published_at=_entry_time(entry),
        )
        if flavor == "arxiv":
            announce = (entry.get("arxiv_announce_type") or "").strip().lower()
            if not announce:
                m = re.search(r"Announce Type:\s*(\S+)", summary)
                announce = m.group(1).lower() if m else "new"
            if announce not in ARXIV_KEEP:
                return None  # replacements of already-announced papers
            item.arxiv_id = extract_arxiv_id(link, guid)
            if item.arxiv_id:
                item.guid = f"arxiv:{item.arxiv_id}"
                item.url = f"https://arxiv.org/abs/{item.arxiv_id}"
            body = _ARXIV_HEADER.sub("", summary)
            body = re.sub(r"^\s*Abstract:\s*", "", body)
            item.summary = body
            item.extra["announce_type"] = announce
            if self.cfg.options.get("arxiv_category"):
                item.extra["arxiv_category"] = self.cfg.options["arxiv_category"]
        elif flavor == "hnrss":
            m = _HN_POINTS.search(summary)
            item.points = int(m.group(1)) if m else None
            item.summary = normalize_ws(_HN_META.sub(" ", summary))
            item.extra["comments_url"] = entry.get("comments") or guid
            item.arxiv_id = extract_arxiv_id(link)
        else:
            item.summary = summary
            item.arxiv_id = extract_arxiv_id(link)
        item.summary = truncate(item.summary, self.max_summary_chars)
        if not item.guid:
            item.guid = stable_guid(link, title)
        return item
