# Retrieval benchmarks: model, multilingual and query expansion (2026-12-05)

Offline, internal evaluation. Datasets: WANDS (Wayfair, MIT), ESCI (Amazon, Reddy et al. 2022) and TREC Product Search 2023. The owner decided that licence terms are not a blocker because the data is used for internal evaluation only and is never shown to customers; the files stay outside the repository. The embedding model is Arctic Embed 2.0 medium; "hybrid" is BM25 plus the model fused by reciprocal rank fusion (k=60, equal weights). Nothing was tuned unless stated. Scripts: `scripts/wands_embedding_benchmark.py`, `esci_pool_prepare.py`, `trec_pool_prepare.py`, `wands_query_expansion_benchmark.py`.

## Method and limits

- WANDS: all 480 queries over all 42,994 products. Gains Exact 1.0, Partial 0.5 (assumed).
- ESCI and TREC are scored over **pools**: a fixed-seed sample of test queries (300 per ESCI locale, 60 for TREC 2023) and every product judged for them (6,000 to 26,000 products). Methods are comparable with each other; absolute scores are higher than on a full catalogue and are not catalogue-scale numbers.
- ESCI gains: Exact 1.0, Substitute 0.1, Complement and Irrelevant 0 (Complement's 0.01 is treated as 0). TREC grades map to Exact (3), Partial (1 or 2, gain 0.5) and Irrelevant, which approximates linear gains.
- Intervals are paired bootstrap against BM25. Head, torso and tail could not be measured, because none of the datasets has query frequencies; query length (1, 2 to 3, 4 or more words) is the proxy used.

## Model against BM25 (nDCG@10, change against BM25 in brackets)

| Dataset | Queries | BM25 | Arctic alone | BM25 + Arctic |
|---|---|---|---|---|
| WANDS (en, full catalogue) | 480 | 0.677 | 0.781 (+0.103) | 0.777 (+0.100) |
| ESCI en (pool) | 300 | 0.596 | 0.694 (+0.098) | 0.655 (+0.059) |
| ESCI es (pool) | 300 | 0.542 | 0.667 (+0.126) | 0.632 (+0.090) |
| ESCI ja (pool), Unicode word split | 300 | 0.371 | 0.611 (+0.239) | 0.585 (+0.214) |
| ESCI ja (pool), character split | 300 | 0.515 | 0.611 (+0.096) | 0.603 (+0.089) |
| TREC 2023 (pool) | 60 | 0.761 | 0.811 (+0.050) | 0.807 (+0.046) |

Every interval for the model against BM25 excludes zero. TREC's model-alone interval is +0.004 to +0.090, wide because of 60 queries.

- The model beats BM25 in English, Spanish and Japanese, so the WANDS result is not specific to one catalogue or language. The gain is largest in Japanese.
- Fusing with BM25 raises Recall@100 but lowers nDCG@10 compared with the model alone in every set. Equal-weight fusion does not beat the model alone here; see the weighted fusion section below.
- **Tokenizer finding.** The evaluation module's BM25 keeps only `[a-z0-9]`, which drops Japanese entirely (nDCG 0.113) and splits Spanish words at accents; that was a benchmark artefact and the figures above use a Unicode word split instead. See the Japanese tokenization section for what the service now does.

## Weighted fusion: how much the model should count (2026-12-06)

`scripts/fusion_weight_benchmark.py`, on the cached vectors above. Fusion score = 1/(60 + BM25 rank) + w/(60 + model rank). The weight grid (0.5, 1, 1.5, 2, 3, 4, 6) was fixed in advance. Held-out: each half of the queries is scored with the weight chosen on the other half.

| Set | BM25 | Model | Equal (w=1) | w=3 | Held-out | Held-out against equal (95% interval) | Held-out against model |
|---|---|---|---|---|---|---|---|
| WANDS | 0.677 | 0.781 | 0.777 | 0.790 | 0.790 | +0.013 (+0.003 to +0.022) | +0.009 (+0.003 to +0.015) |
| ESCI en | 0.596 | 0.694 | 0.655 | 0.680 | 0.684 | +0.030 (+0.018 to +0.041) | -0.010 (-0.020 to 0.000) |
| ESCI es | 0.542 | 0.667 | 0.632 | 0.657 | 0.665 | +0.033 (+0.021 to +0.046) | -0.002 (-0.010 to +0.006) |
| ESCI ja (character split) | 0.515 | 0.611 | 0.603 | 0.617 | 0.617 | +0.013 (+0.004 to +0.024) | +0.006 (-0.004 to +0.015) |
| ESCI ja (bigrams, service tokenizer) | 0.602 | 0.611 | 0.635 | 0.632 | 0.637 | +0.001 (-0.006 to +0.008) | +0.026 (+0.014 to +0.037) |
| TREC 2023 | 0.761 | 0.811 | 0.807 | 0.810 | 0.804 | -0.003 (-0.016 to +0.008) | -0.006 (-0.023 to +0.013) |

- Counting the model more than BM25 beats equal fusion on four of five sets; on TREC (60 queries) there is no clear change. The weights chosen per half ranged from 2 to 6, and nDCG rises with the weight up to the top of the grid, so hybrid is best when BM25 mostly breaks ties and adds recall.
- Against the model alone, weighted fusion is ahead on WANDS and level elsewhere.
- **Japanese with bigrams (2026-12-07).** The service tokenizes Japanese into character pairs, so the ESCI ja row was re-run with `--bm25-bigrams`, which uses the service's own lexical tokenizer. BM25 rises to 0.602 and now carries real signal, so equal fusion beats the model alone (+0.025, interval +0.009 to +0.040). Both halves chose weight 2. Weighting the model no longer helps: held-out against equal fusion is +0.001 (-0.006 to +0.008), and w=3 scores 0.632 against 0.635 for w=1 over all queries (descriptive). So weight 3 does not hold as the best choice for Japanese; it costs about 0.003 there and the difference from equal fusion is within noise. The character-split row was reproduced exactly before this run (same data, partial gain 0.1, seed 7). The BM25 figure (0.602) differs slightly from the 0.594 in the tokenization table below, which came from a one-off script; the service tokenizer also applies NFKC and case folding, and the exact cause was not checked.
- **Service default:** the vector source now has RRF weight 3 against 1 for lexical (`hybrid_vector_weight`, env `DISCOVERY_HYBRID_VECTOR_WEIGHT`). 3 was picked from these results, the low end of the chosen range, so it is informed by the same sets and is not a held-out number.

## Japanese tokenization (ESCI ja pool, BM25 only)

| Tokenization | nDCG@10 |
|---|---|
| Unicode words (runs left whole) | 0.371 |
| Single characters | 0.515 |
| Kanji and hiragana single, katakana runs whole (close to OpenSearch `standard`) | 0.525 |
| Overlapping character pairs (bigrams) | 0.594 |

Bigrams against single characters: +0.080 (interval +0.059 to +0.101). The service now uses bigrams on both paths: the in-memory lexical search splits kana and CJK runs into pairs, and the OpenSearch analyzers add the built-in `cjk_width` and `cjk_bigram` filters (catalog analyzer `imd-analyzer-v2`, product mapping `v2`). On a live OpenSearch 2.15 both produce the same tokens for a mixed test string. Existing indexes need a rebuild to pick this up. A morphological analyzer (kuromoji) was not tried; it needs a plugin.

## The model-free hashing embedder (WANDS)

Fused with BM25 it scores 0.610 against BM25's 0.677 (-0.067, interval -0.085 to -0.050); alone it scores 0.358. Hybrid search needs a real embedding model; see `embedding-model-options.md`.

## LLM query expansion and rewriting (WANDS, offline build)

Claude Haiku built suggestions offline for all 480 queries (480 requests, no failures, about 23 minutes, about $0.15 at list price, through `ClaudeCliQueryUnderstandingProvider` and the catalogue guardrail). Search used the snapshot with no model call, in the service's shape: up to 3 extra lexical lists, top 10 each, fused by RRF. Every query had suggestions, so this is the best case; production would cover only precomputed head queries.

| Comparison | Change in nDCG@10 | 95% interval | Wins / losses |
|---|---|---|---|
| BM25 + suggestions against BM25 | -0.007 | -0.025 to +0.011 | 173 / 212 |
| Hybrid + suggestions against hybrid | -0.046 | -0.060 to -0.033 | 110 / 258 |

By query length, suggestions lowered hybrid nDCG for 2 to 3 word queries (-0.053) and 4 or more words (-0.040); one-word queries (23) showed no clear change. Suggestions attached to the wrong query cut BM25 to 0.143, so equal-weight lists have a strong pull. An exploratory weight sweep, chosen after seeing the results and not held out: at weight 0.1 the BM25 change is +0.009 (interval +0.002 to +0.016) and the hybrid change is about 0 (-0.0005); at 0.5 hybrid is -0.024. No weight gave a clear gain on hybrid.

Conclusion: with a real embedding model, LLM expansion does not help hybrid search here, which agrees with the earlier ESCI result on a lexical baseline. The intent layer stays off.

## Not covered

- Full-catalogue scale on TREC (1.1 million products): only pools were scored.
- Real head, torso and tail by traffic: no query log exists.
- Whether results hold on the Discovery catalogue, which is fictional.
- The weighted fusion and bigram results were not re-run with each other (Japanese fusion used the character split).
