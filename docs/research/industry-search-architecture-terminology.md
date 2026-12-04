# Aligning hybrid search names with industry vocabulary

Industry search has converged on one funnel: **query understanding, retrieval (candidate generation), fusion, optional pre-ranking, ranking, re-ranking, then business rules or blending**. The retrieval, ranking and re-ranking names appear in nearly every company and vendor source reviewed, and "hybrid search" and "reciprocal rank fusion (RRF)" are standard across the vendors. Several names this codebase uses have no published equivalent: the intent adapter and snapshot classes, the "observed" wrapper and the "shared safety policy" are the main ones. Others are well covered. The offline snapshot with a guardrail is a documented pattern at Instacart and DoorDash, though neither gives it a fixed name. This report lists the standard vocabulary with an evidence grade, maps each current component name to a proposed name with a confidence level, lays out a stage-by-stage reference architecture marking what exists and what is missing, and lists the naming decisions where sources conflict. Three limits apply. No primary Amazon description of the production stack was found. Netflix, most DoorDash posts, the Instacart discovery post and the Etsy LLM-relevance post were read only through secondary summaries. None of the company sources documents RRF. RRF is documented by the vendors and the original paper only.

Grading used throughout: **Standard** = used by 3 or more independent sources across at least two groups (companies, vendors, academic). **Common** = 2 sources, or several sources from one group. **Specific** = one company or vendor. **No source** = no published source found.

> Status (2026-12-04): the renames in the mapping table below were applied in code, except module and file names, configuration names and the `intent_lexical_N` source names. The table keeps the old names as the starting point. See the rename table in `docs/DISCOVERY_ARCHITECTURE.md`.

## The funnel vocabulary is settled; the edges are not

The retrieval-then-ranking core is the most stable part. YouTube's two-stage design (candidate generation, then ranking) is the canonical citation ([Google Research](https://research.google/pubs/deep-neural-networks-for-youtube-recommendations/)). A recsys retrieval survey calls retrieval and ranking the two core stages and pre-ranking and re-ranking optional ([arXiv 2407.21022](https://arxiv.org/html/2407.21022v2)). An industrial ranking survey uses matching, pre-ranking, fine-grained ranking and post-ranking ([TOIS 2026](https://guyulongcs.github.io/files/TOIS2026_DLTR.pdf)). Airbnb publishes the most explicit company funnel: retrieval, first-stage model, setwise re-ranker, then business logic ([Airbnb](https://airbnb.tech/ai-ml/embedding-based-retrieval-for-airbnb-search/)). Pinterest names retrieval, pre-ranking, ranking and blending ([arXiv 2504.06609](https://arxiv.org/html/2504.06609v1)). The edges are weaker: "blending", "L0/L1/L2" numbering and "feature store" each rest on one or two sources.

