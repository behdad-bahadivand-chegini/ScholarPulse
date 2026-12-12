from datetime import datetime, timedelta, timezone

import pytest

from conftest import NOW, fixture_bytes
from scholarpulse.config import SourceConfig
from scholarpulse.sources import ParseError, build_source
from scholarpulse.sources.yaml_github import ConferenceDeadlinesSource, parse_tz


def src(**kw):
    base = {"name": "s", "type": "rss", "url": "https://example.com/feed", "category": "news"}
    base.update(kw)
    return build_source(SourceConfig(**base))


def test_arxiv_rss_keeps_new_and_cross_only():
    s = src(name="arxiv_cs.AI", url="https://rss.arxiv.org/rss/cs.AI", category="paper", parser="arxiv",
            options={"arxiv_category": "cs.AI"})
    items = s.parse(fixture_bytes("arxiv_rss.xml"), NOW)
    assert [i.arxiv_id for i in items] == ["2501.00001", "2501.00002"]
    first = items[0]
    assert first.guid == "arxiv:2501.00001"
    assert first.url == "https://arxiv.org/abs/2501.00001"
    assert first.authors == "Ada Example, Bo Sample"
    assert first.summary.startswith("We study retrieval-augmented")
    assert "Announce Type" not in first.summary and "Abstract:" not in first.summary
    assert first.extra["announce_type"] == "new"
    assert items[1].extra["announce_type"] == "cross"
    assert first.published_at is not None


def test_rss10_rdf_nature():
    items = src(name="nature").parse(fixture_bytes("nature_rdf.xml"), NOW)
    assert len(items) == 2
    assert items[0].title == "Quantum error correction below threshold"
    assert "surface code" in items[0].summary
    assert "<" not in items[0].summary
    assert items[1].title == "How AI is changing peer review & publishing"
    assert items[1].summary == "Editors weigh the risks of large language models."


def test_atom_feed_strips_html_and_scripts():
    items = src(name="lab", category="research_blog").parse(fixture_bytes("atom_blog.xml"), NOW)
    assert len(items) == 2
    assert items[0].title == "Scaling reasoning in small models"
    assert items[0].summary == "We show that small models can reason."
    assert items[0].authors == "Lab Team"
    assert items[0].published_at == datetime(2025, 1, 7, 9, 0, tzinfo=timezone.utc)
    assert items[1].summary == "Ten thousand hours of multilingual speech."


def test_rss2_generic_skips_untitled():
    items = src().parse(fixture_bytes("rss2_news.xml"), NOW)
    assert len(items) == 1
    assert items[0].summary == "Chipmakers are racing & spending billions. Read more."
    assert items[0].guid == "https://www.technologyreview.example/?p=1001"


def test_hnrss_points_and_arxiv_link():
    items = src(name="hn", url="https://hnrss.org/frontpage?points=100", parser="hnrss").parse(
        fixture_bytes("hnrss.xml"), NOW)
    assert [i.points for i in items] == [250, 130]
    assert items[0].arxiv_id == "2501.00001"
    assert items[0].guid == "https://news.ycombinator.com/item?id=42000001"
    assert "Points" not in items[0].summary


def test_hf_daily_json():
    s = src(name="hf", type="json_api", url="https://huggingface.co/api/daily_papers", category="paper",
            parser="hf_daily")
    items = s.parse(fixture_bytes("hf_daily.json"), NOW)
    assert len(items) == 2
    assert items[0].arxiv_id == "2501.00001"
    assert items[0].url == "https://arxiv.org/abs/2501.00001"
    assert items[0].upvotes == 42
    assert items[1].upvotes == 7
    assert items[0].authors == "Ada Example, Bo Sample"


def test_hf_daily_rejects_non_list():
    s = src(name="hf", type="json_api", url="https://huggingface.co/api/daily_papers", category="paper",
            parser="hf_daily")
    with pytest.raises(ParseError):
        s.parse(b'{"error": "x"}', NOW)


def test_hn_api_items_filtering():
    s = src(name="hn_api", type="json_api", url="https://hacker-news.firebaseio.com/v0/topstories.json",
            parser="hn_firebase")
    items = s.parse(fixture_bytes("hn_items.json"), NOW)
    assert [i.title for i in items] == ["Sparse Retrieval Agents for Long-Horizon Planning",
                                        "Ask HN: How do you read papers?"]
    assert items[0].guid == "https://news.ycombinator.com/item?id=42000001"
    assert items[1].url == "https://news.ycombinator.com/item?id=42000003"
    assert items[1].summary == "Curious & asking."
    assert s.item_url(5) == "https://hacker-news.firebaseio.com/v0/item/5.json"


def test_invalid_feed_raises():
    with pytest.raises(ParseError):
        src().parse(b"this is not xml at all {", NOW)


def _deadline_source():
    return build_source(SourceConfig(
        name="dl", type="yaml_github", category="deadline",
        url="https://raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/{file}",
        options={"files": ["AI/exconf.yml"]}))


def test_deadline_windows_and_urgency():
    s = _deadline_source()
    assert isinstance(s, ConferenceDeadlinesSource)
    content = fixture_bytes("ccf_conf.yml")
    # paper deadline 2025-02-08 23:59:59 UTC-12 == 2025-02-09 11:59:59 UTC
    deadline = datetime(2025, 2, 9, 11, 59, 59, tzinfo=timezone.utc)

    far = s.parse(content, deadline - timedelta(days=45))
    assert far == []

    d30 = s.parse(content, deadline - timedelta(days=20))
    paper = [i for i in d30 if i.extra["kind"] == "paper"]
    assert len(paper) == 1 and paper[0].extra["window_days"] == 30
    assert not paper[0].urgent_hint
    assert "in 20 days" in paper[0].title
    # Tehran is UTC+03:30 -> 15:29
    assert "2025-02-09 15:29 Tehran time" in paper[0].summary
    assert paper[0].dedupe_by_url is False

    d7 = [i for i in s.parse(content, deadline - timedelta(days=5)) if i.extra["kind"] == "paper"]
    assert d7[0].extra["window_days"] == 7 and d7[0].urgent_hint

    d2 = [i for i in s.parse(content, deadline - timedelta(hours=30)) if i.extra["kind"] == "paper"]
    assert d2[0].extra["window_days"] == 2 and d2[0].urgent_hint
    assert len({paper[0].guid, d7[0].guid, d2[0].guid}) == 3

    assert s.parse(content, deadline + timedelta(minutes=1)) == []


def test_deadline_abstract_reminder_and_tbd():
    s = _deadline_source()
    abstract_due = datetime(2025, 2, 2, 11, 59, 59, tzinfo=timezone.utc)
    items = s.parse(fixture_bytes("ccf_conf.yml"), abstract_due - timedelta(days=1))
    kinds = sorted(i.extra["kind"] for i in items)
    assert kinds == ["abstract", "paper"]  # TBD deadline ignored


def test_parse_tz():
    assert parse_tz("UTC-12").utcoffset(None) == timedelta(hours=-12)
    assert parse_tz("UTC+8").utcoffset(None) == timedelta(hours=8)
    assert parse_tz("AoE").utcoffset(None) == timedelta(hours=-12)
    assert parse_tz("UTC").utcoffset(None) == timedelta(0)
