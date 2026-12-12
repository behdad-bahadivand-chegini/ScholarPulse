from datetime import timedelta

from conftest import NOW, FakeResponse, FakeSession, fixture_bytes, make_config
from scholarpulse import collector
from scholarpulse.collector import collect, ingest_items, is_due
from scholarpulse.dedupe import canonical_url, extract_arxiv_id, story_links
from scholarpulse.sources import build_source
from scholarpulse.sources.http import HttpClient


def test_canonical_url():
    assert canonical_url("http://www.Example.com/a/b/?utm_source=rss&x=2&a=1#frag") == "https://example.com/a/b?a=1&x=2"
    assert canonical_url("https://example.com") == "https://example.com/"


def test_extract_arxiv_id_ignores_version():
    assert extract_arxiv_id("https://arxiv.org/abs/2501.00001v3") == "2501.00001"
    assert extract_arxiv_id("https://arxiv.org/pdf/2501.12345v1.pdf") == "2501.12345"
    assert extract_arxiv_id("https://huggingface.co/papers/2501.00099") == "2501.00099"
    assert extract_arxiv_id("oai:arXiv.org:2501.00001v1") == "2501.00001"
    assert extract_arxiv_id("https://example.com/2501.00001") is None
    assert extract_arxiv_id("https://arxiv.org/abs/hep-th/9901001v2") == "hep-th/9901001"


def _parse(cfg, name, fixture):
    return build_source(cfg.source(name)).parse(fixture_bytes(fixture), NOW)


def test_exact_dedupe_merges_arxiv_hf_and_hn(cfg, db):
    a = ingest_items(db, cfg, _parse(cfg, "arxiv_cs.AI", "arxiv_rss.xml"), baseline=False, now=NOW)
    assert a.new_stories == 2
    # the same paper cross-listed in cs.LG: same arXiv group, no extra boost
    lg = _parse(cfg, "arxiv_cs.LG", "arxiv_rss.xml")
    s = ingest_items(db, cfg, lg, baseline=False, now=NOW)
    assert s.new_stories == 0 and s.merged == 2
    h = ingest_items(db, cfg, _parse(cfg, "hf_daily", "hf_daily.json"), baseline=False, now=NOW)
    assert h.new_stories == 1 and h.merged == 1
    n = ingest_items(db, cfg, _parse(cfg, "hn_rss", "hnrss.xml"), baseline=False, now=NOW)
    assert n.new_stories == 1 and n.merged == 1

    story = db.query_one("SELECT * FROM stories WHERE arxiv_id='2501.00001'")
    assert story["source_count"] == 3  # arxiv, hf_daily, hackernews
    assert story["upvotes"] == 42 and story["points"] == 250
    links = story_links(db, story["id"])
    assert [l["source"] for l in links] == ["arxiv", "hf_daily", "hackernews"]
    assert db.query_one("SELECT COUNT(*) n FROM stories")["n"] == 4


def test_hn_rss_and_api_share_items(cfg, db):
    ingest_items(db, cfg, _parse(cfg, "hn_rss", "hnrss.xml"), baseline=False, now=NOW)
    api_items = build_source(cfg.source("hn_api")).parse(fixture_bytes("hn_items.json"), NOW)
    st = ingest_items(db, cfg, api_items, baseline=False, now=NOW)
    assert st.merged == 1  # same HN story reached through two paths
    story = db.query_one("SELECT * FROM stories WHERE arxiv_id='2501.00001'")
    assert story["source_count"] == 1  # same group "hackernews"


def test_ingest_is_idempotent_and_updates_popularity(cfg, db):
    items = _parse(cfg, "hf_daily", "hf_daily.json")
    ingest_items(db, cfg, items, baseline=False, now=NOW)
    items[0].upvotes = 99
    again = ingest_items(db, cfg, items, baseline=False, now=NOW)
    assert again.new_items == 0 and again.seen == 2
    assert db.query_one("SELECT upvotes FROM stories WHERE arxiv_id='2501.00001'")["upvotes"] == 99
    assert db.query_one("SELECT COUNT(*) n FROM items")["n"] == 2


def test_story_profile_rows_follow_profile_categories(cfg, db):
    ingest_items(db, cfg, _parse(cfg, "lab_blog", "atom_blog.xml"), baseline=False, now=NOW)
    rows = db.query("SELECT DISTINCT profile FROM story_profile")
    assert [r["profile"] for r in rows] == ["prof"]  # student has no research_blog


