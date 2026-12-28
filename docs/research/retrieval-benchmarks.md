# Retrieval benchmarks: model, multilingual and query expansion (2026-12-05)

Offline, internal evaluation. Datasets: WANDS (Wayfair, MIT), ESCI (Amazon, Reddy et al. 2022) and TREC Product Search 2023. The owner decided that licence terms are not a blocker because the data is used for internal evaluation only and is never shown to customers; the files stay outside the repository. The embedding model is Arctic Embed 2.0 medium; "hybrid" is BM25 plus the model fused by reciprocal rank fusion (k=60, equal weights). Nothing was tuned unless stated. Scripts: `scripts/wands_embedding_benchmark.py`, `esci_pool_prepare.py`, `trec_pool_prepare.py`, `wands_query_expansion_benchmark.py`, `fusion_weight_benchmark.py`, `query_bucket_benchmark.py`.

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
- **Japanese and Chinese default (2026-12-08):** queries with any kana or CJK character use weight 2 instead (`hybrid_vector_weight_cjk`, env `DISCOVERY_HYBRID_VECTOR_WEIGHT_CJK`). On ESCI ja with bigram BM25, both halves chose 2, and over all queries the weights from 1 to 2 score 0.635 to 0.637 against 0.632 for 3; the differences are within noise. Chinese uses the same tokenizer but has not been benchmarked, and a mostly-Latin query with one CJK character also gets weight 2.

## Japanese tokenization (ESCI ja pool, BM25 only)

| Tokenization | nDCG@10 |
|---|---|
| Unicode words (runs left whole) | 0.371 |
| Single characters | 0.515 |
| Kanji and hiragana single, katakana runs whole (close to OpenSearch `standard`) | 0.525 |
| Overlapping character pairs (bigrams) | 0.594 |

Bigrams against single characters: +0.080 (interval +0.059 to +0.101). The service now uses bigrams on both paths: the in-memory lexical search splits kana and CJK runs into pairs, and the OpenSearch analyzers add the built-in `cjk_width` and `cjk_bigram` filters (catalog analyzer `imd-analyzer-v2`, product mapping `v2`). On a live OpenSearch 2.15 both produce the same tokens for a mixed test string. Existing indexes need a rebuild to pick this up. A morphological analyzer (kuromoji) was not tried; it needs a plugin.

## Short and long queries: a stand-in for head, torso and tail (2026-12-08)

