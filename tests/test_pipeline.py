from datetime import datetime, timedelta, timezone

import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes, make_config
from fakes import FakeOllama, TopicEmbedder
from scholarpulse.config import HttpConfig
from scholarpulse.db import Database
from scholarpulse.judge import Judge
from scholarpulse.pipeline import Services, run_cycle
from scholarpulse.publish import list_items
from scholarpulse.runtime import AlreadyRunning, SingleInstanceLock
from scholarpulse.sources.http import HttpClient

T0 = datetime(2025, 1, 7, 8, 0, tzinfo=timezone.utc)

NEW_ARXIV = b"""<?xml version='1.0' encoding='UTF-8'?>
<rss xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0"><channel>
<title>cs.AI</title><link>http://rss.arxiv.org/rss/cs.AI</link><description>x</description>
<item><title>Retrieval agents that plan</title><link>https://arxiv.org/abs/2501.07777</link>
<description>arXiv:2501.07777v1 Announce Type: new
Abstract: An agent agent paper about retrieval augmented language agents.</description>
<guid isPermaLink="false">oai:arXiv.org:2501.07777v1</guid><arxiv:announce_type>new</arxiv:announce_type>
<dc:creator>A</dc:creator></item>
<item><title>Speech corpus release</title><link>https://arxiv.org/abs/2501.08888</link>
<description>arXiv:2501.08888v1 Announce Type: new
Abstract: speech speech dataset.</description>
<guid isPermaLink="false">oai:arXiv.org:2501.08888v1</guid><arxiv:announce_type>new</arxiv:announce_type>
<dc:creator>B</dc:creator></item>
</channel></rss>"""

VERDICT = {"score": 9, "urgent": False, "category": "paper",
           "reason": "Core to your agent work.", "summary": "Agents that plan with retrieval."}


def routes(arxiv=None):
    return {
        "https://rss.arxiv.org/rss/cs.AI": FakeResponse(200, arxiv or fixture_bytes("arxiv_rss.xml")),
        "https://rss.arxiv.org/rss/cs.LG": FakeResponse(200, arxiv or fixture_bytes("arxiv_rss.xml")),
        "https://huggingface.co/api/daily_papers": FakeResponse(200, fixture_bytes("hf_daily.json")),
        "https://hnrss.org/frontpage?points=100": FakeResponse(200, fixture_bytes("hnrss.xml")),
        "https://lab.example.com/feed.xml": FakeResponse(200, fixture_bytes("atom_blog.xml")),
        "https://raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/AI/exconf.yml":
            FakeResponse(200, fixture_bytes("ccf_conf.yml")),
    }


def services(cfg, db, session, ollama=None):
    http = HttpClient(HttpConfig(retries=0), cfg.user_agent, db, session=session, sleep=lambda s: None)
    ollama = ollama or FakeOllama([VERDICT] * 50)
    return Services(cfg, db, http, TopicEmbedder(), Judge(ollama, cfg), ollama)


def titles(db, cfg, now):
    return [i["title"] for i in list_items(db, cfg, now=now)]


def test_first_run_shows_only_initial_picks(cfg, db):
    svc = services(cfg, db, FakeSession(routes()))
    rep = run_cycle(svc, now=T0)
    shown = titles(db, cfg, T0)
    assert 0 < len(shown) <= cfg.pipeline.initial_items
    assert rep.stages["initial"] == len(shown)
    # every other baseline item is skipped, nothing is left half-way
    pending = db.query("SELECT sp.state FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
                       "WHERE s.baseline=1 AND sp.state NOT IN ('skipped','shown')")
    assert pending == []
    # the same feeds again add nothing
    run_cycle(svc, now=T0 + timedelta(hours=7), force=True)
    assert len(titles(db, cfg, T0 + timedelta(hours=7))) == len(shown)


def test_new_items_after_first_run_appear_once(cfg, db):
    session = FakeSession(routes())
    svc = services(cfg, db, session)
    run_cycle(svc, now=T0)
    session.routes["https://rss.arxiv.org/rss/cs.AI"] = [FakeResponse(200, NEW_ARXIV)]
    rep = run_cycle(svc, now=T0 + timedelta(hours=7), force=True)
    shown = titles(db, cfg, T0 + timedelta(hours=7))
    assert "Retrieval agents that plan" in shown
    assert "Speech corpus release" not in shown  # below the interest threshold
    assert len(rep.new_ids) == 1
    run_cycle(svc, now=T0 + timedelta(hours=14), force=True)
    assert titles(db, cfg, T0 + timedelta(hours=14)).count("Retrieval agents that plan") == 1


