"""robots.txt parsing and caching (RFC 9309).

Python's ``urllib.robotparser`` does not understand ``*`` and ``$`` wildcards,
which real files use (e.g. ``Allow: /*.json$`` on hacker-news.firebaseio.com),
so this module implements the matching rules itself:

* the group whose user-agent token matches ours is used, else the ``*`` group;
* the longest matching rule wins; on a tie ``Allow`` wins;
* 4xx when fetching robots.txt means "no restrictions";
  5xx or a network failure means "assume everything is disallowed" (and the
  result is cached only briefly).
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from scholarpulse.db import Database, from_iso, iso, utcnow

log = logging.getLogger(__name__)


@dataclass
class _Rule:
    allow: bool
    path: str
    regex: re.Pattern

    @property
    def length(self) -> int:
        return len(self.path)


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[_Rule] = field(default_factory=list)


def _normalize_path(path: str) -> str:
    # Percent-encode consistently so "/a%7Eb" and "/a~b" compare equal.
    return quote(unquote(path), safe="/?=&*$:@!,;+-._~%")


def _compile(path: str) -> re.Pattern:
    anchored = path.endswith("$")
    body = path[:-1] if anchored else path
    pattern = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile(pattern + ("$" if anchored else ""))


class RobotsRules:
    def __init__(self, text: str = "", allow_all: bool = False, disallow_all: bool = False):
        self.allow_all = allow_all
        self.disallow_all = disallow_all
        self.groups: list[_Group] = []
        if text:
            self._parse(text)

    def _parse(self, text: str) -> None:
        current: _Group | None = None
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = _Group()
                    self.groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow"):
                last_was_agent = False
                if current is None:
                    continue
                if not value:
                    continue  # "Disallow:" with no path allows everything
                path = _normalize_path(value)
                current.rules.append(_Rule(key == "allow", path, _compile(path)))
            else:
                # sitemap, crawl-delay, ... do not end the user-agent run
                # for sitemap; other keys end it.
                if key != "sitemap":
                    last_was_agent = False

    def _group_for(self, user_agent: str) -> list[_Rule] | None:
        token = user_agent.split("/", 1)[0].strip().lower()
        specific: list[_Rule] = []
        star: list[_Rule] = []
        found_specific = found_star = False
        for g in self.groups:
            for agent in g.agents:
                if agent == "*":
                    found_star = True
                    star.extend(g.rules)
                elif agent == token:
                    found_specific = True
                    specific.extend(g.rules)
        if found_specific:
            return specific
        if found_star:
            return star
        return None

    def can_fetch(self, user_agent: str, url: str) -> bool:
        if self.disallow_all:
            return False
        if self.allow_all:
            return True
        parts = urlsplit(url)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        path = _normalize_path(path)
        if path == "/robots.txt":
            return True
        rules = self._group_for(user_agent)
        if not rules:
            return True
        best: _Rule | None = None
        for rule in rules:
            if rule.regex.match(path):
                if (
                    best is None
                    or rule.length > best.length
                    or (rule.length == best.length and rule.allow and not best.allow)
                ):
                    best = rule
        return True if best is None else best.allow


@dataclass
class RobotsDecision:
    allowed: bool
    detail: str  # e.g. "allowed", "disallowed", "no robots.txt (404)", "unreachable"


# A fetcher returns (status_code or None on network error, body text).
RobotsFetcher = Callable[[str], "tuple[int | None, str]"]


class RobotsCache:
    def __init__(
        self,
        db: Database,
        fetcher: RobotsFetcher,
        user_agent: str,
        ttl: timedelta = timedelta(hours=24),
        error_ttl: timedelta = timedelta(hours=1),
    ):
        self.db = db
        self.fetcher = fetcher
        self.user_agent = user_agent
        self.ttl = ttl
        self.error_ttl = error_ttl
        self._mem: dict[str, tuple[RobotsRules, str, object]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _rules_from(status: int | None, body: str) -> tuple[RobotsRules, str]:
        if status is None:
            return RobotsRules(disallow_all=True), "robots.txt unreachable"
        if 200 <= status < 300:
            return RobotsRules(body), "robots.txt ok"
        if 400 <= status < 500:
            return RobotsRules(allow_all=True), f"no robots.txt ({status})"
        return RobotsRules(disallow_all=True), f"robots.txt error ({status})"

    def _load(self, scheme: str, host: str) -> tuple[RobotsRules, str]:
        now = utcnow()
        with self._lock:
            cached = self._mem.get(host)
        if cached and cached[2] > now:  # type: ignore[operator]
            return cached[0], cached[1]
        row = self.db.query_one("SELECT * FROM robots WHERE host=?", (host,))
        if row is not None:
            fetched = from_iso(row["fetched_at"])
            status = row["status"]
            ok = status is not None and status < 500
            ttl = self.ttl if ok else self.error_ttl
            if fetched and fetched + ttl > now:
                rules, detail = self._rules_from(status, row["body"] or "")
                with self._lock:
                    self._mem[host] = (rules, detail, fetched + ttl)
                return rules, detail
        status, body = self.fetcher(f"{scheme}://{host}/robots.txt")
        self.db.execute(
            "INSERT INTO robots(host, fetched_at, status, body) VALUES(?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET fetched_at=excluded.fetched_at, "
            "status=excluded.status, body=excluded.body",
            (host, iso(now), status, body[:500_000] if body else ""),
        )
        rules, detail = self._rules_from(status, body or "")
        ttl = self.ttl if status is not None and status < 500 else self.error_ttl
        with self._lock:
            self._mem[host] = (rules, detail, now + ttl)
        return rules, detail

    def check(self, url: str) -> RobotsDecision:
        parts = urlsplit(url)
        host = parts.netloc.lower()
        rules, detail = self._load(parts.scheme or "https", host)
        allowed = rules.can_fetch(self.user_agent, url)
        if rules.disallow_all:
            return RobotsDecision(False, detail)
        if rules.allow_all:
            return RobotsDecision(True, detail)
        return RobotsDecision(allowed, "allowed" if allowed else "disallowed by robots.txt")
