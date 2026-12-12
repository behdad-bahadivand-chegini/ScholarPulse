"""Polite HTTP client used by every source plugin.

* descriptive User-Agent with a contact address
* robots.txt checked (and cached) before each request
* at least ``min_host_interval_seconds`` between two requests to one host
* conditional GET (ETag / If-Modified-Since); validators are only stored by
  the caller *after* the items were saved, so a crash never loses items
* timeouts, retries with exponential backoff + jitter, ``Retry-After`` honoured
"""
from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable
from urllib.parse import urlsplit

import requests

from scholarpulse.config import HttpConfig
from scholarpulse.db import Database, iso, utcnow
from scholarpulse.sources.robots import RobotsCache, RobotsDecision

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RobotsBlocked(FetchError):
    pass


@dataclass
class FetchResult:
    url: str
    status: int
    content: bytes
    not_modified: bool
    latency: float
    etag: str | None = None
    last_modified: str | None = None
    robots: RobotsDecision | None = None
    store_body: bool = False


class HostRateLimiter:
    """Blocks until ``interval`` seconds have passed since the last request to a host."""

    def __init__(
        self,
        interval: float,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.interval = interval
        self.sleep = sleep
        self.monotonic = monotonic
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> float:
        with self._lock:
            now = self.monotonic()
            ready = self._next.get(host, now)
            delay = max(0.0, ready - now)
            # reserve the slot before sleeping so concurrent callers queue up
            self._next[host] = max(now, ready) + self.interval
        if delay > 0:
            self.sleep(delay)
        return delay


class HttpClient:
    def __init__(
        self,
        cfg: HttpConfig,
        user_agent: str,
        db: Database,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ):
        self.cfg = cfg
        self.user_agent = user_agent
        self.db = db
        self.sleep = sleep
        self.rng = rng or random.Random()
        self.session = session or make_session(cfg.proxy)
        self.limiter = HostRateLimiter(cfg.min_host_interval_seconds, sleep, monotonic)
        self.robots = RobotsCache(
            db,
            self._fetch_robots,
            user_agent,
            ttl=timedelta(hours=cfg.robots_ttl_hours),
        )

    # -- low level -------------------------------------------------------
    def _request(self, url: str, headers: dict[str, str], retries: int) -> requests.Response:
        host = urlsplit(url).netloc.lower()
        hdrs = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        hdrs.update(headers)
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            self.limiter.wait(host)
            try:
                resp = self.session.get(url, headers=hdrs, timeout=self.cfg.timeout_seconds)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                self._backoff(attempt, None, url, type(exc).__name__)
                continue
            if resp.status_code in RETRY_STATUSES and attempt < retries:
                self._backoff(attempt, resp.headers.get("Retry-After"), url, str(resp.status_code))
                continue
            return resp
        raise FetchError(f"{type(last_exc).__name__}: {last_exc}") from last_exc

    def _backoff(self, attempt: int, retry_after: str | None, url: str, why: str) -> None:
        base = self.cfg.backoff_base_seconds
        delay = base * (2**attempt) + self.rng.uniform(0, base)
        if retry_after and retry_after.strip().isdigit():
            delay = max(delay, float(retry_after))
        delay = min(delay, 60.0)
        log.debug("retrying %s after %s in %.1fs", url, why, delay)
        self.sleep(delay)

    def _fetch_robots(self, robots_url: str) -> tuple[int | None, str]:
        try:
            resp = self._request(robots_url, {}, retries=1)
        except FetchError:
            return None, ""
        text = resp.text if resp.status_code < 300 else ""
        return resp.status_code, text

    # -- public -------------------------------------------------------------
    def check_robots(self, url: str) -> RobotsDecision:
        return self.robots.check(url)

    def get(
        self,
        url: str,
        conditional: bool = True,
        store_body: bool = False,
        check_robots: bool = True,
        accept: str | None = None,
    ) -> FetchResult:
        decision = None
        if check_robots:
            decision = self.robots.check(url)
            if not decision.allowed:
                raise RobotsBlocked(f"blocked by robots.txt ({decision.detail})")
        headers: dict[str, str] = {}
        if accept:
            headers["Accept"] = accept
        cached = None
        if conditional:
            cached = self.db.query_one("SELECT * FROM http_cache WHERE url=?", (url,))
            if cached is not None:
                if cached["etag"]:
                    headers["If-None-Match"] = cached["etag"]
                if cached["last_modified"]:
                    headers["If-Modified-Since"] = cached["last_modified"]
                # Without a saved body a 304 is useless for sources that need it.
                if store_body and cached["body"] is None:
                    headers.pop("If-None-Match", None)
                    headers.pop("If-Modified-Since", None)
        start = time.perf_counter()
        resp = self._request(url, headers, self.cfg.retries)
        latency = time.perf_counter() - start
        if resp.status_code == 304:
            body = bytes(cached["body"]) if (cached is not None and cached["body"] is not None) else b""
            return FetchResult(url, 304, body, True, latency, robots=decision, store_body=store_body)
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code}", status=resp.status_code)
        return FetchResult(
            url,
            resp.status_code,
            resp.content,
            False,
            latency,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            robots=decision,
            store_body=store_body,
        )

    def save_validators(self, result: FetchResult) -> None:
        """Remember ETag/Last-Modified. Call only after the items are stored."""
        if result.not_modified or not (result.etag or result.last_modified or result.store_body):
            return
        self.db.execute(
            "INSERT INTO http_cache(url, etag, last_modified, body, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET etag=excluded.etag, last_modified=excluded.last_modified, "
            "body=excluded.body, updated_at=excluded.updated_at",
            (
                result.url,
                result.etag,
                result.last_modified,
                result.content if result.store_body else None,
                iso(utcnow()),
            ),
        )


def make_session(proxy: str | None) -> requests.Session:
    s = requests.Session()
    if proxy is None:
        s.trust_env = True  # system / environment proxy settings
    elif proxy.strip().lower() in ("direct", "none", ""):
        s.trust_env = False
    else:
        s.trust_env = False
        s.proxies = {"http": proxy, "https": proxy}
    return s