| Term | Grade | Evidence |
|---|---|---|
| Query understanding | Standard (companies and academic); vendors describe it only through features | Instacart, DoorDash, Walmart, Pinterest; book chapter taxonomy ([Chang and Deng](https://www.springer.com/book/9783030583330)). No vendor page uses it as a stage heading |
| Query rewriting / expansion | Standard | Instacart (substitutes, broader, synonyms), Google query expansion, Algolia synonyms, academic surveys |
| Retrieval / first-stage retrieval | Standard | Airbnb, Etsy, Walmart, Shopify, Pinterest, LinkedIn, Uber, Instacart; Vespa "match phase"; Elastic "first-stage retrievers" |
| Candidate generation | Common | YouTube, Shopify, Netflix (secondary only) |
| Hybrid search / hybrid retrieval | Standard | Walmart, Instacart, Vespa, Elastic, OpenSearch, Algolia |
| Embedding-based retrieval (EBR), token-based retrieval (TBR) | Standard (EBR); Specific (TBR, LinkedIn) | Airbnb, LinkedIn, Walmart, Etsy; LinkedIn ([arXiv 2412.20366](https://arxiv.org/html/2412.20366v2)) |
| Rank fusion, RRF | Standard (vendors, original paper); no company source describes RRF | Vespa, Elastic, OpenSearch; Cormack et al. 2009 ([PDF](http://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf), text not extracted) |
| Normalised weighted combination (linear fusion) | Standard | Vespa `normalize_linear`, Elastic Linear, OpenSearch normalization processor, Algolia merge; Instacart "linear ranking model" merge |
| Pre-ranking | Common | Pinterest, two academic papers ([arXiv 2305.13647](https://arxiv.org/pdf/2305.13647)); Airbnb says "first-stage model"; Uber says "micro-re-ranking" |
| Ranking | Standard | All companies; Vespa first and second phase |
| Re-ranking | Standard | Instacart, Walmart "Rerank stage", Airbnb setwise re-ranker, Vespa, Elastic, OpenSearch, Lin et al. |
| Learning to rank (LTR) | Standard | Burges LambdaMART ([MSR](https://www.microsoft.com/en-us/research/?p=159784)), Elastic LTR, Vespa (XGBoost, LightGBM) |
| Post-ranking / business logic | Common | Airbnb "additional business logic", TOIS post-ranking, Elastic pinned/rule retrievers, Google serving controls |
| Blending | Specific, and ambiguous | Pinterest (diversity and monetisation, vertical insertion); LinkedIn blends scores, which is a different meaning |
| L0 / L1 / L2 | Common as slang, no academic definition; numbering conflicts | Pinterest puts retrieval at L0, LinkedIn's L1 is the first ranker |
| Feature store | Weak: one source | Uber "feature store tables"; Pinterest "signal store", LinkedIn "embeddings store" |
| Judgment list, query set, nDCG | Standard | OpenSearch, Elastic, ESCI ([arXiv 2206.06588](https://arxiv.org/abs/2206.06588v1)). The qrels and pooling terms were not sourced |
| LLM-as-judge / LLM labelling | Common, and contested | DoorDash AutoEval, Pinterest, LinkedIn, Walmart, Shopify; Thomas et al. ([arXiv 2309.10621](https://arxiv.org/abs/2309.10621)) versus the cautions of Faggioli et al. ([arXiv 2304.09161](https://arxiv.org/abs/2304.09161v2)) |
| Teacher/student distillation | Common | Pinterest ([arXiv 2410.17152](https://arxiv.org/html/2410.17152v1)), LinkedIn, Walmart, Instacart |
| Guardrail | Common | Instacart, DoorDash (RAG as guardrail), OpenSearch input/output guardrails; survey definition ([arXiv 2406.02622](https://arxiv.org/html/2406.02622v1)). Walmart uses "relevance guardrail" for a different thing, a training-time precision filter |
| Offline batch plus cache for query understanding | Common pattern, no standard name | Instacart (cache for head queries, small model for the tail), DoorDash (95.9% of daily search), MiniELM ("offline" rewrites with staleness) |
| Semantic cache | Specific | GPTCache ([ACL](https://aclanthology.org/2023.nlposs-1.24.pdf)). "Query cache" has no formal source |
| Head / torso / tail queries | Common | Instacart, Etsy, Walmart |
| Interleaving, A/B test | Standard | Walmart; Chapelle et al. ([DOI](https://www.doi.org/10.1145/2094072.2094078)) |
| Search pipeline, rank profile, retriever tree, serving config, query pipeline | Specific (OpenSearch, Vespa, Elastic, Google, Coveo respectively) | Vendor docs; avoid as generic names |
| Allow-list (for model output) | No source in the guardrail literature | General security usage only |
| Counterfactual / off-policy evaluation, feature-store standing, query relaxation as a named stage | No source retrieved | Cite before using the label |

## Where the current names land: seventeen renames, three of them weak

The table gives the proposed standard name, the justification and a confidence level. Confidence reflects how many independent sources use the proposed name, not how good the rename is.

| Current name | Proposed standard name | Justification | Confidence |
|---|---|---|---|
| IntentProvider | `QueryUnderstandingProvider` (output: query intent) | "Query understanding" is the stage name at Instacart ([Intent Engine](https://company.instacart.com/tech-innovation/building-the-intent-engine-how-instacart-is-revamping-query-understanding-with-llms)), DoorDash, Walmart and in Chang and Deng; "intent" is one of its outputs | Strong for the stage; moderate for "Provider", which is an interface-naming choice |
| BoundedIntentAdapter | `GuardedIntentGenerator` (model call plus output guardrail) | Instacart and DoorDash both wrap the model with candidate restriction and post-processing validation ([arXiv 2603.01486](https://arxiv.org/html/2603.01486v1)) | Moderate: the pattern is documented, the class name is not |
| CatalogVocabulary guardrail | `CatalogGroundingGuardrail` (output guardrail) | Instacart validates against the product taxonomy; DoorDash restricts linking to retrieved candidate concepts; Shopify constrains decoding to valid catalog paths ([Shopify](https://shopify.engineering/generative-discovery)) | Moderate to strong: three sources, three mechanisms |
| CachedIntentProvider | `QueryIntentCache` (runtime lookup) | Instacart and DoorDash serve model output from a cache keyed by query. "Semantic cache" applies only if keyed by embedding similarity | Moderate |
| ObservedIntentAdapter | `InstrumentedIntentProvider` (telemetry decorator) | Uber's serving-time model-ID checks and DoorDash's whole-page monitoring show the need for monitoring. No source names a wrapper of this kind | Weak |
| IntentSnapshot | `QueryIntentSnapshot`, an offline query-understanding table | Closest published patterns: "offline query rewriting" cache (MiniELM, [arXiv 2501.18056](https://arxiv.org/html/2501.18056v2)) and Instacart's query-keyed key-value store | Moderate |
| SnapshotIntentProvider | `PrecomputedQueryUnderstanding` lookup (read path of the snapshot) | Same pattern; "batch-and-cache" is descriptive, not a standard term | Weak |
| build_snapshot (offline snapshot build) | `offline_query_understanding_batch` (batch inference job) | Instacart "offline RAG pipeline", DoorDash "offline batch inference", Pinterest "offline batch inference" for embeddings | Strong for "offline batch inference" |
| intent_lexical_1..3 extra lexical sources | Name by rewrite type: `rewrite_synonym`, `rewrite_broader`, `rewrite_substitute`; group as "additional retrieval channels" | Instacart's three rewrite types; Airbnb merges EBR with "other retrieval sources"; LinkedIn runs parallel sources | Moderate; ordinal suffixes carry no meaning |
| fusion (search/fusion.py, weighted RRF) | Keep `fusion`; document as "rank fusion (weighted RRF)" | Vespa global phase, Elastic combiner retriever, OpenSearch score-ranker processor, with weights optional ([OpenSearch](https://docs.opensearch.org/latest/search-plugins/search-pipelines/score-ranker-processor/)) | Strong (vendors and paper); no company confirmation |
| Bounded ranking stage (ranking/router.py) | `ranking` stage with a rerank budget (top-N cap) | Vespa `rerank-count` and `total-rerank-count` bound each phase ([Vespa](https://docs.vespa.ai/en/ranking/phased-ranking.html)); the router's role is untraced | Moderate; verify what the module does before renaming |
| Pre-ranker | `pre_ranker` documented as "pre-ranking (L1)" | Pinterest, TOIS survey, e-commerce pre-ranking paper | Moderate to strong |
| Learned CPU ranker (LightGBM) | `ltr_ranker` (learning-to-rank ranker, GBDT) | Burges LambdaMART; Elastic LTR; Vespa LightGBM support. "CPU" is a deployment detail, not a stage | Strong |
| Final rerank | Split: `reranker` (model-based re-ranking) and `post_ranking` (business rules, diversity) | Airbnb separates the setwise re-ranker from business logic; Elastic separates rerankers from pinned/rule/diversify | Moderate |
| ESCI evaluation scripts (product_intent_eval / product_intent_tune) | `offline_evaluation` harness (judgment list, query set, nDCG@k) and `hybrid_weight_optimizer` for tuning | ESCI task 1 nDCG with gains 1.0, 0.1, 0.01, 0.0; OpenSearch workbench has query sets, judgments, experiments and a `HYBRID_OPTIMIZER` type ([docs source](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_search-plugins/search-relevance/evaluate-search-quality.md)) | Strong for "offline evaluation"; moderate for "optimizer" |
| Shared safety policy | `guardrail_policy`, split into input guardrail and output guardrail | OpenSearch ML Commons `input_guardrail` and `output_guardrail` ([docs source](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_ml-commons-plugin/remote-models/guardrails.md)); survey definition; Instacart | Moderate to strong |
| Discovery API search path | "Online serving path" in prose; code name `search_service` or orchestrator | Airbnb root and leaf services; Elastic multi-stage retrievers in one `_search` call. Avoid "search pipeline", which is OpenSearch's own term | Weak: no shared name exists |

## Reference architecture: one online path, eight offline pipelines

The online path should read as a funnel with explicit stage names and budgets. The sources agree on the order and disagree only on whether pre-ranking and blending exist. Airbnb's retrieval stage uses the previous day's price and availability, refreshing them later in ranking ([arXiv 2601.06873](https://arxiv.org/html/2601.06873v1)). Instacart and Uber apply availability or geography filters before the vector search ([Instacart](https://company.instacart.com/tech-innovation/how-instacart-built-a-modern-search-infrastructure-on-postgres), [Uber](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/)). Design the filters accordingly.

**Online serving path**

| Stage | Contents | Status today |
|---|---|---|
| 1. Request and context | Request parsing, user and session context for personalisation | Personalisation inputs not confirmed |
| 2. Query understanding | Normalisation, spell correction, classification, rewrites, intent lookup from the snapshot, with the guardrail | Exists: snapshot intent with guardrail. Spell correction and classification not confirmed |
| 3. Candidate retrieval | BM25, vector retrieval, additional rewrite channels, pre-filters | Exists |
| 4. Fusion | Weighted RRF over the retrieval channels | Exists |
| 5. Pre-ranking | Cheap scoring of the fused set | Module exists; whether routes use it is untraced |
| 6. Ranking | LTR model over query, document and query-document features | Module exists; route use untraced |
| 7. Re-ranking and post-ranking | Model re-rank, then business rules, diversity | Module exists; route use untraced |
| 8. Response and logging | Results plus impression and click events | Gap: no feedback loop |

**Offline pipelines**

| Pipeline | Contents | Status today |
|---|---|---|
| Indexing | Catalog to OpenSearch documents | Not separately audited; implied by hybrid retrieval |
| Embedding generation | Document tower in batch, query tower online (Airbnb, Pinterest, Uber) | Not separately audited; implied by vector retrieval. Add an index-versus-query model-ID check as Uber does |
| Offline query-understanding batch | Batch intent generation, guardrail, publish snapshot | Exists (`build_snapshot`) |
| Labelling and judging | Human labels plus LLM judge, golden set built after training labels to avoid leakage (Walmart, [arXiv 2505.07105](https://arxiv.org/html/2505.07105v1)) | Gap: ESCI human labels only, no judge |
| Training | LTR training from labelled and logged data | Untraced; no logged feedback to train on |
| Evaluation | nDCG@k on ESCI, head/tail breakdown | Exists (ESCI scripts) |
| Experimentation | A/B test, interleaving | Gap |
| Feature and artifact store | Versioned features, embeddings, snapshots | Gap; "feature store" has one source (Uber), so a plain "artifact registry" is a safe working name |

Two cautions apply to the gaps. First, the LLM judge is not a drop-in: Walmart's best LLM scored 0.457 accuracy on its own scale against 0.648 for third-party labellers ([arXiv 2502.15990](https://arxiv.org/html/2502.15990v1)), while Pinterest's fine-tuned judge matched humans exactly on 73.7% of pairs and within one point on 91.7% ([arXiv 2509.03764](https://arxiv.org/html/2509.03764v1)). Calibrate any judge against a small human set. Second, ESCI queries are deliberately hard and the paper calls its own BM25 comparison unfair, so ESCI scores are a regression test, not a forecast of online lift.

## Six naming decisions where sources conflict or are thin

| Decision | Conflict or weakness | Recommendation |
|---|---|---|
| Stage numbering | L0/L1/L2 has no academic definition; Pinterest's newer paper puts retrieval at L0, LinkedIn's L1 is the first ranker | Use descriptive names (retrieval, pre-ranking, ranking, re-ranking) in code and docs; mention L-numbers once, with the mapping |
| "Blending" | Pinterest: diversity, monetisation, verticals. LinkedIn: weighted score combination | Use "fusion" for merging channels of one query and "post-ranking" for rules and diversity; reserve "blending" for vertical merge if added |
| Pre-ranking versus "first-stage model" | Airbnb and Uber use different words for the same cheap step | Use "pre-ranking"; it has the most sources |
| "Guardrail" scope | Walmart's relevance guardrail is a training filter; vendors mean runtime input/output checks | Use "output guardrail" for model-output validation and avoid bare "guardrail" |
| Naming the precomputed intent pattern | No standard name; "offline query rewriting", "batch-and-cache" and "query cache" are descriptive | Name the artifact "snapshot" and the runtime object "cache"; do not claim "semantic cache" unless embedding-keyed; do not use "allow-list" without a source |
| Feature store and fusion provenance | "Feature store" has one source; company sources do not document RRF | Say "artifact registry" until a feature store exists; cite RRF to vendors and Cormack et al., not to companies |

## Sources

**Primary (read in full or in extracted form):** Instacart [Postgres search](https://company.instacart.com/tech-innovation/how-instacart-built-a-modern-search-infrastructure-on-postgres) and [Intent Engine](https://company.instacart.com/tech-innovation/building-the-intent-engine-how-instacart-is-revamping-query-understanding-with-llms); [Uber delivery search](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/) and [arXiv 2603.06586](https://arxiv.org/abs/2603.06586); DoorDash [arXiv 2603.01486](https://arxiv.org/html/2603.01486v1); Airbnb [blog](https://airbnb.tech/ai-ml/embedding-based-retrieval-for-airbnb-search/) and [arXiv 2601.06873](https://arxiv.org/html/2601.06873v1); Etsy [arXiv 2306.04833](https://arxiv.org/html/2306.04833v2); [Shopify generative discovery](https://shopify.engineering/generative-discovery); Walmart [arXiv 2505.07105](https://arxiv.org/html/2505.07105v1), [2408.04884](https://arxiv.org/html/2408.04884v1), [2412.04637](https://arxiv.org/abs/2412.04637), [2502.15990](https://arxiv.org/html/2502.15990v1); Amazon [ESCI, arXiv 2206.06588](https://arxiv.org/abs/2206.06588v1) and [spelling correction, arXiv 2410.11655](https://arxiv.org/html/2410.11655v1); Pinterest [2404.16260](https://arxiv.org/html/2404.16260), [2410.17152](https://arxiv.org/html/2410.17152v1), [2504.06609](https://arxiv.org/html/2504.06609v1), [2509.03764](https://arxiv.org/html/2509.03764v1); LinkedIn [2412.20366](https://arxiv.org/html/2412.20366v2), [2510.14223](https://arxiv.org/html/2510.14223v1), [2602.07309](https://arxiv.org/html/2602.07309v1); vendor docs: [Vespa phased ranking](https://docs.vespa.ai/en/ranking/phased-ranking.html), [Vespa hybrid tutorial](https://raw.githubusercontent.com/vespa-engine/documentation/master/en/learn/tutorials/hybrid-search.md), [Elastic hybrid search](https://www.elastic.co/docs/solutions/search/hybrid-search), [Elastic retrievers](https://www.elastic.co/docs/solutions/search/retrievers-overview), [Elastic LTR](https://www.elastic.co/docs/solutions/search/ranking/learning-to-rank-ltr), [OpenSearch search pipelines](https://docs.opensearch.org/latest/search-plugins/search-pipelines/index/), [OpenSearch normalization processor](https://docs.opensearch.org/latest/search-plugins/search-pipelines/normalization-processor/), [Algolia NeuralSearch](https://www.algolia.com/doc/guides/ai-relevance/neuralsearch/), [Google Vertex AI Search intro](https://docs.cloud.google.com/generative-ai-app-builder/docs/introduction), [Google retail overview](https://docs.cloud.google.com/retail/docs/overview), [Google serving controls](https://docs.cloud.google.com/retail/docs/serving-control-rules), [Google check grounding](https://docs.cloud.google.com/generative-ai-app-builder/docs/check-grounding); academic: [Covington et al.](https://research.google/pubs/deep-neural-networks-for-youtube-recommendations/), [Huang et al. survey](https://arxiv.org/html/2407.21022v2), [Lin et al.](https://arxiv.org/abs/1910.14424), [Lin, text ranking](https://arxiv.org/abs/2010.06467), [Lin, conceptual framework](https://arxiv.org/abs/2110.01529v2), [BEIR](https://arxiv.org/abs/2104.08663), [Burges](https://www.microsoft.com/en-us/research/?p=159784), [Google Rules of ML](https://developers.google.com/machine-learning/guides/rules-of-ml), [Thomas et al.](https://arxiv.org/abs/2309.10621), [Faggioli et al.](https://arxiv.org/abs/2304.09161v2), [Chapelle et al.](https://www.doi.org/10.1145/2094072.2094078), [guardrails survey](https://arxiv.org/html/2406.02622v1), [GPTCache](https://aclanthology.org/2023.nlposs-1.24.pdf), [MiniELM](https://arxiv.org/html/2501.18056v2).

**Secondary or snippet-only (treat claims as unverified against the original):**

| Source | Used for | Limitation |
|---|---|---|
| Netflix: [ZenML foundation model](https://www.zenml.io/llmops-database/foundation-model-for-large-scale-personalized-recommendation.md), [ZenML GenRec](https://www.zenml.io/llmops-database/llm-native-recommendation-system-at-scale.md) | "Candidate generation", ranker description | Originals not read; Netflix search stage names not found at all |
| DoorDash: [ZenML retrieval summary](https://www.zenml.io/llmops-database/llms-for-enhanced-search-retrieval-and-query-understanding), [ZenML AutoEval](https://www.zenml.io/llmops-database/llm-powered-search-evaluation-system-for-automated-result-quality-assessment), [in-house engine post](https://careersatdoordash.com/blog/introducing-doordashs-in-house-search-engine/) | Query segmentation, entity linking, whole-page relevance, Indexer/Searcher/Broker | Original posts not readable; the 2026 paper above is primary |
| Instacart discovery: [ZenML](https://www.zenml.io/llmops-database/using-llms-to-enhance-search-discovery-and-recommendations), [talk summary](https://www.zenml.io/llmops-database/llm-enhanced-search-and-discovery-for-grocery-e-commerce) | Offline-generated discovery content, Whole Page Ranker | Original post not read |
| Etsy: [LLM relevance post](https://www.etsy.com/codeascraft/how-etsy-uses-llms-to-improve-search-relevance) | Semantic relevance models | Search-result excerpt only; no Etsy runtime LLM query understanding found |
| Pinterest 2019 [universal search](https://medium.com/pinterest-engineering/building-a-universal-search-system-for-pinterest-e4cb03a898d4) | Original blending component | Snippet only |
| Walmart [KDD 2023](https://www.cse.scu.edu/~yfang/KDD_2023_queryUnderstanding.pdf), Airbnb [CASTLE via alphaxiv](https://www.alphaxiv.org/abs/2605.21812), Airbnb [careers listing](https://careers.airbnb.com/positions/8065789/) | Product-type classification, synthetic-query judging, "query intelligence" scope | Not readable or secondary rendering |
| Coveo [ART](https://docs.coveo.com/en/1013/), [pipelines](https://docs.coveo.com/en/1611/); Algolia [custom ranking](https://www.algolia.com/doc/guides/ranking/custom-ranking/) | Pipeline and ranking terms | Snippets only; one Coveo page returned an error |
| [ByteByteGo](https://blog.bytebytego.com/p/why-doordash-instacart-and-uber-eats), [InfoQ](https://www.infoq.com/news/2025/08/instacart-elasticsearch-postgres) | Editorial framing | Not company wording |

**Not read, so no claim rests on them:** Shopify taxonomy posts, Airbnb's older ranking papers, Etsy's deep-learning ranking post, the Chang and Deng chapter texts, the RRF paper body, and the OpenSearch hybrid-search page body. Amazon has no production-stack source; only the ESCI and spelling-correction papers were found.

## Conclusion

The renaming effort pays off unevenly. The retrieval, fusion, pre-ranking, ranking, re-ranking and offline-evaluation names are well supported, so those renames are cheap and safe. The renames with the most architectural meaning are the guardrail and snapshot classes, where the evidence supports the pattern (closed vocabulary in, validated output, query-keyed cache, small model only for misses) but not the class names. Name those descriptively and say plainly that no shared industry term exists.

The vocabulary audit also shows where the architecture, not the naming, is thin. Every company that reports gains from offline query understanding or distilled rankers pairs them with a judge or labelled golden set and an experimentation layer. This repository has neither, and its ranking modules have no logged feedback to train on. Adding a feedback log, a calibrated judge and an experiment harness would do more to match the industry shape than any rename.
