"""Conference deadline reminders from ccf-deadlines style YAML files on GitHub.

Each watched file describes one conference with a list of yearly editions and
their deadlines. For every future deadline we emit a reminder item when it
falls inside one of the reminder windows (default 30 / 7 / 2 days). The
window is part of the item's guid, so each window produces exactly one item.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone, tzinfo

import yaml

from scholarpulse.config import get_timezone
from scholarpulse.sources.base import FetchOutcome, ParseError, RawItem, Source
from scholarpulse.sources.http import FetchError, HttpClient, RobotsBlocked

log = logging.getLogger(__name__)

_UTC_OFFSET = re.compile(r"^(?:UTC|GMT)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.I)


def parse_tz(name: str | None) -> tzinfo:
    """ccf-deadlines uses "UTC-12", "UTC+8", "AoE", "UTC" (and rarely IANA names)."""
    if not name:
        return timezone(timedelta(hours=-12))  # treat unknown as Anywhere on Earth: safest
    name = str(name).strip()
    if name.upper() in ("AOE", "ANYWHERE ON EARTH"):
        return timezone(timedelta(hours=-12))
    if name.upper() in ("UTC", "GMT", "Z"):
        return timezone.utc
    m = _UTC_OFFSET.match(name)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        return timezone(sign * delta)
    try:
        return get_timezone(name)
    except ValueError:
        log.warning("unknown deadline time zone %r, assuming AoE", name)
        return timezone(timedelta(hours=-12))


def parse_deadline(value, tz: tzinfo) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text or text.upper() in ("TBD", "TBA", "N/A"):
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                if fmt == "%Y-%m-%d":
                    dt = dt.replace(hour=23, minute=59, second=59)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def _rank_text(rank) -> str:
    if isinstance(rank, dict):
        parts = [f"{k.upper()} {v}" for k, v in rank.items() if v and str(v).upper() not in ("N", "NONE")]
        return ", ".join(parts)
    return str(rank or "")


def _days_label(delta: timedelta) -> str:
    days = delta.total_seconds() / 86400
    if days < 1:
        hours = max(1, int(delta.total_seconds() // 3600))
        return f"{hours} hour{'s' if hours != 1 else ''}"
    d = int(days)
    return f"{d} day{'s' if d != 1 else ''}"


class ConferenceDeadlinesSource(Source):
    accept = "text/plain, application/x-yaml, */*;q=0.5"

    @property
    def reminder_days(self) -> list[int]:
        return sorted({int(d) for d in self.cfg.options.get("reminder_days", [30, 7, 2])}, reverse=True)

    @property
    def urgent_days(self) -> set[int]:
        return {int(d) for d in self.cfg.options.get("urgent_days", [7, 2])}

    @property
    def files(self) -> list[str]:
        return list(self.cfg.options.get("files") or [])

    @property
    def local_tz(self) -> tzinfo:
        return get_timezone(self.cfg.options.get("timezone", "Asia/Tehran"))

    def file_url(self, path: str) -> str:
        if "{file}" in self.cfg.url:
            return self.cfg.url.replace("{file}", path)
        return self.cfg.url.rstrip("/") + "/" + path.lstrip("/")

    def window_for(self, remaining: timedelta) -> int | None:
        """Smallest reminder window that contains ``remaining`` (None if too far/past)."""
        if remaining.total_seconds() <= 0:
            return None
        chosen = None
        for days in self.reminder_days:  # descending
            if remaining <= timedelta(days=days):
                chosen = days
        return chosen

    def parse(self, content: bytes, now: datetime) -> list[RawItem]:
        try:
            data = yaml.safe_load(content.decode("utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            raise ParseError(f"invalid YAML: {exc}") from exc
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise ParseError("expected a list of conferences")
        include_abstract = bool(self.cfg.options.get("include_abstract_deadlines", True))
        items: list[RawItem] = []
        for conf in data:
            if not isinstance(conf, dict):
                continue
            title = str(conf.get("title") or "").strip()
            description = str(conf.get("description") or "").strip()
            rank = _rank_text(conf.get("rank"))
            sub = str(conf.get("sub") or "")
            for edition in conf.get("confs") or []:
                if not isinstance(edition, dict):
                    continue
                tz = parse_tz(edition.get("timezone"))
                year = edition.get("year")
                cid = str(edition.get("id") or f"{title}{year}").lower()
                link = str(edition.get("link") or "")
                for tl in edition.get("timeline") or []:
                    if not isinstance(tl, dict):
                        continue
                    kinds = [("paper", tl.get("deadline"))]
                    if include_abstract and tl.get("abstract_deadline") and tl.get("abstract_deadline") != tl.get("deadline"):
                        kinds.insert(0, ("abstract", tl.get("abstract_deadline")))
                    for kind, raw in kinds:
                        due = parse_deadline(raw, tz)
                        if due is None:
                            continue
                        window = self.window_for(due - now)
                        if window is None:
                            continue
                        items.append(
                            self._make_item(
                                title, description, rank, sub, edition, cid, link, tl,
                                kind, due, window, now, tz,
                            )
                        )
        return items

    def _make_item(self, title, description, rank, sub, edition, cid, link, tl, kind, due, window, now, tz):
        local = due.astimezone(self.local_tz)
        remaining = _days_label(due - now)
        comment = str(tl.get("comment") or "").strip()
        what = "abstract deadline" if kind == "abstract" else "submission deadline"
        year = edition.get("year")
        heading = f"{title} {year} {what} in {remaining}"
        if comment:
            heading += f" ({comment})"
        tz_label = edition.get("timezone") or "AoE"
        parts = [
            f"{description}." if description else "",
            f"Rank: {rank}." if rank else "",
            f"Area: {sub}." if sub else "",
            f"{what.capitalize()}: {local:%Y-%m-%d %H:%M} Tehran time "
            f"({due:%Y-%m-%d %H:%M} {tz_label}).",
            f"Conference: {edition.get('date', '')}, {edition.get('place', '')}."
            if edition.get("date") or edition.get("place") else "",
        ]
        return RawItem(
            source=self.name,
            source_group=self.group,
            guid=f"deadline:{cid}:{kind}:{due.isoformat()}:{window}d",
            title=heading,
            url=link or "https://ccfddl.com/",
            category="deadline",
            summary=" ".join(p for p in parts if p),
            published_at=now,
            urgent_hint=window in self.urgent_days,
            dedupe_by_url=False,
            extra={"deadline_utc": due.astimezone(timezone.utc).isoformat(), "window_days": window,
                   "conference": title, "kind": kind},
        )

    def fetch(self, http: HttpClient, now: datetime, quick: bool = False) -> FetchOutcome:
        start = time.perf_counter()
        items: list[RawItem] = []
        results = []
        status = None
        robots = ""
        failures: list[str] = []
        files = self.files[:2] if quick else self.files
        for path in files:
            url = self.file_url(path)
            try:
                # Reminders depend on the clock, not only on content, so the
                # body is cached and reused when the server answers 304.
                res = http.get(url, conditional=not quick, store_body=True, accept=self.accept)
                status = res.status
                robots = res.robots.detail if res.robots else robots
                items.extend(self.parse(res.content, now))
                results.append(res)
            except RobotsBlocked:
                raise
            except (FetchError, ParseError) as exc:
                failures.append(f"{path}: {exc}")
                log.warning("%s: %s failed: %s", self.name, path, exc)
        if files and len(failures) == len(files):
            raise FetchError("; ".join(failures)[:300])
        return FetchOutcome(items, results, status, False, time.perf_counter() - start, robots)
