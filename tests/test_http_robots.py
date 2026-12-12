import random

import pytest
import requests

from conftest import FakeResponse, FakeSession, fixture_bytes
from scholarpulse.config import HttpConfig
from scholarpulse.sources.http import FetchError, HostRateLimiter, HttpClient, RobotsBlocked
from scholarpulse.sources.robots import RobotsRules

UA = "ScholarPulse/1.0 (student research project; contact: t@example.org)"


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def client(db, session, clock=None, **cfg):
    clock = clock or Clock()
    return HttpClient(HttpConfig(**cfg), UA, db, session=session, sleep=clock.sleep,
                      monotonic=clock.monotonic, rng=random.Random(0)), clock


# -- robots parsing ------------------------------------------------------------

def test_robots_wildcards_and_dollar():
    rules = RobotsRules(fixture_bytes("robots_firebase.txt").decode())
    assert rules.can_fetch(UA, "https://hacker-news.firebaseio.com/v0/topstories.json")
    assert rules.can_fetch(UA, "https://hacker-news.firebaseio.com/v0/item/1.json?print=pretty")
    assert not rules.can_fetch(UA, "https://hacker-news.firebaseio.com/v0/")
    assert not rules.can_fetch(UA, "https://hacker-news.firebaseio.com/v0/topstories.json.bak")


def test_robots_specific_agent_group_and_longest_match():
    txt = """
User-agent: *
Disallow: /

User-agent: ScholarPulse
Disallow: /private
Allow: /private/public
"""
    rules = RobotsRules(txt)
    assert rules.can_fetch(UA, "https://x.org/feed.xml")
    assert not rules.can_fetch(UA, "https://x.org/private/a")
    assert rules.can_fetch(UA, "https://x.org/private/public/a")
    assert not rules.can_fetch("OtherBot/2.0", "https://x.org/feed.xml")


def test_robots_empty_disallow_allows_all():
    rules = RobotsRules("User-agent: *\nDisallow:\n")
    assert rules.can_fetch(UA, "https://hnrss.org/frontpage?points=100")


def test_robots_tie_prefers_allow():
    rules = RobotsRules("User-agent: *\nDisallow: /feed\nAllow: /feed\n")
    assert rules.can_fetch(UA, "https://x.org/feed")


# -- robots cache / fetch status semantics ----------------------------------------

def test_robots_404_allows_and_is_cached(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404), "https://a.org/feed": FakeResponse(200, "<rss/>")})
    http, _ = client(db, s)
    http.get("https://a.org/feed")
    http.get("https://a.org/feed")
    assert s.urls().count("https://a.org/robots.txt") == 1
    row = db.query_one("SELECT * FROM robots WHERE host='a.org'")
    assert row["status"] == 404


def test_robots_disallow_blocks_request(db):
    s = FakeSession({"https://b.org/robots.txt": FakeResponse(200, "User-agent: *\nDisallow: /\n")})
    http, _ = client(db, s)
    with pytest.raises(RobotsBlocked):
        http.get("https://b.org/feed")
    assert "https://b.org/feed" not in s.urls()


def test_robots_5xx_means_disallow(db):
    s = FakeSession({"https://c.org/robots.txt": FakeResponse(503)})
    http, _ = client(db, s, retries=0)
    with pytest.raises(RobotsBlocked):
        http.get("https://c.org/feed")


# -- rate limiting, retries, conditional GET ---------------------------------------

def test_host_rate_limiter_spacing():
    clock = Clock()
    lim = HostRateLimiter(3.0, clock.sleep, clock.monotonic)
    lim.wait("a.org")
    lim.wait("a.org")
    lim.wait("b.org")
    lim.wait("a.org")
    assert clock.sleeps == [3.0, 3.0]


def test_requests_to_same_host_are_spaced(db):
    s = FakeSession({"https://a.org/1": FakeResponse(200, "x"), "https://a.org/2": FakeResponse(200, "y")})
    http, clock = client(db, s)
    http.get("https://a.org/1", conditional=False)
    http.get("https://a.org/2", conditional=False)
    # robots, /1, /2 -> two waits of >= 3 s
    assert len(clock.sleeps) == 2 and all(x >= 3.0 for x in clock.sleeps)


def test_retry_with_backoff_then_success(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404)})
    s.add("https://a.org/f", FakeResponse(503), requests.ConnectionError("boom"), FakeResponse(200, "ok"))
    http, clock = client(db, s, retries=3, backoff_base_seconds=2.0)
    res = http.get("https://a.org/f", conditional=False)
    assert res.content == b"ok"
    backoffs = [x for x in clock.sleeps if x != 3.0]
    assert len(backoffs) >= 2 and backoffs[1] > backoffs[0] - 2.0  # exponential with jitter


def test_retry_after_is_honoured(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404)})
    s.add("https://a.org/f", FakeResponse(429, headers={"Retry-After": "20"}), FakeResponse(200, "ok"))
    http, clock = client(db, s)
    http.get("https://a.org/f", conditional=False)
    assert 20.0 in clock.sleeps


def test_gives_up_after_retries(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404), "https://a.org/f": FakeResponse(500)})
    http, _ = client(db, s, retries=2)
    with pytest.raises(FetchError) as ei:
        http.get("https://a.org/f")
    assert ei.value.status == 500
    assert s.urls().count("https://a.org/f") == 3


def test_404_is_not_retried(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404), "https://a.org/f": FakeResponse(404)})
    http, _ = client(db, s)
    with pytest.raises(FetchError):
        http.get("https://a.org/f")
    assert s.urls().count("https://a.org/f") == 1


def test_conditional_get_uses_saved_validators(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404)})
    s.add("https://a.org/f", FakeResponse(200, "v1", {"ETag": '"abc"', "Last-Modified": "Tue, 07 Jan 2025 00:00:00 GMT"}),
          FakeResponse(304))
    http, _ = client(db, s)
    r1 = http.get("https://a.org/f")
    # validators are not stored until the caller says the items were saved
    assert db.query_one("SELECT * FROM http_cache WHERE url='https://a.org/f'") is None
    http.save_validators(r1)
    r2 = http.get("https://a.org/f")
    sent = [h for u, h in s.calls if u == "https://a.org/f"][-1]
    assert sent["If-None-Match"] == '"abc"'
    assert sent["If-Modified-Since"].startswith("Tue, 07 Jan")
    assert r2.not_modified and r2.status == 304
    assert "ScholarPulse/1.0" in sent["User-Agent"]


def test_store_body_returns_cached_content_on_304(db):
    s = FakeSession({"https://a.org/robots.txt": FakeResponse(404)})
    s.add("https://a.org/y.yml", FakeResponse(200, "a: 1", {"ETag": '"e"'}), FakeResponse(304))
    http, _ = client(db, s)
    http.save_validators(http.get("https://a.org/y.yml", store_body=True))
    r = http.get("https://a.org/y.yml", store_body=True)
    assert r.not_modified and r.content == b"a: 1"