def test_deadline_reminders_never_merge_by_url(cfg, db):
    src = build_source(cfg.source("deadlines"))
    content = fixture_bytes("ccf_conf.yml")
    from datetime import datetime, timezone
    deadline = datetime(2025, 2, 9, 11, 59, 59, tzinfo=timezone.utc)
    ingest_items(db, cfg, src.parse(content, deadline - timedelta(days=20)), False, now=NOW)
    ingest_items(db, cfg, src.parse(content, deadline - timedelta(days=5)), False, now=NOW)
    n = db.query_one("SELECT COUNT(*) n FROM stories WHERE category='deadline'")["n"]
    # 20 days before: abstract + paper reminders; 5 days before: the abstract
    # deadline has passed, so only the 7-day paper reminder is new
    assert n == 3


def _http(db, session):
    from scholarpulse.config import HttpConfig
    return HttpClient(HttpConfig(retries=0), "ScholarPulse/1.0", db, session=session,
                      sleep=lambda s: None, rng=None)


def _routes():
    return {
        "https://rss.arxiv.org/rss/cs.AI": FakeResponse(200, fixture_bytes("arxiv_rss.xml")),
        "https://rss.arxiv.org/rss/cs.LG": FakeResponse(500),
        "https://huggingface.co/api/daily_papers": FakeResponse(200, fixture_bytes("hf_daily.json")),
        "https://hnrss.org/frontpage?points=100": FakeResponse(200, fixture_bytes("hnrss.xml")),
        "https://lab.example.com/feed.xml": FakeResponse(200, fixture_bytes("atom_blog.xml")),
        "https://raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/AI/exconf.yml":
            FakeResponse(200, fixture_bytes("ccf_conf.yml")),
    }


def test_collect_one_failing_source_does_not_stop_cycle(cfg, db):
    report = collect(db, cfg, _http(db, FakeSession(_routes())), now=NOW)
    assert "arxiv_cs.LG" in report.failed
    assert report.fetched["arxiv_cs.AI"] == 2
    assert report.fetched["hf_daily"] == 2
    assert "hn_api" not in report.fetched  # fallback idle while hn_rss is healthy
    h = collector.health_row(db, "arxiv_cs.LG")
    assert h["consecutive_failures"] == 1 and "500" in h["last_error"]


def test_first_fetch_of_a_source_is_baseline(cfg, db):
    collect(db, cfg, _http(db, FakeSession(_routes())), now=NOW)
    assert db.query_one("SELECT COUNT(*) n FROM stories WHERE baseline=0 AND category<>'deadline'")["n"] == 0
    # later fetches of the same source are not baseline
    routes = _routes()
    routes["https://lab.example.com/feed.xml"] = FakeResponse(200, fixture_bytes("rss2_news.xml"))
    collect(db, cfg, _http(db, FakeSession(routes)), now=NOW + timedelta(days=1), only=["lab_blog"])
    row = db.query_one("SELECT baseline FROM stories WHERE title='The race to build AI chips'")
    assert row["baseline"] == 0


def test_backoff_and_fallback_activation(tmp_path, db):
    cfg = make_config(tmp_path, pipeline={"source_failure_threshold": 2})
    routes = _routes()
    routes["https://hnrss.org/frontpage?points=100"] = FakeResponse(503)
    session = FakeSession(routes)
    report = collect(db, cfg, _http(db, session), now=NOW)
    # primary failed earlier in the same cycle -> the fallback was tried too
    assert "hn_rss" in report.failed and "hn_api" in report.failed

    hn = cfg.source("hn_rss")
    t = NOW
    for _ in range(3):
        collector.record_failure(db, "hn_rss", "x", 503, t)
    # 4 failures, threshold 2 -> factor 2**3 = 8
    assert collector.backoff_factor(cfg, 4) == 8
    assert not is_due(db, cfg, hn, t + timedelta(minutes=hn.interval_minutes * 7))[0]
    assert is_due(db, cfg, hn, t + timedelta(minutes=hn.interval_minutes * 8))[0]


def test_validators_saved_only_after_ingest(cfg, db, monkeypatch):
    routes = {"https://lab.example.com/feed.xml": FakeResponse(200, fixture_bytes("atom_blog.xml"), {"ETag": '"v1"'})}
    session = FakeSession(routes)
    http = _http(db, session)

    def boom(*a, **k):
        raise RuntimeError("crash during ingest")

    monkeypatch.setattr(collector, "ingest_items", boom)
    collect(db, cfg, http, now=NOW, only=["lab_blog"])
    assert db.query_one("SELECT * FROM http_cache") is None  # nothing lost: next run refetches fully
    monkeypatch.undo()
    collect(db, cfg, http, now=NOW + timedelta(hours=2), only=["lab_blog"])
    assert db.query_one("SELECT etag FROM http_cache")["etag"] == '"v1"'
    assert db.query_one("SELECT COUNT(*) n FROM items")["n"] == 2
