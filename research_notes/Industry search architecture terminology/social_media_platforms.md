# Search and recommendation architecture terminology: Pinterest, LinkedIn, Netflix

Scope note: 9 sources read (7 arXiv full texts, 2 secondary summaries of Netflix blog posts). The Medium/Netflix/LinkedIn blog hosts returned HTTP 403, so Netflix material is SECONDARY (ZenML summaries of the Netflix posts); the original Netflix URLs are listed for the writer but were not read. All material is 2024-2026 unless marked.

## Q1. Named pipeline stages, in order, and the exact terms used

### Takeaway
All three use a funnel of retrieval, then cheap ranking, then heavy ranking, then blending/final. Pinterest and LinkedIn use "L1"/"L2" for ranking tiers (Pinterest search also says "pre-ranking" and "blending"; LinkedIn content search has no blending stage in the paper). Netflix material found uses "foundation model", "candidate generation" and "ranking", with no search-specific stage vocabulary.

### Cited Findings
**Pinterest**
- Search funnel: retrieval narrows a billion-scale corpus to about 10^5 items, "pre-ranking" (lightweight) to about 10^3, "ranking" (heavier) to about 10^2, and "blending" adds diversity and monetization considerations to give the final list — [InteractRank, arXiv 2504.06609](https://arxiv.org/html/2504.06609v1)
- OmniSearchSage names the stack terms: retrieval (HNSW ANN over embeddings, vs token-based retrieval baseline), "L1 scoring", "L2 scoring and relevance models", and query understanding (query embeddings drive interest classification into a hierarchical taxonomy). The paper does not describe blending — [OmniSearchSage, arXiv 2404.16260](https://arxiv.org/html/2404.16260); abstract: [arxiv.org/abs/2404.16260](https://arxiv.org/abs/2404.16260)
- Newer generative-recsys paper labels retrieval "L0" (ANN dot-product over a Faiss index, overfetching), lightweight ranking "L1", fine ranking "L2", then downstream blending/ranking. It is for Board More Ideas and Notifications, not search; search is future work — [UniPinRec, arXiv 2606.00422](https://arxiv.org/html/2606.00422v1)
- OLDER (2019, secondary snippet only, page 403): Pinterest "universal search" had a blending component using an ML model with pre-retrieval and post-retrieval features to decide whether/where to insert vertical results (video, shopping) among Pin results — [Medium](https://medium.com/pinterest-engineering/building-a-universal-search-system-for-pinterest-e4cb03a898d4) (not fetched; from search-result description only)
- Pinterest 5-point relevance labels L5 Highly Relevant, L4 Relevant, L3 Marginally Relevant, L2 Irrelevant, L1 Highly Irrelevant (note "L" here is a label level, not a stage) — [arXiv 2509.03764](https://arxiv.org/html/2509.03764v1)

**LinkedIn**
- Content (post) search: "retrieval layer" with two retrievers, token-based retriever (TBR, inverted index) and embedding-based retriever (EBR, ANN over post embeddings); then a "multi-stage ranking layer" of "L1 ranking stage" then "L2 ranking stage". A few thousand candidates leave retrieval, top few hundred pass L1 to L2. Query understanding and blending not mentioned — [arXiv 2412.20366](https://arxiv.org/html/2412.20366v2)
- Job/People search (2026): two stages, embedding-based retrieval (top-K = 1000 from up to 1.3B docs) then SLM ranking of top 250; the paper does not use L1/L2 terms. Retrieval is GPU exhaustive search with attribute pre-filtering, explicitly not ANN. A "retrieval-as-ranking (GPU RAR)" score blends embedding similarity with engagement/personalization features — [Semantic Search at LinkedIn, arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Feed: "retrieval stage" (about 2000 candidates from hundreds of millions; top 1000 pass on) then "ranking stage" (final ranking model, also used as the oracle for offline evaluation); no L1/L2 or blending terms on the fetched page (a search snippet claimed the diagram shows "L1 preranking"; unverified) — [arXiv 2510.14223](https://arxiv.org/html/2510.14223v1)

**Netflix (secondary)**
- Moved from many specialized models ("Continue Watching", "Today's Top Picks for You") to one foundation model; use is direct prediction via predictor heads or embeddings reused downstream. "Candidate generation" appears only as a use of embeddings. No named search-stage vocabulary — [ZenML summary](https://www.zenml.io/llmops-database/foundation-model-for-large-scale-personalized-recommendation.md); original: https://netflixtechblog.com/foundation-model-for-personalized-recommendation-1a0bd8e02d39 (403, not read)
- GenRec is described as a ranker (catalog-aware scoring head over in-catalog items) — [ZenML summary](https://www.zenml.io/llmops-database/llm-native-recommendation-system-at-scale.md); original: https://netflixtechblog.com/genrec-towards-llm-native-recommendation-at-netflix-f20be6f643e3 (403, not read)

### Inferences
- A neutral vocabulary that maps to all three: query understanding, candidate generation/retrieval (L0), pre-ranking/L1, ranking/L2, blending/final, with "foundation model" for shared sequence models.
- LinkedIn and Pinterest differ on "L" numbering: Pinterest's newer paper puts retrieval at L0; LinkedIn's L1 is the first ranker after retrieval.

### Gaps
- Pinterest search blending details beyond the 2019 snippet and InteractRank's one-line definition were not found.
- No Netflix primary text read; Netflix search (as opposed to recommendations) stage terms not found.
- LinkedIn query understanding terminology not covered in fetched sources.

## Q2. LLMs as offline teachers/labellers and distillation into small serving models

### Takeaway
Pinterest and LinkedIn both train a large LLM as an offline teacher/judge, label large volumes of data with it, and distil into small servable students. Netflix (secondary) uses LLM backbones directly for ranking with prefill-only serving and mentions distilled smaller models for cost.

### Cited Findings
**Pinterest**
- Teacher: LLM cross-encoder (query and Pin text concatenated; five-level softmax; pointwise cross-entropy). Accuracy: SearchSAGE baseline 0.503, mBERT 0.535, T5-base 0.569, mDeBERTaV3 0.580, XLM-R-large 0.588, Llama-3-8B (qLoRA) 0.602 — [arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)
- Student: feed-forward network on real-time features (query interest ontology, SearchSAGE/PinSAGE/visual embeddings, BM25 per text field, historical engagement rates, token overlap) predicting 5-scale relevance — [arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)
- Distillation/semi-supervised scaling: student accuracy 0.484 (0.3M human labels) to 0.548 (30M teacher-labelled rows, over 100x the human pool, over 45 languages) — [arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)
- Text inputs: BLIP synthetic image caption, Pin title/description, link text, user-curated board titles, high-engagement query tokens; paper abstract says it distils "into real-time servable model architectures and features" — [arXiv 2410.17152](https://arxiv.org/abs/2410.17152)
- Human labels are soft labels aggregated from 3 raters (single-rater accuracy about 70%) — [arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)
- LLM images captions also used to enrich pin/product representations in OmniSearchSage — [arXiv 2404.16260 abstract](https://arxiv.org/abs/2404.16260)

**LinkedIn**
- 8B "oracle" LLM judge produces graded labels {1..4} (0-4 in one section) on search traffic; positives label > 2, hard negatives label <= 2 from top-ranked production candidates; data scaled 10x (People) and 40x (Jobs, 200k to 8M pairs) — [arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Relevance teacher (larger model trained on oracle signal) emits calibrated Yes/No soft labels; engagement teacher starts from an open-source 1.7B model; "multi-teacher distillation (MTD)" into one 0.6B student with weighted KL losses; pruning 600M to 375M; offline MTD caching about 35% less training time — [arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Serving: over 75x ranking throughput at fixed latency; single H100 at 500 ms: 290 items/s (full text) vs 2,200 (summarized + pruned) vs 22,000 (MixLM); over 50% of scoring requests from cache — [arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Content search 2024: a GPT labels each returned post 1/0 (well written and answers query) to compute "on-topic rate"; no distillation mentioned — [arXiv 2412.20366](https://arxiv.org/html/2412.20366v2)
- Feed retrieval: Llama-3 3B dual encoder (shared encoder for members and items, mean pooling, InfoNCE, Matryoshka dims to 3072), not distilled in the fetched text — [arXiv 2510.14223](https://arxiv.org/html/2510.14223v1)

**Netflix (secondary)**
- GenRec: Phase 1 adapts an open-source LLM on proprietary data (infrequent); Phase 2 post-trains for ranking with reward-weighted losses (frequent); "prefill-only" scoring of the whole candidate set in one forward pass on a vLLM-based stack; context filtering cut tokens to about one-third; "smaller or distilled foundation models" mentioned for cost — [ZenML GenRec summary](https://www.zenml.io/llmops-database/llm-native-recommendation-system-at-scale.md)
- Foundation model: next-token prediction, scaling-law behaviour, orthogonal low-rank transformation to stabilise embeddings across retrains; distillation not discussed in that summary — [ZenML summary](https://www.zenml.io/llmops-database/foundation-model-for-large-scale-personalized-recommendation.md)

### Inferences
- Common pattern: human labels (small) -> LLM teacher fine-tuned on them -> teacher labels large unlabelled logs -> small student (FFN at Pinterest, 0.6B SLM at LinkedIn) serves online. Teacher/judge also reused for offline evaluation.
- Both Pinterest and LinkedIn pick the student/serving model for latency and cost, not accuracy (Pinterest evaluation paper chose XLM-R-large over Llama-3-8B for about 6x cheaper inference).

### Gaps
- Netflix distillation specifics, and original Netflix text, not verified.
- LinkedIn judge prompt design and human-agreement figures only partly captured (SAGE student kappa 0.77 vs human, 0.81 for teacher, from the fetch summary).

## Q3. Combining multiple retrieval sources and blending

### Takeaway
Pinterest and LinkedIn run several parallel candidate sources (token/lexical plus embedding/ANN, plus graph/CF/trending at LinkedIn Feed) and merge in ranking; "blending" is Pinterest's final stage for diversity/monetization/verticals. LinkedIn fuses signals through score formulas and ranker features rather than a named blending stage.

### Cited Findings
- Pinterest: HNSW ANN over unified query/pin/product embeddings compared against token-based retrieval; embeddings also feed L1 and L2 as features. Retrieval gain +4.1% fulfillment rate; L1 +0.5%; L2 +2.8% (and +3.0% relevance) — [arXiv 2404.16260](https://arxiv.org/html/2404.16260)
- Pinterest two-tower (OmniSearchSage query encoder plus pin/product encoder, L2-normalised, dot product); embeddings for pins/products computed daily by offline batch inference and published to a signal store; query encoder on GPUs in "Scorpion Model Server", 30-day TTL cache, 300k req/s, p50 3 ms / p90 20 ms — [arXiv 2404.16260](https://arxiv.org/html/2404.16260)
- Pinterest InteractRank: pre-ranking two-tower with cross-interaction features (ItemQueryPerf, 7-day to 2-year engagement windows, looked up from the forward index), 64-dim embeddings — [arXiv 2504.06609](https://arxiv.org/html/2504.06609v1)
- Pinterest blending: "adds diversity and monetization considerations" — [arXiv 2504.06609](https://arxiv.org/html/2504.06609v1); older vertical-blending model (2019, not fetched) above.
- LinkedIn content search: TBR (inverted index) plus EBR (embeddings store, offline batch and nearline Samza jobs, ANN with scan cap); final score is a weighted combination alpha x on-topicness + (1-alpha) x long-dwell, with alpha chosen by online experiment — [arXiv 2412.20366](https://arxiv.org/html/2412.20366v2)
- LinkedIn Feed: multiple sources (inverted indices of chronological member activity, trending, collaborative filtering, two-tower EBR for unconnected content, "many more") — [arXiv 2510.14223](https://arxiv.org/html/2510.14223v1)
- LinkedIn Job/People: retrieval-as-ranking score = weighted sum of embedding similarity and engagement/personalization features — [arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Netflix: no multi-source retrieval or blending description found in material read.

### Inferences
- "Blending" has two meanings across sources: vertical/diversity/monetization merge (Pinterest) vs weighted score fusion of relevance and engagement (LinkedIn). A writer should keep these separate.

### Gaps
- No primary description of Pinterest rank-fusion across lexical/embedding/graph sources beyond the funnel summary.
- Netflix retrieval/blending unknown.

## Q4. Offline and online evaluation of relevance, plus feature/infra terms

### Takeaway
Offline: recall@k and HITS@k for retrieval/ranking, nDCG/accuracy/AUROC vs human or LLM labels; online: A/B tests on fulfillment/engagement metrics, with LLM labelling used to scale human-style relevance measurement. Features and embeddings are published through stores/forward indexes.

### Cited Findings
**Pinterest**
- Retrieval offline: Recall@10 against a random corpus of 1.5M entities; engagement tasks (save, long-click, query click); human-labelled query-pin relevance in US/UK/FR/DE. OmniSearchSage vs SearchSage: pin save recall 0.39 to 0.65 — [arXiv 2404.16260](https://arxiv.org/html/2404.16260)
- Online: organic gains in search fulfillment rate; ads gCTR +5.27% (product ads retrieval); abstract summarises over 8% relevance, over 7% engagement, over 5% ads CTR — [arXiv 2404.16260](https://arxiv.org/abs/2404.16260)
- Relevance model: offline accuracy and AUROC at binarised thresholds 3/4/5; online human evaluation +2.18% nDCG@20 (300 queries), search fulfillment rate +0.7% US, +2.0% non-US — [arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)
- Ranking: HITS@3 offline; online SIFR (Search Intent Fulfillment Rate) and F1S (Fulfilled by 1st Search); InteractRank +6.5% SIFR / +9.2% F1S vs BM25 baseline over about 10M users for one week — [arXiv 2504.06609](https://arxiv.org/html/2504.06609v1)
- LLM relevance assessment for A/B experiments: fine-tuned XLM-R-large cross-encoder trained on about 2.6M human-labelled pairs; metric sDCG@25; 73.7% exact match with human, 91.7% within one point (English US); stratified paired query sampling (strata = query interest x popularity, Neyman allocation) cut MDE from about 1.3-1.5% to 0.25% or below; humans still used when the experiment changes the relevance model itself — [arXiv 2509.03764](https://arxiv.org/html/2509.03764v1)

**LinkedIn**
- Content search metrics: on-topic rate (GPT-judged, top 10) and long-dwells; both up over 10% online — [arXiv 2412.20366](https://arxiv.org/html/2412.20366v2)
- Job/People: NDCG@10, P/R/NDCG@50 (retrieval), AUROC, PMR@10 (Poor Match Rate); online +7.73% NDCG@10 and -46.88% PMR@10 for Jobs vs DLRM baseline, over +1.2% DAU; two-slot multi-model deployment for A/B ramps and counterfactual server-client testing — [arXiv 2602.07309](https://arxiv.org/html/2602.07309v1)
- Feed retrieval: per-member Recall@k (InfoNCE 0.4238 at k=10); A/B revenue +0.8%, +3.29% for low-connection/new members — [arXiv 2510.14223](https://arxiv.org/html/2510.14223v1)

**Netflix (secondary)**
- GenRec offline MRR gain about 1.6% with about 40x fewer Phase-2 labels; online test about 10% of traffic for about four weeks, significant gains vs production ranker, no magnitudes given — [ZenML](https://www.zenml.io/llmops-database/llm-native-recommendation-system-at-scale.md)

### Inferences
- Pinterest's "fulfillment rate" family (SIFR, F1S) and LinkedIn's PMR/on-topic rate are the named search-specific online/offline quality metrics worth borrowing.

### Gaps
- Terms "feature store" and "experimentation platform": Pinterest says "signal store" and "forward index"; LinkedIn says "embeddings store" and "nearline Samza"; Netflix "feature store" not found in sources. No source read uses these exact generic terms.
- Netflix online/offline split and experimentation (interleaving, AB platform) not retrieved; primary Netflix, LinkedIn Engineering blog and Pinterest Medium pages returned 403.
- The Pinterest AI Engineer talk, ByteByteGo and other secondary summaries were seen in search results but not used.