**Not a traffic analysis.** Head, torso and tail are set by how often users search a query, and none of these sets has query frequencies. `scripts/query_bucket_benchmark.py` uses two proxies instead, each splitting a set's queries into thirds by rank: **length** (tokens from the service's lexical tokenizer; character pairs in Japanese) and **specificity** (IDF of the query's rarest term; low = every term common, high = a rare term such as a brand or model number). Same data, vectors and per-query scores as the weighted fusion section; the all-query means reproduce that table. Thirds hold 160 queries on WANDS, 100 per ESCI locale and only 20 on TREC. TREC queries are 4 to 19 tokens, so it has no short queries in the usual sense.

nDCG@10 by length third, with the default (w=3) against BM25 and against equal fusion (95% intervals):

| Set | Third | BM25 | Model | Equal (w=1) | w=3 | w=3 against BM25 | w=3 against equal |
|---|---|---|---|---|---|---|---|
| WANDS | short | 0.726 | 0.810 | 0.799 | 0.812 | +0.086 (+0.060 to +0.113) | +0.013 (+0.002 to +0.026) |
| WANDS | long | 0.684 | 0.795 | 0.790 | 0.804 | +0.120 (+0.090 to +0.152) | +0.014 (+0.004 to +0.023) |
| ESCI en | short | 0.567 | 0.705 | 0.650 | 0.682 | +0.115 (+0.073 to +0.159) | +0.032 (+0.017 to +0.048) |
| ESCI en | long | 0.589 | 0.677 | 0.637 | 0.669 | +0.080 (+0.054 to +0.105) | +0.032 (+0.020 to +0.045) |
| ESCI es | short | 0.524 | 0.631 | 0.612 | 0.635 | +0.111 (+0.071 to +0.155) | +0.023 (+0.006 to +0.043) |
| ESCI es | long | 0.563 | 0.679 | 0.643 | 0.663 | +0.100 (+0.062 to +0.136) | +0.020 (+0.006 to +0.037) |
| ESCI ja (bigrams) | short | 0.553 | 0.560 | 0.605 | 0.589 | +0.036 (-0.004 to +0.076) | -0.016 (-0.038 to +0.004) |
| ESCI ja (bigrams) | long | 0.613 | 0.638 | 0.639 | 0.648 | +0.035 (+0.004 to +0.064) | +0.009 (-0.004 to +0.023) |
| TREC 2023 | short | 0.747 | 0.747 | 0.781 | 0.753 | +0.006 (-0.068 to +0.079) | -0.029 (-0.063 to -0.002) |
| TREC 2023 | long | 0.750 | 0.838 | 0.804 | 0.827 | +0.077 (+0.029 to +0.131) | +0.024 (+0.000 to +0.048) |

- **The model's gain is not confined to long or specific queries.** On WANDS and ESCI English and Spanish, the model and the w=3 default beat BM25 in every third of both proxies, short and broad queries included. BM25 is weakest on broad queries (lowest-specificity third: WANDS 0.624, ESCI en 0.499, es 0.482), and the model gains 0.11 to 0.13 there.
- **w=3 against equal fusion holds across thirds** in English and Spanish: no third where it is worse, and most intervals exclude zero.
- **Japanese and TREC are where it is mixed.** In Japanese the model alone is level with bigram BM25 in every third, fusion carries the gain, and the default w=3 trails equal fusion on the shortest third (-0.016, interval -0.038 to +0.004). On TREC's shortest third (20 queries) w=3 is below equal fusion (-0.029, interval excludes zero) and the model does not beat BM25. Both point the same way as the Japanese fusion result: when BM25 is about as good as the model, weighting the model 3 to 1 gives up some of what BM25 adds.
- What this cannot say: how real head queries behave. Real head traffic is dominated by a few very frequent, often one-word queries, which these sets underrepresent, and frequency can change relevance (popular queries have well-known best answers). A query log is needed for that.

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

## Keyword matching and product type (WANDS, live OpenSearch)

Method: `scripts/wands_keyword_benchmark.py` loads WANDS products into a temporary index on a local OpenSearch with the
service's own mapping and loader (title = `product_name`, description, bullets = `product_features`,
`attributes.category` = `product_class`, at most 255 characters) and runs every judged query through the service's
own `search_page`, with `category` searched and 10 results per page. Reported: nDCG@10 (gains Exact 1, Partial 0.5,
both assumed; unjudged products count as irrelevant), queries with fewer than 10 results, queries with none, and the
median total. `--baseline` gives a paired bootstrap interval for the per-query difference from an earlier run. Keyword
search only; hybrid search is not measured. The rule's constants were chosen on WANDS, so a WANDS result is not a
held-out estimate.

Result on 2026-12-25 (OpenSearch 3.10.1, one node, 42,994 products, 480 queries, before and after the change):

| | Before | After |
|---|---|---|
| nDCG@10 | 0.571 | 0.778 |
| Queries with fewer than 10 results | 137 | 1 |
| Queries with no result | 1 | 1 |
| Median products found | 62.5 | 296.5 |
| Search time, p50 / p95 (local, one request at a time) | 3.8 / 11.5 ms | 13.0 / 23.1 ms |

299 queries improve by more than 0.01 and 66 get worse. Most of the gain comes from no longer hiding products that
miss a word; reading the product type adds about 0.01. A perfect product type would add about 0.04, measured on an
earlier version of the rule, and the vote names the judged class for about 72% of queries. Preferring colour, material
or style values that the query names changed the score by less than 0.001, so it was left out. The time grows because
a search now makes two requests or more. The two timings used indexes with different sample attributes, so they are
approximate.

### What keeps the score from being perfect

The script gives each of the 295 imperfect queries one main cause, by simple rules over the grades. "Lost" is the most
nDCG@10 could rise if every query of that cause became perfect, so it is an upper bound for a fix.

| Main cause | Queries | Lost |
|---|---|---|
| Other words: most of the best products lack a word of the query ("huge bookcase") | 139 | 0.082 |
| Not graded: at least half of the results shown have no grade ("rug for teen room") | 43 | 0.071 |
| Wrong type: read as a type none of the best products has ("bed side table") | 41 | 0.041 |
| Order: words and type fit, weaker products rank first | 61 | 0.019 |
| Unknown word: misspelled, or not in the catalogue ("foutains") | 11 | 0.010 |

WANDS says little about misspellings: it has few, and some of those queries count as not graded.

## Hybrid search with the new keyword matching (WANDS, 2026-12-26)

