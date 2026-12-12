from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scholarpulse.config import config_from_dict  # noqa: E402
from scholarpulse.db import Database  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2025, 1, 7, 18, 0, tzinfo=timezone.utc)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeResponse:
    def __init__(self, status: int = 200, body: bytes | str = b"", headers: dict | None = None):
        self.status_code = status
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


class FakeSession:
    """Stands in for requests.Session: scripted responses per URL, no network."""

    def __init__(self, routes: dict | None = None, default_robots: str | None = ""):
        self.routes: dict[str, list] = {k: (v if isinstance(v, list) else [v]) for k, v in (routes or {}).items()}
        self.calls: list[tuple[str, dict]] = []
        self.default_robots = default_robots

    def add(self, url: str, *responses) -> None:
        self.routes.setdefault(url, []).extend(responses)

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {})))
        queue = self.routes.get(url)
        if not queue:
            if url.endswith("/robots.txt") and self.default_robots is not None:
                return FakeResponse(404, "not found")
            raise requests.ConnectionError(f"no route for {url}")
        resp = queue[0] if len(queue) == 1 else queue.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp

    def urls(self) -> list[str]:
        return [u for u, _ in self.calls]


BASE_CONFIG = {
    "contact_email": "test@example.org",
    "timezone": "Asia/Tehran",
    "reader": {
        "name": "prof",
        "role": "professor",
        "interests": ["retrieval augmented language agents", "protein design with diffusion models"],
        "categories": ["paper", "news", "research_blog", "deadline"],
        "min_score": 6,
        "highlight_score": 8,
    },
    "sources": [
        {"name": "arxiv", "type": "rss", "url": "https://rss.arxiv.org/rss/{cat}", "category": "paper",
         "parser": "arxiv", "interval_minutes": 360, "options": {"categories": ["cs.AI", "cs.LG"]}},
        {"name": "hf_daily", "type": "json_api", "url": "https://huggingface.co/api/daily_papers",
         "category": "paper", "parser": "hf_daily"},
        {"name": "hn_rss", "type": "rss", "url": "https://hnrss.org/frontpage?points=100",
         "category": "news", "parser": "hnrss", "group": "hackernews"},
        {"name": "hn_api", "type": "json_api", "url": "https://hacker-news.firebaseio.com/v0/topstories.json",
         "category": "news", "parser": "hn_firebase", "group": "hackernews", "fallback_for": "hn_rss"},
        {"name": "lab_blog", "type": "rss", "url": "https://lab.example.com/feed.xml", "category": "research_blog"},
        {"name": "deadlines", "type": "yaml_github",
         "url": "https://raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/{file}",
         "category": "deadline", "interval_minutes": 720, "options": {"files": ["AI/exconf.yml"]}},
    ],
}


def make_config(tmp_path: Path, **overrides):
    import copy

    data = copy.deepcopy(BASE_CONFIG)
    data["data_dir"] = str(tmp_path / "data")
    data["log_dir"] = str(tmp_path / "logs")
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    return config_from_dict(data, base_dir=tmp_path)


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    yield d
    d.close()
