from datetime import timedelta

from conftest import NOW, make_config
from fakes import TopicEmbedder
from scholarpulse.collector import ingest_items
from scholarpulse.embeddings import HashingEmbedder, embed_pending
from scholarpulse.prefilter import popularity_boost, prefilter_profile
from scholarpulse.sources.base import RawItem


def item(title, summary="", source="blog", group=None, url=None, category="paper", **kw):
    slug = title.lower().replace(" ", "-")
    return RawItem(source=source, source_group=group or source, guid=f"{source}:{slug}", title=title,
                   url=url or f"https://{source}.example.com/{slug}", category=category, summary=summary, **kw)


def states(db, profile):
    return {r["title"]: (r["state"], r["skip_reason"]) for r in db.query(
        "SELECT s.title, sp.state, sp.skip_reason FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
        "WHERE sp.profile=?", (profile,))}


def test_hashing_embedder_is_normalized_and_deterministic():
    e = HashingEmbedder()
    a, b = e.embed_documents(["Protein design with diffusion", "Protein design with diffusion"])
    assert abs(sum(x * x for x in a) - 1.0) < 1e-6
    assert a == b


def test_semantic_dedupe_merges_within_window(cfg, db):
    emb = TopicEmbedder()
    ingest_items(db, cfg, [item("New agent benchmark", "agent agent", source="mitnews")], False, now=NOW)
    embed_pending(db, cfg, emb, now=NOW)
    ingest_items(db, cfg, [item("Lab releases agent benchmark", "agent", source="labblog")], False,
                 now=NOW + timedelta(hours=3))
    stats = embed_pending(db, cfg, emb, now=NOW + timedelta(hours=3))
    assert stats["merged"] == 1
    stories = db.query("SELECT * FROM stories")
    assert len(stories) == 1 and stories[0]["source_count"] == 2
    assert db.query_one("SELECT COUNT(*) n FROM items WHERE story_id=?", (stories[0]["id"],))["n"] == 2
    # the dropped story left no per-profile rows behind
    assert db.query_one("SELECT COUNT(*) n FROM story_profile WHERE story_id<>?", (stories[0]["id"],))["n"] == 0


def test_semantic_dedupe_respects_window_and_distinct_arxiv_ids(cfg, db):
    emb = TopicEmbedder()
    ingest_items(db, cfg, [item("Agent paper one", "agent", arxiv_id="2501.00001")], False, now=NOW)
    embed_pending(db, cfg, emb, now=NOW)
    ingest_items(db, cfg, [item("Agent paper two", "agent", arxiv_id="2501.00002")], False, now=NOW)
    assert embed_pending(db, cfg, emb, now=NOW)["merged"] == 0
    later = NOW + timedelta(days=8)
    ingest_items(db, cfg, [item("Old agent topic again", "agent")], False, now=later)
    assert embed_pending(db, cfg, emb, now=later)["merged"] == 0
    assert db.query_one("SELECT COUNT(*) n FROM stories")["n"] == 3


def test_deadline_items_never_semantically_merged(cfg, db):
    emb = TopicEmbedder()
    a = item("AAAI deadline in 30 days", "agent conf", category="deadline", source="dl")
    b = item("AAAI deadline in 7 days", "agent conf", category="deadline", source="dl")
    ingest_items(db, cfg, [a, b], False, now=NOW)
    assert embed_pending(db, cfg, emb, now=NOW)["merged"] == 0


def _setup(cfg, db, items, baseline=False):
    ingest_items(db, cfg, items, baseline, now=NOW)
    embed_pending(db, cfg, TopicEmbedder(), now=NOW)


def test_prefilter_threshold_and_baseline(cfg, db):
    _setup(cfg, db, [item("Old protein work", "protein")], baseline=True)
    _setup(cfg, db, [item("Agent planning", "agent"), item("Quantum chips", "quantum chip")])
    prefilter_profile(db, cfg, cfg.profile("prof"), TopicEmbedder(), now=NOW)
    st = states(db, "prof")
    assert st["Old protein work"] == ("skipped", "baseline")
    assert st["Agent planning"] == ("prefiltered", None)
    assert st["Quantum chips"] == ("skipped", "below_prefilter")
    row = db.query_one("SELECT prefilter_score, matched_interest FROM story_profile sp JOIN stories s "
                       "ON s.id=sp.story_id WHERE s.title='Agent planning' AND profile='prof'")
    assert row["prefilter_score"] > 0.9
    assert row["matched_interest"] == "retrieval augmented language agents"


def test_prefilter_cap_keeps_fresh_overflow_waiting(tmp_path, db):
    cfg = make_config(tmp_path, pipeline={"max_candidates_per_cycle": 1})
    # distinct arXiv ids keep near-identical papers from being merged
    _setup(cfg, db, [item("Agent A", "agent", arxiv_id="2501.1"), item("Agent B", "agent agent", arxiv_id="2501.2"),
                     item("Agent C", "agent", arxiv_id="2501.3")])
    stats = prefilter_profile(db, cfg, cfg.profile("prof"), TopicEmbedder(), now=NOW)
    assert stats["candidates"] == 1 and stats["waiting"] == 2
    # two days later: one leftover gets its turn, the other is too old to keep competing
    stats = prefilter_profile(db, cfg, cfg.profile("prof"), TopicEmbedder(), now=NOW + timedelta(hours=49))
    assert stats["candidates"] == 1 and stats["over_cap"] == 1


def test_popularity_boost_is_small_and_monotonic():
    assert popularity_boost(0, 0, 1) == 0
    assert 0 < popularity_boost(10, 0, 1) < popularity_boost(100, 0, 1) <= 0.04
    assert popularity_boost(0, 500, 1) <= 0.04
    assert popularity_boost(0, 0, 3) == 0.06
    assert popularity_boost(10_000, 10_000, 9) <= 0.14 + 1e-9


def test_merge_reopens_story_skipped_below_threshold(cfg, db):
    emb = TopicEmbedder()
    _setup(cfg, db, [item("Quantum result", "quantum", arxiv_id="2501.11111")])
    prefilter_profile(db, cfg, cfg.profile("prof"), emb, now=NOW)
    assert states(db, "prof")["Quantum result"] == ("skipped", "below_prefilter")
    hn = item("Quantum result on HN", "", source="hn", url="https://arxiv.org/abs/2501.11111v2",
              arxiv_id="2501.11111", category="paper", points=400)
    ingest_items(db, cfg, [hn], False, now=NOW)
    assert states(db, "prof")["Quantum result"] == ("embedded", None)
