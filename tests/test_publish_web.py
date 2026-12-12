import json
from datetime import timedelta

import pytest
import requests

from conftest import NOW, make_config
from fakes import FakeOllama, TopicEmbedder
from scholarpulse.collector import ingest_items
from scholarpulse.embeddings import embed_pending
from scholarpulse.prefilter import ProfileScorer
from scholarpulse.publish import initial_picks, list_items, mark_seen, publish_profile, safe_url
from scholarpulse.sources.base import RawItem
from scholarpulse.web import Api, WebServer


def judged(cfg, db, scores, now=NOW, category="paper"):
    items = [RawItem(source="src", source_group="arxiv", guid=f"g{i}", title=f"Agent paper {i}",
                     url=f"https://arxiv.org/abs/2501.{i:05d}", category=category, summary="agent study.",
                     arxiv_id=f"2501.{i:05d}") for i in range(len(scores))]
    ingest_items(db, cfg, items, False, now=now)
    embed_pending(db, cfg, TopicEmbedder(), now=now)
    ids = [r["id"] for r in db.query("SELECT id FROM stories ORDER BY id")]
    for sid, score in zip(ids, scores):
        db.execute("UPDATE story_profile SET state='judged', score=?, reason='Fits you.', summary='Short.' "
                   "WHERE story_id=?", (score, sid))
    return ids


def test_publish_threshold_and_top_pick(cfg, db):
    ids = judged(cfg, db, [9, 6, 5])
    shown = publish_profile(db, cfg, cfg.reader, now=NOW)
    assert shown == ids[:2]
    items = {i["id"]: i for i in list_items(db, cfg, now=NOW)}
    assert set(items) == set(ids[:2])
    assert items[ids[0]]["top"] and not items[ids[1]]["top"]
    assert items[ids[0]]["summary"] == "Short." and items[ids[0]]["reason"] == "Fits you."
    row = db.query_one("SELECT state, skip_reason FROM story_profile WHERE story_id=?", (ids[2],))
    assert (row["state"], row["skip_reason"]) == ("skipped", "low_score")
    assert publish_profile(db, cfg, cfg.reader, now=NOW) == []  # shown is final


def test_list_items_order_and_age_limit(cfg, db):
    a = judged(cfg, db, [7])
    publish_profile(db, cfg, cfg.reader, now=NOW - timedelta(days=40))
    db.execute("UPDATE story_profile SET shown_at=? WHERE story_id=?",
               ((NOW - timedelta(days=40)).isoformat(), a[0]))
    assert list_items(db, cfg, now=NOW) == []  # older than ui.keep_days


def test_mark_seen(cfg, db):
    ids = judged(cfg, db, [9, 8, 7])
    publish_profile(db, cfg, cfg.reader, now=NOW)
    assert mark_seen(db, cfg.reader, [ids[0]], now=NOW) == 1
    assert {i["id"]: i["seen"] for i in list_items(db, cfg, now=NOW)} == {ids[0]: True, ids[1]: False, ids[2]: False}
    assert mark_seen(db, cfg.reader, None, now=NOW) == 2
    assert all(i["seen"] for i in list_items(db, cfg, now=NOW))


def test_safe_url():
    assert safe_url("https://arxiv.org/abs/1") == "https://arxiv.org/abs/1"
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("data:text/html,x") is None
    assert safe_url(None) is None


def test_unsafe_links_never_reach_the_page(cfg, db):
    it = RawItem(source="s", source_group="s", guid="x", title="agent bad link", url="javascript:alert(1)",
                 category="news", summary="agent")
    ingest_items(db, cfg, [it], False, now=NOW)
    embed_pending(db, cfg, TopicEmbedder(), now=NOW)
    db.execute("UPDATE story_profile SET state='judged', score=9")
    publish_profile(db, cfg, cfg.reader, now=NOW)
    (item,) = list_items(db, cfg, now=NOW)
    assert item["url"] == "" and all(l["url"] == "" for l in item["links"])


