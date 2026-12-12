"""Export items for hand-labelling and evaluate three relevance methods.

Methods compared on the labelled items:
  (a) keyword   - share of an interest's keywords found in title+summary
  (b) embedding - prefilter score >= threshold (what the pipeline uses to pick candidates)
  (c) emb+llm   - passes (b) AND the LLM judge's score >= min_score
Reported: precision, recall, F1, average latency per item.
"""
from __future__ import annotations

import csv
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Callable

from scholarpulse.config import AppConfig
from scholarpulse.db import Database, iso, utcnow
from scholarpulse.embeddings import Embedder, story_text
from scholarpulse.judge import Judge
from scholarpulse.publish import label_for
from scholarpulse.prefilter import ProfileScorer, score_story
from scholarpulse.textutil import tokens

log = logging.getLogger(__name__)

EXPORT_COLUMNS = ["id", "relevant", "title", "category", "sources", "url",
                  "prefilter_score", "llm_score", "state", "created_at"]


def export_csv(db: Database, cfg: AppConfig, days: int, path: Path) -> int:
    since = iso(utcnow() - timedelta(days=days))
    rows = db.query(
        "SELECT s.id, sp.profile, s.title, s.category, s.url, sp.prefilter_score, sp.score, sp.state, "
        "s.created_at FROM story_profile sp JOIN stories s ON s.id=sp.story_id "
        "WHERE s.created_at>=? AND s.baseline=0 ORDER BY sp.profile, s.id",
        (since,),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:  # BOM: opens cleanly in Excel
        w = csv.writer(fh)
        w.writerow(EXPORT_COLUMNS)
        for r in rows:
            groups = [g["source_group"] for g in db.query(
                "SELECT DISTINCT source_group FROM items WHERE story_id=?", (r["id"],))]
            w.writerow([r["id"], "", r["title"], r["category"],
                        "; ".join(label_for(g) for g in groups), r["url"],
                        "" if r["prefilter_score"] is None else f"{r['prefilter_score']:.4f}",
                        "" if r["score"] is None else r["score"], r["state"], r["created_at"]])
    return len(rows)


# -- keyword baseline -------------------------------------------------------------------

def _stem(t: str) -> str:
    for suf in ("ing", "es", "s"):
        if t.endswith(suf) and len(t) - len(suf) >= 4:
            return t[: -len(suf)]
    return t


def keyword_score(text: str, interests: list[str]) -> float:
    words = {_stem(t) for t in tokens(text)}
    best = 0.0
    for interest in interests:
        kws = {_stem(t) for t in tokens(interest)}
        if kws:
            best = max(best, len(kws & words) / len(kws))
    return best


# -- metrics ------------------------------------------------------------------------------

@dataclass
class MethodResult:
    name: str
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0
    latencies: list[float] = field(default_factory=list)

    def add(self, predicted: bool, actual: bool, latency: float) -> None:
        if predicted and actual:
            self.tp += 1
        elif predicted:
            self.fp += 1
        elif actual:
            self.fn += 1
        else:
            self.tn += 1
        self.latencies.append(latency)

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def avg_latency_ms(self) -> float:
        return 1000 * sum(self.latencies) / len(self.latencies) if self.latencies else 0.0


def load_labels(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        rel = (r.get("relevant") or "").strip()
        if rel not in ("0", "1"):
            continue  # unlabelled rows are ignored
        out.append({"id": int(r["id"]), "profile": (r.get("profile") or "").strip(), "relevant": rel == "1",
                    "title": r.get("title", ""), "text": r.get("text", "")})
    return out


def run_eval(
    db: Database,
    cfg: AppConfig,
    labels_path: Path,
    out_dir: Path,
    embedder: Embedder,
    judge: Judge | None,
    use_cache: bool = False,
    keyword_threshold: float = 0.5,
    printer: Callable[[str], None] = print,
) -> list[MethodResult]:
    labels = load_labels(labels_path)
    if not labels:
        raise ValueError(f"no labelled rows (relevant = 0 or 1) in {labels_path}")
    methods = {k: MethodResult(k) for k in ("keyword", "embedding", "embedding+llm")}
    scorers: dict[str, ProfileScorer] = {}
    pred_rows = []
    for n, lab in enumerate(labels, 1):
        profile = cfg.profile(lab["profile"])
        story = db.query_one("SELECT * FROM stories WHERE id=?", (lab["id"],))
        if story is None:
            log.warning("story %s not in the database; skipped", lab["id"])
            continue
        scorer = scorers.get(profile.name)
        if scorer is None:
            scorer = scorers[profile.name] = ProfileScorer(db, cfg, profile, embedder)
        interests = list(scorer.interests)
        text = story_text(story["title"], story["summary"], cfg.pipeline.embed_text_chars)

        t0 = time.perf_counter()
        kw = keyword_score(text, interests)
        kw_pred = kw >= keyword_threshold
        methods["keyword"].add(kw_pred, lab["relevant"], time.perf_counter() - t0)

        t0 = time.perf_counter()
        vec = embedder.embed_documents([text])[0]
        rel = score_story(vec, scorer.interests, story["upvotes"], story["points"], story["source_count"])
        emb_latency = time.perf_counter() - t0
        emb_pred = rel.score >= scorer.threshold
        methods["embedding"].add(emb_pred, lab["relevant"], emb_latency)

        llm_score = None
        llm_latency = 0.0
        if emb_pred:
            cached = db.query_one(
                "SELECT score, judge_latency FROM story_profile WHERE story_id=? AND profile=? "
                "AND judge_mode='llm'", (story["id"], profile.name)) if use_cache else None
            if cached is not None and cached["score"] is not None:
                llm_score, llm_latency = cached["score"], cached["judge_latency"] or 0.0
            elif judge is not None:
                srcs = [label_for(g["source_group"]) for g in db.query(
                    "SELECT DISTINCT source_group FROM items WHERE story_id=?", (story["id"],))]
                j = judge.judge(profile, interests, story, srcs, rel.score, rel.matched_interest, scorer.threshold)
                llm_score, llm_latency = j.score, j.latency
        llm_pred = emb_pred and llm_score is not None and llm_score >= profile.min_score
        methods["embedding+llm"].add(llm_pred, lab["relevant"], emb_latency + llm_latency)
        pred_rows.append([story["id"], profile.name, int(lab["relevant"]), f"{kw:.3f}", int(kw_pred),
                          f"{rel.score:.4f}", int(emb_pred), "" if llm_score is None else llm_score, int(llm_pred)])
        if n % 10 == 0:
            printer(f"  evaluated {n}/{len(labels)}")

    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "eval_predictions.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "profile", "relevant", "keyword_score", "keyword_pred", "embedding_score",
                    "embedding_pred", "llm_score", "llm_pred"])
        w.writerows(pred_rows)
    results = list(methods.values())
    with (out_dir / "eval_results.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["method", "precision", "recall", "f1", "avg_latency_ms", "tp", "fp", "fn", "tn"])
        for m in results:
            w.writerow([m.name, f"{m.precision:.4f}", f"{m.recall:.4f}", f"{m.f1:.4f}",
                        f"{m.avg_latency_ms:.1f}", m.tp, m.fp, m.fn, m.tn])
    plot_results(results, out_dir / "eval_chart.png", embedder_name=embedder.model_name)
    return results


def plot_results(results: list[MethodResult], path: Path, embedder_name: str = "") -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = [m.name for m in results]
    metrics = {"Precision": [m.precision for m in results], "Recall": [m.recall for m in results],
               "F1": [m.f1 for m in results]}
    colors = {"Precision": "#4C78A8", "Recall": "#F58518", "F1": "#54A24B"}
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.2), gridspec_kw={"width_ratios": [3, 2]})
    width = 0.26
    for i, (label, vals) in enumerate(metrics.items()):
        xs = [x + (i - 1) * width for x in range(len(names))]
        bars = ax1.bar(xs, vals, width, label=label, color=colors[label])
        for b, v in zip(bars, vals):
            ax1.text(b.get_x() + b.get_width() / 2, v + 0.01, f"{v:.2f}", ha="center", va="bottom", fontsize=8)
    ax1.set_xticks(range(len(names)), names)
    ax1.set_ylim(0, 1.1)
    ax1.set_ylabel("score")
    ax1.set_title("Relevance quality")
    ax1.legend(frameon=False, ncols=3, loc="upper left")
    ax1.spines[["top", "right"]].set_visible(False)
    lat = [m.avg_latency_ms for m in results]
    bars = ax2.bar(names, lat, color="#9D755D")
    for b, v in zip(bars, lat):
        ax2.text(b.get_x() + b.get_width() / 2, v, f"{v:.0f} ms", ha="center", va="bottom", fontsize=8)
    ax2.set_ylabel("ms per item (average)")
    ax2.set_title("Latency")
    ax2.spines[["top", "right"]].set_visible(False)
    if embedder_name:
        fig.suptitle(f"ScholarPulse evaluation (embeddings: {embedder_name})", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