Method: the keyword side is the top 100 of the service's `search_page` on a live OpenSearch 3.10.1, before and after the
keyword matching change. The vector side is an exact cosine search over all 42,994 products, with the service's document
text cut at 256 tokens, its noise cut-off and Arctic Embed 2.0 medium. They are fused as the service does (RRF, k=60),
but offline, not through the service's approximate vector index. The model ran in its published int8 form for speed:
alone it scores 0.769, against 0.781 for the full model above, so the hybrid figures may be slightly low. Unjudged
products count as irrelevant (9 to 10% of the hybrid top 10).

| | nDCG@10 | Against new keyword search (95% interval) |
|---|---|---|
| Keyword, before / after | 0.571 / 0.778 | |
| Model alone | 0.769 | -0.009 (-0.025 to +0.007) |
| Hybrid with the old keyword search, w=3 | 0.778 | |
| Hybrid with the new keyword search, w=3 (default) | 0.791 | +0.013 (-0.000 to +0.027) |
| Hybrid with the new keyword search, w=1.5 | 0.797 | +0.019 (+0.007 to +0.032) |
| Keyword, product type always right | 0.804 | +0.026 (+0.015 to +0.039) |
| Hybrid w=1.5, product type always right | 0.804 | |

- **Hybrid now adds little over keyword search here.** At w=1.5, 143 queries improve and 114 get worse.
- **It helps misread product types most** (+0.090, 41 queries). For products described in other words it gains +0.019,
  with an interval that includes zero (-0.003 to +0.039, 139 queries).
- **Weight.** A stronger keyword side favours a lower vector weight. Choosing it on one half of the queries and scoring
  the other gains 0.004 over w=3 on average. The default stays at 3: the gain is small, on one English set, and the
  other sets above favoured 3 with the older keyword search.
- **Document text.** 94% of products are cut at 256 tokens, and the features come before the description. Title,
  category and description first, cut at 128 tokens, scored 0.794 against 0.797 (-0.003, -0.012 to +0.005): no gain, but
  no clear loss for half the text.
- **Perfect product types** (the WANDS query class) add only 0.007 to hybrid search, an upper bound for offline labels.

## Spelling correction (WANDS, 2026-12-27)

WANDS has few misspellings, so one word of each query was given a typing error (a letter missing, doubled, swapped with
the next or hit beside its key; never the first letter): `wands_keyword_benchmark.py --typos SEED`. nDCG@10, 480 queries,
keyword search. These are made-up errors, not those of real shoppers.

| | Queries as written | Misspelled, seed 5 | Misspelled, seed 99 |
|---|---|---|---|
| Not corrected | 0.778 | 0.556 | 0.555 |
| Corrected | 0.778 | 0.734 | 0.734 |

- **Correct queries.** Correction changes 10 of the 480 as written, and the average stays the same.
- **Fuzzy matching instead** (earlier run, other typing errors) did worse on both: 0.769 on queries as written against
  0.777, and 0.644 on misspelled ones.
- **Allowing two wrong letters** scored about the same on misspelled queries, but turned brands the catalogue does not
  have into other words ("filaret" into "flared").
- **Cost.** The check takes 4 ms (median) on 43,000 products and one shard, 7 ms with a misspelled word.

## Colours and materials named in a query (WANDS, 2026-12-28)

49 of the 480 queries name a colour and 32 a material. Products that have it, in a colour, finish or material feature
or the title, had their score (from their rank) multiplied within the top results. Change in nDCG@10 on those queries:

| | Keyword, x1.1 | Keyword, x1.5 | Hybrid, x1.1 | Hybrid, x1.5 |
|---|---|---|---|---|
| Colour | +0.003 (-0.007 to +0.013) | -0.025 (-0.059 to +0.004) | -0.009 (-0.020 to +0.001) | -0.037 (-0.068 to -0.010) |
| Material | -0.011 (-0.029 to +0.003) | -0.062 (-0.128 to -0.008) | -0.016 (-0.033 to -0.003) | -0.034 (-0.074 to -0.003) |

- **Not built.** The first ten do show the named colour more often (74% to 95% with keyword search, x1.5), but the
  judges did not prefer them. Counting judged products only gives the same picture.
- **Limits.** Reordering only, on one furniture catalogue; the words and their matches in the features were simple lists.

## Not covered

- Full-catalogue scale on TREC (1.1 million products): only pools were scored.
- Real head, torso and tail by traffic: no query log exists.
- Whether results hold on the Discovery catalogue, which is fictional.
- Chinese: the weight for CJK queries comes from Japanese data only.