def test_initial_picks_runs_once(cfg, db):
    items = [RawItem(source="src", source_group="src", guid=f"w{i}", title=t, url=f"https://e.org/{i}",
                     category="paper", summary=t, arxiv_id=f"2501.{i}")
             for i, t in enumerate(["agent one", "protein two", "quantum three", "agent four"])]
    ingest_items(db, cfg, items, True, now=NOW)
    embed_pending(db, cfg, TopicEmbedder(), now=NOW)
    scorer = ProfileScorer(db, cfg, cfg.reader, TopicEmbedder())
    from scholarpulse.judge import Judge
    judge = Judge(FakeOllama([{"score": 9, "urgent": False, "category": "paper", "reason": "Yours.",
                               "summary": "A fine summary."}] * 10), cfg)
    assert initial_picks(db, cfg, cfg.reader, scorer, judge, now=NOW) == 4
    titles = [i["title"] for i in list_items(db, cfg, now=NOW)]
    assert "agent one" in titles
    assert initial_picks(db, cfg, cfg.reader, scorer, judge, now=NOW) == 0


# -- the HTTP server -------------------------------------------------------------------------

class FakeWorker:
    def __init__(self):
        self.triggered = 0

    def trigger(self):
        self.triggered += 1
        return True

    def status(self):
        return {"busy": False, "last_cycle": None, "ai": "ok", "errors": []}


@pytest.fixture
def server(cfg, db):
    worker = FakeWorker()
    srv = WebServer(cfg, Api(db, cfg, worker), port=0)
    srv.start()
    yield f"http://127.0.0.1:{srv.port}", worker
    srv.stop()


def test_page_and_static_files(server):
    base, _ = server
    r = requests.get(base + "/")
    assert r.status_code == 200 and "ScholarPulse" in r.text
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    assert requests.get(base + "/app.js").headers["Content-Type"].startswith("text/javascript")
    assert requests.get(base + "/style.css").status_code == 200
    assert requests.get(base + "/nope").status_code == 404


def test_api_items_and_status(server, cfg, db):
    base, _ = server
    judged(cfg, db, [9])
    publish_profile(db, cfg, cfg.reader)
    data = requests.get(base + "/api/items").json()
    assert data["unseen"] == 1 and data["items"][0]["title"] == "Agent paper 0"
    st = requests.get(base + "/api/status").json()
    assert st["ai"] == "ok" and st["timezone"] == "Asia/Tehran" and st["sources_enabled"] > 0


def test_post_seen_and_refresh(server, cfg, db):
    base, worker = server
    ids = judged(cfg, db, [9, 8])
    publish_profile(db, cfg, cfg.reader)
    r = requests.post(base + "/api/seen", json={"ids": [ids[0]]})
    assert r.json() == {"updated": 1}
    assert requests.post(base + "/api/seen", json={}).json() == {"updated": 1}
    assert requests.post(base + "/api/refresh", json={}).json() == {"started": True}
    assert worker.triggered == 1
    assert requests.post(base + "/api/seen", json={"ids": ["x"]}).status_code == 400


def test_requests_from_other_sites_are_refused(server):
    base, worker = server
    assert requests.get(base + "/api/items", headers={"Host": "evil.example:80"}).status_code == 403
    r = requests.post(base + "/api/refresh", data=json.dumps({}),
                      headers={"Content-Type": "application/json", "Origin": "https://evil.example"})
    assert r.status_code == 403
    # a plain form post (no JSON content type) is refused too
    assert requests.post(base + "/api/refresh", data="x=1").status_code == 415
    assert worker.triggered == 0


def test_worker_status_after_cycle(cfg, db):
    from conftest import FakeSession
    from scholarpulse.app import Worker
    from scholarpulse.config import HttpConfig
    from scholarpulse.judge import Judge
    from scholarpulse.pipeline import Services
    from scholarpulse.sources.http import HttpClient

    ollama = FakeOllama()
    http = HttpClient(HttpConfig(retries=0), cfg.user_agent, db, session=FakeSession({}), sleep=lambda s: None)
    w = Worker(Services(cfg, db, http, TopicEmbedder(), Judge(ollama, cfg), ollama))
    w.run_once(now=NOW)
    st = w.status()
    assert st["busy"] is False and st["ai"] == "ok"
    assert st["last_cycle"].startswith("2025-01-07") and st["next_cycle"] > st["last_cycle"]
