# How popularity changes the ScholarPulse shortlist

An offline study of 2,994 research stories

## Abstract

A research feed can admit exactly the same stories after a scoring change and still send different articles to its language model. We tested this distinction in ScholarPulse by replaying the prefilter on 2,994 stored story vectors and five interest vectors. At the configured cutoff of 0.55, both cosine similarity alone and similarity with popularity bonuses admitted 2,809 stories. Only 18 of their top 20 stories overlapped. Raising the cutoff to 0.70 reduced the boosted pool to 284 without changing the first 20. These results measure selection behavior for one archived profile. Human relevance labels would be needed to decide which list a reader prefers.

## 1. Why count both admissions and selections?

ScholarPulse collects research feeds, groups related entries into stories and ranks stories for a single reader. A local language model can then assess selected candidates and write short explanations. The example configuration limits the ordinary prefilter to 20 candidates per cycle [1]. A reader who tracks only how many items clear a threshold cannot see which items occupy those scarce positions.

Dense sentence representations allow the system to compare a story against several interests without running a language model for each pair [2]. The archived vectors carry a quantized Nomic Embed v1.5 model tag. The original Nomic report describes the model family [3]. This study reuses the saved vectors and makes no comparison between model versions.

## 2. Dataset and scope

The database at commit ba4895f contains 3,004 source entries grouped into 2,994 stories. Research blogs account for 2,503 stories, followed by 301 papers, 188 news items and two deadlines. We use stories as the unit of analysis so a second source does not automatically create a second candidate.

The replay puts all stories in one pool. In the application, 2,992 of these stories carry the initial baseline flag and would bypass ordinary prefiltering. Pooling lets us isolate scoring effects while holding inventory fixed. The resulting counts cannot be interpreted as daily notifications or actual model calls.

## 3. Scoring and experimental design

For each story, the replay computes the dot product of its normalized 768-dimensional vector with each of five normalized interest vectors. The largest of the five values defines the cosine-only score. The application adds three bonuses to that value [1].

The upvote bonus is 0.015 log10(1 + votes), capped at 0.04. The points bonus is 0.02 log10(1 + points / 100), also capped at 0.04. Each additional source group contributes 0.03 up to 0.06. The combined bonus can reach 0.14, so the final score should not be read as a probability.

We evaluated both scores at five inclusive cutoffs. Within each pool we sorted by descending score and then ascending story ID. We counted admissions, stories admitted only with bonuses and the intersection of the first 20 IDs. The replay uses the repository scoring function directly. It requires no network requests or model inference.

## 4. Results

| Cutoff | Cosine only | With bonuses | Extra admissions | Shared top 20 |
|---|---:|---:|---:|---:|
| 0.50 | 2,969 | 2,969 | 0 | 18 |
| 0.55 | 2,809 | 2,809 | 0 | 18 |
| 0.60 | 2,240 | 2,241 | 1 | 18 |
| 0.65 | 1,118 | 1,121 | 3 | 18 |
| 0.70 | 279 | 284 | 5 | 18 |

At 0.55 the boosted score admitted 93.8% of the pool. Because every bonus is nonnegative, equal admission counts imply identical admitted sets. Two stories still entered the boosted shortlist at the expense of two others. This is a change in membership, even before considering changes in rank among the 18 shared stories.

The boosted pool shrank by 2,525 stories between 0.55 and 0.70. Even the smallest pool exceeded the 20 available places. With fixed scores and tie handling, removing stories below the twentieth score cannot change the first 20. The cutoff can still affect later cycles when the backlog competes for remaining places.

## 5. Implications for evaluation

The two controls answer different questions. The cutoff determines how many stories remain eligible. The bonus changes which eligible stories rank highest. A useful dashboard for developers would show both counts and the identities of stories displaced by each scoring change.

Nine stories had positive upvotes, one had positive points and ten appeared in multiple source groups. These groups may overlap. The scarcity of these signals and the large share of blog posts limit generalization. A busier news feed or a reader with narrower interests could yield a different result.

A follow-up experiment should collect successive time windows and retain decisions from both ranking methods. A reader could label a shuffled union of the two shortlists without seeing scores or method names. Sampling rejected stories as well would allow an estimate of missed relevant material. A separate held-out period would help distinguish threshold tuning from evaluation.

## 6. Conclusion

In this archive, popularity changed two of the first 20 selections at the default cutoff while leaving the admitted pool unchanged. Logging shortlist membership alongside admission counts would reveal changes that a volume-only evaluation misses. The effect on reader satisfaction remains open.

## Reproduction

Use the repository snapshot at ba4895f and the accompanying replay script. From the repository root, run python -m paper.replay after installing requirements.txt. The companion CSV records both pool sizes and shortlist overlap. The database is opened read-only. See the accompanying instructions for the snapshot checksum.

## References

[1] ScholarPulse. Source snapshot ba4895f. See prefilter.py, embeddings.py, config.example.yaml and the archived SQLite database. https://github.com/behdad-bahadivand-chegini/ScholarPulse/tree/ba4895f

[2] N. Reimers and I. Gurevych (2019). Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks. EMNLP-IJCNLP. https://aclanthology.org/D19-1410/

[3] Z. Nussbaum, J. X. Morris, B. Duderstadt and A. Mulyar (2024). Nomic Embed: Training a Reproducible Long Context Text Embedder. https://arxiv.org/abs/2402.01613