def test_low_llm_score_is_not_shown(cfg, db):
    session = FakeSession(routes())
    svc = services(cfg, db, session, ollama=FakeOllama([VERDICT] * 20))
    run_cycle(svc, now=T0)
    svc.judge = Judge(FakeOllama([dict(VERDICT, score=3)] * 5), cfg)
    session.routes["https://rss.arxiv.org/rss/cs.AI"] = [FakeResponse(200, NEW_ARXIV)]
    rep = run_cycle(svc, now=T0 + timedelta(hours=7), force=True)
    assert rep.new_ids == []
    row = db.query_one("SELECT sp.state, sp.skip_reason FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
                       "WHERE s.title='Retrieval agents that plan'")
    assert (row["state"], row["skip_reason"]) == ("skipped", "low_score")


def test_crash_mid_judge_resumes(cfg, db, monkeypatch):
    session = FakeSession(routes())
    svc = services(cfg, db, session)
    run_cycle(svc, now=T0)
    session.routes["https://rss.arxiv.org/rss/cs.AI"] = [FakeResponse(200, NEW_ARXIV)]

    import scholarpulse.pipeline as pl

    real = pl.judge_profile

    def crash(*a, **k):
        raise RuntimeError("power cut")

    monkeypatch.setattr(pl, "judge_profile", crash)
    rep = run_cycle(svc, now=T0 + timedelta(hours=7), force=True)
    assert any("power cut" in e for e in rep.errors)
    row = db.query_one("SELECT sp.state FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
                       "WHERE s.title='Retrieval agents that plan'")
    assert row["state"] == "prefiltered"

    monkeypatch.setattr(pl, "judge_profile", real)
    rep = run_cycle(svc, now=T0 + timedelta(hours=8))
    assert len(rep.new_ids) == 1
    assert titles(db, cfg, T0 + timedelta(hours=8)).count("Retrieval agents that plan") == 1


def test_state_survives_reopen(tmp_path):
    cfg = make_config(tmp_path)
    db = Database(tmp_path / "x.db")
    run_cycle(services(cfg, db, FakeSession(routes())), now=T0)
    n = len(titles(db, cfg, T0))
    db.close()
    db2 = Database(tmp_path / "x.db")
    assert db2.query_one("PRAGMA journal_mode")[0] == "wal"
    assert len(titles(db2, cfg, T0)) == n


def test_old_schema_is_refused(tmp_path):
    db = Database(tmp_path / "old.db")
    db.set_meta("schema_version", "1")
    db.close()
    with pytest.raises(RuntimeError, match="older ScholarPulse"):
        Database(tmp_path / "old.db")


def test_ollama_down_keeps_items_for_later(cfg, db):
    session = FakeSession(routes())
    svc = services(cfg, db, session)
    run_cycle(svc, now=T0)

    class DownEmbedder(TopicEmbedder):
        def embed_documents(self, texts):
            from scholarpulse.ollama import OllamaUnavailable
            raise OllamaUnavailable("connection refused")

    svc.embedder = DownEmbedder()
    session.routes["https://rss.arxiv.org/rss/cs.AI"] = [FakeResponse(200, NEW_ARXIV)]
    rep = run_cycle(svc, now=T0 + timedelta(hours=7), force=True)
    assert any("connection refused" in e for e in rep.errors)
    assert db.query_one("SELECT COUNT(*) n FROM stories WHERE embedded_at IS NULL")["n"] == 2
    svc.embedder = TopicEmbedder()
    run_cycle(svc, now=T0 + timedelta(hours=8))
    assert "Retrieval agents that plan" in titles(db, cfg, T0 + timedelta(hours=8))


def test_single_instance_lock(tmp_path):
    a = SingleInstanceLock(tmp_path / "x.lock")
    a.acquire()
    with pytest.raises(AlreadyRunning):
        SingleInstanceLock(tmp_path / "x.lock").acquire()
    a.release()
    with SingleInstanceLock(tmp_path / "x.lock"):
        pass
