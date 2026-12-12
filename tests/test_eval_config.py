import csv
from pathlib import Path

import pytest

from conftest import NOW
from fakes import FakeOllama, TopicEmbedder
from scholarpulse.collector import ingest_items
from scholarpulse.config import config_from_dict, load_config
from scholarpulse.embeddings import embed_pending
from scholarpulse.evaluation import MethodResult, export_csv, keyword_score, run_eval
from scholarpulse.judge import Judge
from scholarpulse.sources import build_source
from scholarpulse.sources.base import RawItem

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads_with_all_sources():
    cfg = load_config(ROOT / "config.example.yaml")
    groups = {s.family for s in cfg.sources}
    assert len(groups) == 14  # 15 sources; the two HN entries share the 'hackernews' group
    assert len([s for s in cfg.sources if s.group == "arxiv"]) == 6
    assert cfg.source("arxiv_cs.CL").url == "https://rss.arxiv.org/rss/cs.CL"
    assert cfg.source("hn_api").fallback_for == "hn_frontpage"
    for s in cfg.sources:
        build_source(s)  # every entry maps to a plugin
    assert cfg.ui_url == "http://localhost:8765/"
    assert cfg.profiles == [cfg.reader] and cfg.reader.interests
    assert "contact:" in cfg.user_agent


def test_config_validation_errors():
    base = {"reader": {"interests": ["x"]}, "sources": []}
    config_from_dict(base)
    with pytest.raises(Exception):
        config_from_dict({**base, "reader": {"interests": ["  "]}})
    with pytest.raises(Exception):
        config_from_dict({**base, "reader": {"interests": ["x"], "min_score": 9, "highlight_score": 7}})
    with pytest.raises(Exception):
        config_from_dict({**base, "http": {"min_host_interval_seconds": 1}})


def test_keyword_score():
    assert keyword_score("Retrieval-augmented agents for planning", ["retrieval agents"]) == 1.0
    assert keyword_score("Protein folding", ["retrieval agents"]) == 0.0


def test_method_result_metrics():
    m = MethodResult("x")
    for pred, act in [(1, 1), (1, 0), (0, 1), (0, 0), (1, 1)]:
        m.add(bool(pred), bool(act), 0.01)
    assert m.precision == pytest.approx(2 / 3)
    assert m.recall == pytest.approx(2 / 3)
    assert m.f1 == pytest.approx(2 / 3)
    assert m.avg_latency_ms == pytest.approx(10.0)


def test_export_and_eval_end_to_end(cfg, db, tmp_path):
    texts = ["agent retrieval planning", "protein design diffusion", "quantum chip", "vision transformer",
             "agent tool use", "database index"]
    items = [RawItem(source="s", source_group="s", guid=f"e{i}", title=t, url=f"https://e.org/{i}",
                     category="paper", summary=t, arxiv_id=f"2501.{i}") for i, t in enumerate(texts)]
    ingest_items(db, cfg, items, False, now=NOW)
    embed_pending(db, cfg, TopicEmbedder(), now=NOW)
    out = tmp_path / "export.csv"
    import scholarpulse.evaluation as ev
    from datetime import timedelta
    n = export_csv(db, cfg, 36500, out)
    assert n == 6
    rows = list(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert rows[0].keys() >= {"id", "relevant", "title"}
    relevant = {"agent retrieval planning", "protein design diffusion", "agent tool use"}
    for r in rows:
        r["relevant"] = "1" if r["title"] in relevant else "0"
    labels = tmp_path / "labels.csv"
    with labels.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    judge = Judge(FakeOllama([{"score": 8, "urgent": False, "category": "paper",
                               "reason": "Relevant.", "summary": "Some summary text."}] * 20), cfg)
    results = run_eval(db, cfg, labels, tmp_path / "eval", TopicEmbedder(), judge, printer=lambda m: None)
    by = {m.name: m for m in results}
    assert set(by) == {"keyword", "embedding", "embedding+llm"}
    assert by["embedding"].recall == 1.0
    assert (tmp_path / "eval" / "eval_results.csv").exists()
    assert (tmp_path / "eval" / "eval_chart.png").stat().st_size > 10_000
    assert (tmp_path / "eval" / "eval_predictions.csv").exists()
