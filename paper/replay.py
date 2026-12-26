"""Run from the repository root with python -m paper.replay."""
import csv
import math
import sqlite3
import sys
from pathlib import Path

from scholarpulse.db import unpack_vector
from scholarpulse.prefilter import score_story


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "data/scholarpulse.db")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        models = db.execute("SELECT DISTINCT embedding_model FROM stories").fetchall()
        assert len(models) == 1 and models[0][0].endswith("nomic-embed-text-v1.5-GGUF:Q4_K_M")
        interests = {t: unpack_vector(v) for t, v in db.execute(
            "SELECT text, embedding FROM interest_embeddings WHERE model=?", models[0])}
        assert len(interests) == 5
        scores = []
        for sid, blob, up, pts, sources in db.execute(
                "SELECT id,embedding,upvotes,points,source_count FROM stories ORDER BY id"):
            vec = unpack_vector(blob)
            assert len(vec) == 768 and abs(math.hypot(*vec)-1) < 0.001
            rel = score_story(vec, interests, up, pts, sources)
            scores.append((sid, rel.interest_sim, rel.score))
    assert len(scores) == 2994
    assert all(len(v) == 768 and abs(math.hypot(*v)-1) < 0.001 for v in interests.values())
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(["threshold","cosine","boosted","extra","cosine_top20","boosted_top20","shared_top20"])
    for threshold in (0.50, 0.55, 0.60, 0.65, 0.70):
        ranks = [[r[0] for r in sorted(scores, key=lambda x: (-x[j], x[0]))
                  if r[j] >= threshold] for j in (1, 2)]
        a, b = ranks
        out.writerow([f"{threshold:.2f}",len(a),len(b),len(set(b)-set(a)),
                      len(a[:20]),len(b[:20]),len(set(a[:20]) & set(b[:20]))])


if __name__ == "__main__":
    main()
