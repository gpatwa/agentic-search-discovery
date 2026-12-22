# Vendor reference architectures and vocabulary for hybrid search (Google, Vespa, Elastic, OpenSearch, Algolia, Coveo)

Research date: 2026-12-04. Most pages carry no visible date or version; versions are noted where the page states them. Fetches were made through a summarising fetch tool, so quotes are short paraphrases of the tool output, not verbatim page text unless in quotation marks. Several OpenSearch docs pages could not be read on the rendered site (navigation consumed the fetch window), so the OpenSearch documentation source markdown on GitHub was used; the equivalent rendered pages are listed next to each GitHub link.

## 1. Stage and component names: query processing, retrieval, ranking, fusion, reranking, LTR, pipelines

### Takeaway
Across vendors the common shape is: (query-side processing) -> (first-stage retrieval: lexical and/or vector, "retrievers"/"match phase") -> (fusion by RRF or normalised weighted sum) -> (one or more rerank/rescore stages, often a cross-encoder or LTR model). "Hybrid search", "reciprocal rank fusion (RRF)", "reranking", "learning to rank" and "vector/kNN search" are the portable terms. Pipeline/profile/phase names for configuring this are vendor-specific.

### Cited Findings

**Vespa**
- Vespa uses three named phases configured inside a `rank-profile`: match phase (retrieval "close to the data" on content nodes using top-k operators such as weakAnd/WAND and nearest neighbor), `first-phase` (evaluated on all hits retrieved by the query logic), and `second-phase` (re-ranks the top hits per content node with a more expensive expression; default top 100 per node; `total-rerank-count` bounds it globally) — [Vespa phased ranking](https://docs.vespa.ai/en/ranking/phased-ranking.html)
- `global-phase` runs in the stateless container after content nodes return merged top hits; default re-ranks the 100 globally best hits (`rerank-count`); supports cross-hit normalisation such as `reciprocal_rank_fusion` and is commonly used for ONNX cross-encoder models — [Vespa phased ranking](https://docs.vespa.ai/en/ranking/phased-ranking.html)
- A rank profile is "named collections of score calculations, and ranking phases"; profiles can inherit from one another — [Vespa hybrid search tutorial (source)](https://raw.githubusercontent.com/vespa-engine/documentation/master/en/learn/tutorials/hybrid-search.md) (rendered at https://docs.vespa.ai/en/learn/tutorials/hybrid-search.html; rendered URL not itself fetched), [Vespa phased ranking](https://docs.vespa.ai/en/ranking/phased-ranking.html)
- Vespa tutorial defines hybrid search as combining lexical and embedding-based retrieval; example profiles `bm25`, `semantic`, `hybrid-rrf` (uses a reciprocal rank feature in the global phase) and `hybrid-linear-normalize` (`normalize_linear(bm25_score) + normalize_linear(cosine)`) — [Vespa hybrid search tutorial (source)](https://raw.githubusercontent.com/vespa-engine/documentation/master/en/learn/tutorials/hybrid-search.md)
- Vector retrieval is the YQL operator `{targetHits:k}nearestNeighbor()`; text is embedded with an "embedder" component (`embed` at indexing, `embed(@user-query)` at query time) — [Vespa hybrid search tutorial (source)](https://raw.githubusercontent.com/vespa-engine/documentation/master/en/learn/tutorials/hybrid-search.md)
- Vespa docs navigation lists "Document processors", "Request-response processing", "Query rewriting", "Searcher re-ranking", "Query profiles", and ML model pages for ONNX, XGBoost, LightGBM, TensorFlow — [Vespa docs nav (via 404 page of ranking.html)](https://docs.vespa.ai/en/ranking/ranking.html) (nav only; no definitions read)

**Elasticsearch**
- "Hybrid search runs full-text search and vector search in one request"; Elastic recommends RRF for it, and `semantic_text` as the recommended managed workflow — [Elastic hybrid search](https://www.elastic.co/docs/solutions/search/hybrid-search)
- Retrievers are a multi-stage retrieval pipeline in one `_search` call, nestable as a "retriever tree"; added in 8.14.0, GA in 8.16.0; `sub_searches` RRF approach deprecated as of 8.16.0 — [Elastic retrievers overview](https://www.elastic.co/docs/solutions/search/retrievers-overview)
- Elastic taxonomy: first-stage retrievers (standard, kNN); compound retrievers: combiners (RRF, Linear = weighted normalised sum), rerankers (Rescorer, Text Similarity Re-ranker, a cross-encoder), plus Pinned, Rule (query rules) and Diversify (MMR, preview). The page distinguishes first-stage and second-stage rerankers — [Elastic retrievers overview](https://www.elastic.co/docs/solutions/search/retrievers-overview)
- Learning to rank (LTR): trained ML model, usually a second-stage re-ranker over first-stage retrieval, applied as a rescorer; training happens outside Elasticsearch (XGBoost/LambdaMART, Eland to import); only inference runs in the cluster — [Elastic LTR](https://www.elastic.co/docs/solutions/search/ranking/learning-to-rank-ltr)
- LTR features come in three groups: document, query, query-document features; extracted via templated queries at training and query time — [Elastic LTR](https://www.elastic.co/docs/solutions/search/ranking/learning-to-rank-ltr)

**OpenSearch**
- A search pipeline is an ordered list of search processors that intercepts a query, processes it, then processes the results; intended for "result rerankers, query rewriters"; request/response processing run on the coordinating node — [OpenSearch search pipelines (source md)](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_search-plugins/search-pipelines/index.md) (rendered: https://docs.opensearch.org/latest/search-plugins/search-pipelines/index/)
- Three processor kinds: search request processor, search response processor, search phase results processor (runs between phases on the coordinating node) — same source
- Built-in user-defined processors listed on the rendered docs include Collapse, Filter query, ML inference (request/response), Neural query enricher, Neural sparse query two-phase, Normalization, Oversample, Personalize search ranking, Rename field, Rerank, Retrieval-augmented generation, Score ranker, Script, Sort, Split, Truncate hits, Hybrid score explanation — [OpenSearch search pipelines index](https://docs.opensearch.org/latest/search-plugins/search-pipelines/index/)
- `normalization-processor` (since 2.10) is a search phase results processor between the query and fetch phases; normalisation `min_max` (default), `l2`, `z_score`; combination `arithmetic_mean` (default), `geometric_mean`, `harmonic_mean`; optional weights summing to 1.0 — [Normalization processor (source md)](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_search-plugins/search-pipelines/normalization-processor.md) (rendered: https://docs.opensearch.org/latest/search-plugins/search-pipelines/normalization-processor/)
- `score-ranker-processor` (since 2.19) is a rank-based phase results processor using RRF to merge `hybrid` query clauses; `rank_constant` default 60 (range 1-10000); weights optional — [Score ranker processor (source md)](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_search-plugins/search-pipelines/score-ranker-processor.md) (rendered: https://docs.opensearch.org/latest/search-plugins/search-pipelines/score-ranker-processor/)
- Hybrid query is a compound query ("Hybrid" under Query DSL compound queries); "Neural query enricher" and neural sparse processors indicate neural search is configured as query-time processors — nav only: [OpenSearch hybrid search docs](https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/index/) (body not read)

**Algolia**
- NeuralSearch is described as hybrid (keyword + vector). Stages: (1) retrieval of keyword and vector lists separately, (2) tie-breaking per list (keyword list uses full tie-breaking; vector list uses only non-text steps: geo distance, optional filters, custom ranking), (3) merge after score normalisation, controlled by presets `conservative`, `expanded_reach`, `append_only`, `default`, `custom` — [Algolia NeuralSearch](https://www.algolia.com/doc/guides/ai-relevance/neuralsearch/)
- Settings: `semanticBlendWeight`, `minHitsForSemantic`, `usePositionalSemanticRanking`, "Semantic Precision" — [Algolia NeuralSearch](https://www.algolia.com/doc/guides/ai-relevance/neuralsearch/)
- Algolia's lexical ranking is a tie-breaking algorithm over ordered ranking criteria, with "custom ranking" as last criterion; precision of custom attributes matters — [Algolia custom ranking (search result summary)](https://www.algolia.com/doc/guides/ranking/custom-ranking/) (page itself not fetched; search-snippet derived)
- Query-side tools: synonyms (regular, one-way, alternative corrections, placeholders), typo tolerance, query rules, AI Synonyms — [Algolia synonyms guide](https://www.algolia.com/doc/guides/managing-results/optimize-search-results/)

**Coveo**
- A query pipeline applies different relevance tuning, filtering and ML features depending on the search interface; ML models must be attached to a pipeline — [Coveo query pipelines](https://docs.coveo.com/en/1611/) (via search snippet; page not fetched)
- ART (Automatic Relevance Tuning) learns from queries and clicks; Semantic Encoder (SE) is vector retrieval at the index stage after query processing, and feeds RGA (generative answering) and passage retrieval — [Coveo ART](https://docs.coveo.com/en/1013/), [Coveo order of execution](https://docs.coveo.com/en/1376/) (search snippets only; the order-of-execution page returned HTTP 503 on fetch)

**Google (Vertex AI Search / AI Commerce Search)**
- Naming churn: the product has been called Vertex AI Search, AI Applications, Agent Builder, Enterprise Search, Generative AI App Builder; now "Agent Search" is a child of AI Applications; API is Discovery Engine (`discoveryengine.googleapis.com`) — [Google intro](https://docs.cloud.google.com/generative-ai-app-builder/docs/introduction)
- Vocabulary: data stores, search, self-learning ranking models driven by user events (clickstream), recommendations — [Google intro](https://docs.cloud.google.com/generative-ai-app-builder/docs/introduction)
- Commerce: catalog + user events feed both search and recommendations; business rules (serving controls) to be used sparingly and validated by A/B experiments; "Never cache personalized results" — [Google retail overview](https://docs.cloud.google.com/retail/docs/overview)
- Requests go via a placement naming a serving config; controls (boost, bury, redirect, etc.) apply only if attached to the serving config; limit 100 controls per config (1,000 for redirects); Google advises starting with minimal or zero serving controls because boost/bury interfere with learned ranking — [Serving control rules](https://docs.cloud.google.com/retail/docs/serving-control-rules)
- Query expansion = incremental loosening of constraints, set per request via `queryExpansionSpec`; triggers if fewer than 3 products returned (per search-snippet) — [Query expansion](https://docs.cloud.google.com/retail/docs/result-size)
- Natural-language query text undergoes automatic linguistic analysis and spell correction — [Get search results](https://docs.cloud.google.com/retail/docs/search-basic) (search snippet only)

### Inferences
- Portable layer names (appear in at least 3 vendors): hybrid search, RRF, reranking/rescoring, learning to rank / ML ranking models (Vespa, Elastic, OpenSearch, Algolia, Coveo, Google), vector/kNN/nearest-neighbor retrieval, synonyms, typo tolerance/spell correction (Algolia, Google, Coveo ART-adjacent), query rules/serving controls, normalisation then weighted combination as the alternative to RRF (Vespa `normalize_linear`, Elastic Linear, OpenSearch normalization-processor, Algolia merge after normalisation).
- Vendor-specific: Vespa rank-profile/first-phase/second-phase/global-phase; Elastic retriever tree; OpenSearch search pipeline and phase results processor; Algolia presets/custom ranking/tie-breaking; Coveo query pipeline/ART/Semantic Encoder; Google serving config/placement/data store.
- A neutral stage vocabulary that maps onto all: query understanding -> candidate generation (lexical + vector) -> fusion -> reranking -> business rules/controls -> response (optionally generation).

### Gaps
- Elastic and OpenSearch query-understanding pages (query rewriting, spell correction as named stages) were not read; Vespa query-rewriting and Google query-understanding pages were only seen by title/snippet.
- Coveo pipeline stage order not verified (page 503). Algolia custom-ranking and Coveo claims rely on search snippets.
- Algolia "AI Re-Ranking"/"Dynamic Re-Ranking" and Elastic `rule`/`semantic_text` details were not verified.

## 2. Offline/online split, indexing pipeline, embedding generation, evaluation

### Takeaway
Vendors consistently separate offline work (indexing/embedding, judgment lists, model training, evaluation) from online serving. Evaluation vocabulary is shared: judgment lists (graded relevance), query sets, and nDCG/MAP/precision.

### Cited Findings
- OpenSearch Search Relevance Workbench components: query sets, search configurations, judgments, experiments; experiment types `PAIRWISE_COMPARISON`, `POINTWISE_EVALUATION`, `HYBRID_OPTIMIZER`; metrics Coverage@k, Precision@k, MAP@k, NDCG@k; results stored in index `search-relevance-evaluation-result` — [Evaluate search quality (source md)](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_search-plugins/search-relevance/evaluate-search-quality.md)
- Workbench also lists pages: Comparing single queries, Comparing query sets, Optimizing hybrid search, Monitoring search quality, Relevance agent — [OpenSearch workbench nav](https://docs.opensearch.org/latest/search-plugins/search-relevance/using-search-relevance-workbench/) (titles only)
- Elastic LTR: judgment list = query-document pairs with binary or graded labels (example 0-4), from humans or click behaviour; nDCG or MAP as training objective; training offline, inference in cluster — [Elastic LTR](https://www.elastic.co/docs/solutions/search/ranking/learning-to-rank-ltr)
- Vespa: embedders convert text to vectors at indexing time (`embed` in schema) and at query time; ONNX/XGBoost/LightGBM models trained elsewhere are evaluated in rank profiles — [Vespa hybrid tutorial (source)](https://raw.githubusercontent.com/vespa-engine/documentation/master/en/learn/tutorials/hybrid-search.md), [Vespa phased ranking](https://docs.vespa.ai/en/ranking/phased-ranking.html)
- Google: ranking models are self-learning from user events; business rules should be validated with A/B experiments; integration "in the order of weeks" and data-quality dashboards flag data/schema issues — [Google retail overview](https://docs.cloud.google.com/retail/docs/overview), [Google intro](https://docs.cloud.google.com/generative-ai-app-builder/docs/introduction)
- Coveo: ART learns from behavioural signals (queries, clicks), not explicit thumbs feedback — [Coveo ART](https://docs.coveo.com/en/pakd0065/) (snippet)

### Inferences
- "Judgment list", "query set", "nDCG" are standard (OpenSearch, Elastic; nDCG named in both). Not found in Vespa/Algolia/Coveo/Google pages read, so treat as two-vendor confirmed plus general IR convention.
- Ingest pipeline vocabulary: OpenSearch ingest pipelines and Elastic ingest pipelines were not fetched; Vespa calls this "document processors"/indexing expressions (nav title only).

### Gaps
- No page read on Elastic ingest pipelines or `semantic_text` inference at ingest; no OpenSearch ingest/neural-search ingestion page read; no Coveo or Algolia evaluation/A-B pages read; no Vespa evaluation docs read.

## 3. LLM use for query understanding or generative search, safely

### Takeaway
Concrete vendor guardrail material found: OpenSearch ML Commons input/output guardrails, Google's check-grounding API, and Elastic's grounding-by-retrieval pattern. No vendor page read specifically prescribes validating LLM query-rewrite output.

### Cited Findings
- OpenSearch guardrails: `local_regex` (since 2.13; stopwords index + regex) and `model` (since 2.15; a separate LLM returns accept/reject, validated by `response_validation_regex`), configured as `input_guardrail` and `output_guardrail`; violation yields HTTP 400 for the regex type — [OpenSearch guardrails (source md)](https://raw.githubusercontent.com/opensearch-project/documentation-website/main/_ml-commons-plugin/remote-models/guardrails.md); versions seen 2.13 to 3.8 on [guardrails docs](https://docs.opensearch.org/3.8/ml-commons-plugin/remote-models/guardrails/) (listed in search results)
- OpenSearch has a "Retrieval-augmented generation" search processor and "ML inference" request/response processors, i.e. LLM steps are pipeline stages — [OpenSearch search pipelines index](https://docs.opensearch.org/latest/search-plugins/search-pipelines/index/)
- Google check grounding API: answer candidate vs. up to 200 facts, returns support score 0-1, cited chunks, claim-level scores, citation threshold default 0.6; a claim counts as grounded only if the facts fully entail it; under 500 ms, intended to run per inference for RAG — [Check grounding](https://docs.cloud.google.com/generative-ai-app-builder/docs/check-grounding)
- Elastic RAG Playground: retrieve documents (default 3), pass as context to "ground" the answer; for follow-ups the LLM first rewrites the question as a standalone query. The article does not discuss citations or safety — [Elastic RAG Playground](https://www.elastic.co/search-labs/blog/rag-playground-introduction)
- Coveo: Semantic Encoder is required with RGA so answers are generated from the most relevant items — [Coveo ART/SE summary](https://docs.coveo.com/en/1611/) (snippet)

### Inferences
- A defensible pattern consistent with these sources: constrain the LLM to retrieved context (grounding), validate input and output separately (guardrails), score output against sources before display (grounding check), and keep generation as a separable stage after retrieval so it can be turned off.
- LLM-based query rewriting is shown by Elastic (follow-up question rewrite) but with no stated validation; any validation of rewrite output would be a design choice, not a vendor-documented practice found here.

### Gaps
- No Algolia, Vespa or Coveo guardrail guidance found/read; no vendor page found on schema-validating LLM query-understanding output; Vertex AI grounding-with-search/safety filters not read.

## 4. Which names are standard (3+ vendors) vs vendor-specific

### Takeaway
Standard: hybrid search; RRF (Vespa, Elastic, OpenSearch, and Algolia-adjacent merge; Google not confirmed); score normalisation plus weighted combination; vector/kNN/nearest-neighbor retrieval; reranking (Vespa second/global phase, Elastic rescorer/text similarity re-ranker, OpenSearch rerank processor); learning to rank; synonyms; typo tolerance/spell correction; query rules/serving controls; judgment lists/nDCG (two vendors confirmed).

### Cited Findings
| Concept | Vespa | Elastic | OpenSearch | Algolia | Coveo | Google |
|---|---|---|---|---|---|---|
| Hybrid search | yes (tutorial) | yes | yes (hybrid query) | NeuralSearch (hybrid) | Semantic Encoder + lexical | not confirmed in pages read |
| RRF | `reciprocal_rank_fusion` in global-phase | RRF retriever | score-ranker-processor | not stated (preset merge) | not found | not found |
| Normalise + weighted combine | `normalize_linear` | Linear retriever | normalization-processor | merge after normalisation | not found | not found |
| Reranking | second-phase, global-phase | rescorer, text similarity re-ranker | rerank processor | not verified | ART (behavioural) | self-learning ranking |
| LTR / ML ranking models | ONNX/XGBoost/LightGBM | LTR rescorer | ML inference processors; LTR not read | not verified | ART | ranking models |
| Pipeline concept | rank profile | retriever tree | search pipeline | n/a | query pipeline | serving config |
| Rules/controls | query profiles (nav) | rule/pinned retrievers | not read | query rules | pipeline rules (not read) | serving controls |
| Judgment/query sets/nDCG | not read | judgment list, nDCG | query sets, judgments, NDCG@k | not read | not read | not read |

Sources for the table: those cited in sections 1 and 2 above.

### Inferences
- Names confirmed in at least three vendors by pages read: hybrid search (Vespa, Elastic, OpenSearch, Algolia), reranking (Vespa, Elastic, OpenSearch), normalisation+weighted combination (Vespa, Elastic, OpenSearch, Algolia), nearest-neighbor/kNN/vector retrieval (Vespa, Elastic, OpenSearch, Algolia, Coveo), synonyms and rules (Algolia, Elastic rule retriever, Google serving controls). RRF is confirmed in three (Vespa, Elastic, OpenSearch).
- Vendor-specific: rank profile, phases, retriever tree, search phase results processor, presets, query pipeline, serving config, placement, Agent Search naming.

### Gaps
- Google and Coveo cells marked "not found" mean not found in pages read, not that the feature is absent.
- "Query understanding" as a named stage was not found as a standard heading in any page read; vendors describe it through concrete features (synonyms, typo tolerance, query rewriting, query expansion, rules).
