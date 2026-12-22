# Delivery marketplaces (DoorDash, Instacart, Uber Eats): search and discovery architecture and terminology

Method note: WebFetch returned 403 for careersatdoordash.com and tech.instacart.com pages, so DoorDash blog content and the Instacart discovery post are read through secondary summaries (ZenML LLMOps database, search snippets, ByteByteGo). These are marked **[secondary]**. Pages read directly (company.instacart.com, uber.com/blog, arxiv.org) are marked **[primary]**. Dates are given where known. Nothing here is older than 2022 except where flagged.

## 1. What stages does each company's pipeline have, in order, and what does each call them?

### Takeaway
No company publishes a full, named end-to-end pipeline. The stage vocabulary is most explicit at Instacart (query understanding -> retrieval -> "ranking" -> "reranking"), at DoorDash (query understanding -> retrieval -> ranker -> whole-page layout) and least explicit at Uber (online query embedding -> pre-filters -> ANN top-k -> optional "micro-re-ranking" -> "downstream rankers"). Terms such as first-pass/second-pass, blending and feature store appear only partly (Uber "feature store tables"; Instacart "Whole Page Ranker"). Where I give an order below that a source does not state, it is flagged as inference.

### Cited Findings

**Instacart**
- Retrieval produces a merged candidate set; "the top k candidates go to ranking, then reranking, which produces the final results list." The post gives few details on these later stages. **[primary]**, May 29, 2025 — [How Instacart Built a Modern Search Infrastructure on Postgres](https://company.instacart.com/tech-innovation/how-instacart-built-a-modern-search-infrastructure-on-postgres)
- Query-understanding (QU) components named: Query Category Classification, Query Rewrites (three types: Substitutes, Broader queries, Synonyms), Semantic Role Labeling (SRL: product, brand, attributes). Spell correction is not discussed in that post. **[primary]**, Nov 21, 2025 — [Building The Intent Engine](https://company.instacart.com/tech-innovation/building-the-intent-engine-how-instacart-is-revamping-query-understanding-with-llms)
- Talk summary lists QU as "normalization, tagging, classification, and category classification"; taxonomy of roughly 10,000 labels (about 6,000 commonly used); query populations called head, torso and tail; "zero-result queries" are a tracked problem class. **[secondary]**, 2025 — [ZenML summary of Instacart AI Engineer talk](https://www.zenml.io/llmops-database/llm-enhanced-search-and-discovery-for-grocery-e-commerce); talk page: [ai.engineer](https://ai.engineer/talks/how-instacart-transformed-its-search-and-discovery-using-an-llm-driven-approach)
- Coordination problem among separate QU models: a brand tagger recognised "Humm" (kombucha brand) while a spell corrector changed it to "hummus". This is how spell correction appears in their vocabulary, as a separate QU model. **[secondary]** (search-result snippet of the talk), 2025 — [AI Engineer talk page](https://www.ai.engineer/talks/PjaVHm_3Ljg-instacart-transformed-its-search-discovery-using)
- Discovery content (substitutes, complementary items) is generated offline, stored in a key-value store keyed by query, each item run through the existing search engine to find products, then dedup and "diversity-based reranking"; a "Whole Page Ranker" decides where the new carousels appear, balancing relevance against revenue. This is the closest thing to a "blending" stage at any of the three. **[secondary]**, 2024 — [ZenML summary of "Supercharging discovery in search with LLMs"](https://www.zenml.io/llmops-database/using-llms-to-enhance-search-discovery-and-recommendations); original: https://tech.instacart.com/supercharging-discovery-in-search-with-llms-556c585d4720 (403, not read)

**DoorDash**
- Search engine history: moved off Elasticsearch to an in-house engine built on Apache Lucene with three components, Indexer, Searcher and Broker; each "search stack" is isolated. Reason given: Elasticsearch lacked internal capabilities for query understanding and ranking and replicated full documents. Reported results: two-fold store-retrieval latency reduction, four-fold fleet-cost reduction. **[secondary]** (search snippets of the DoorDash post, not opened), older material (about 2022-2023) — [Introducing DoorDash's in-house search engine](https://careersatdoordash.com/blog/introducing-doordashs-in-house-search-engine/)
- Ranking: earlier Elasticsearch script scoring with a logistic-regression ranking function, later a pointwise learning-to-rank model with search-context features; pairwise ranking stated as a future plan. **[secondary]**, about 2022-2024 — same search snippet source as above; ByteByteGo: [How DoorDash's in-house search engine...](https://blog.bytebytego.com/p/how-doordashs-in-house-search-engine)
- Query-side stages in the LLM retrieval post: "query segmentation", then "entity linking" to a product knowledge graph; document side is items annotated with taxonomy metadata (dietary preference, flavor, category, quantity). Validation by post-processing checks plus manual audits of samples; query signals then feed rankers retrained on new engagement patterns. **[secondary]**, 2024 — [ZenML summary of "How DoorDash leverages LLMs for better search retrieval"](https://www.zenml.io/llmops-database/llms-for-enhanced-search-retrieval-and-query-understanding); original [careersatdoordash.com](https://careersatdoordash.com/blog/how-doordash-leverages-llms-for-better-search-retrieval/) (403, not read)
- 2026 query-intent system terms (Figure 2): "multi-source evidence retrieval", "dual-intent reasoning engine", "pluggable disambiguation layer" (which populates a production cache), catalog retrieval as "Stage 1 Semantic Retrieval" (ANN over dense index) then "Stage 2 Fuzzy Refinement", and "Agentic External Search" (web-search tool). **[primary]**, Mar 2, 2026 (arXiv, SIGIR SIRIP 2026) — [Agentic Multi-Source Grounding for Enhanced Query Intent Understanding: A DoorDash Case Study](https://arxiv.org/html/2603.01486v1)
- Evaluation framing treats the page as spatial: AutoEval's metric is "Whole-Page Relevance (WPR)", which covers "retrieval, ranking, post-processing, and layout composition". **[secondary]**, Apr 30, 2025 — [ZenML summary of AutoEval](https://www.zenml.io/llmops-database/llm-powered-search-evaluation-system-for-automated-result-quality-assessment); original https://careersatdoordash.com/blog/doordash-llms-to-evaluate-search-result-pages/

**Uber Eats**
- Flow as described: online query embedding, then boolean pre-filters (hexagon, city_id, doc_type, fulfillment_types), then ANN top-k retrieval per vertical, then an optional lightweight "micro-re-ranking" step, then handoff to "downstream rankers". The article does not name stages such as query understanding, first-pass/second-pass ranking or blending. **[primary]**, Apr 14, 2026 — [Evolution and Scale of Uber's Delivery Search Platform](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/)
- Document embeddings are computed at the store/item level, joined to the catalog and stored in "feature store tables" keyed by entity IDs, serving both retrieval and ranking models. **[primary]**, same Uber post.
- Companion paper: "Scaling Multilingual Semantic Search in Uber Eats Delivery" (Ling, Liu, Chen, Nagar, Yang, Parsana), arXiv v1 Jan 27, 2026, v3 Mar 11, 2026; six markets, three verticals (stores, dishes, grocery/retail). **[primary]** — [arXiv 2603.06586](https://arxiv.org/abs/2603.06586)

### Inferences
- Reasonable generic mapping for the project's vocabulary: Instacart "ranking then reranking" is roughly first-pass then second-pass/re-ranking; Uber "micro-re-ranking" is a light pre-ranker-style step before downstream rankers; DoorDash/Instacart "whole page" ranker/metric is the blending/layout stage. The mapping is mine, not the companies' wording.
- "Query understanding" is the common label at Instacart and DoorDash ("query understanding"/"intent understanding"); Uber's public material starts at the retrieval/embedding stage.

### Gaps
- No primary text found naming "first-pass" or "second-pass" ranking at any of the three.
- DoorDash post bodies and the Instacart discovery post could not be read (403); their quotes come via ZenML summaries and snippets.
- No Uber source found on its query understanding, spell correction or rankers (only retrieval is covered in the two Uber sources read).
- No source found on Vespa or OpenSearch at any of the three; Uber uses "Apache Lucene Plus", DoorDash a Lucene-based in-house engine, Instacart Postgres.

## 2. How do they use LLMs, and how is model output kept off the request path or bounded?

### Takeaway
All three keep generative LLM output off, or tightly bounded on, the request path: DoorDash and Instacart run LLMs offline in batch and serve cached results (Instacart adds a small distilled real-time model for the tail); Uber uses the LLM only as a fine-tuned embedding backbone, with no generative LLM described in the ranking path. Bounding techniques are candidate restriction (RAG from a closed taxonomy), structured output, guardrails and caches.

### Cited Findings

**Instacart [primary]** ([Building The Intent Engine](https://company.instacart.com/tech-innovation/building-the-intent-engine-how-instacart-is-revamping-query-understanding-with-llms), Nov 21, 2025)
- Query category classification: retrieve top-K converted categories for the query, LLM re-ranks them using injected Instacart context, then a semantic-similarity guardrail is applied. Post-processing guardrails validate outputs against the product taxonomy and filter hallucinations.
- Context engineering / RAG injects conversion history, catalog data and embedding-ranked brands into prompts.
- Teacher/student split: an offline RAG pipeline produces high-quality tags for head queries (cached) and training data; a fine-tuned Llama-3-8B (LoRA) handles cache misses (tail). Described as performing "on par" with the larger model it learned from.
- Only about 2% of queries needed real-time inference. Out-of-the-box real-time model took nearly 700 ms on A100; LoRA adapter merging plus H100 reached the ~300 ms target; FP8 quantization cut latency ~10% but slightly reduced recall, so it was not deployed.
- SRL uses a hybrid: cache for head queries, real-time model for tail.
- Query rewrites: three types, each with its own prompt (chain-of-thought and few-shot).

**Instacart discovery [secondary]** ([ZenML](https://www.zenml.io/llmops-database/using-llms-to-enhance-search-discovery-and-recommendations), 2024): LLM content generated in an offline batch job with JSON-structured output and QU annotations in the prompt; served from a key-value store at runtime; limitations stated: bounded by products users already engage with, daily batch limits freshness, quality depends on QU accuracy.

**DoorDash [secondary]** ([ZenML](https://www.zenml.io/llmops-database/llms-for-enhanced-search-retrieval-and-query-understanding), 2024)
- Hard vs soft constraints: dietary restrictions enforced as MUST conditions, less strict attributes such as flavor as SHOULD conditions. Segments are classified into a taxonomy and linked to knowledge-graph concepts (example: "no-milk" -> "dairy-free").
- RAG as guardrail: embeddings for queries and taxonomy concepts; ANN returns the top 100 candidate concepts per query (capped for context window and noise); the LLM may link only to those candidates. Reported segmentation hallucination below 1%; mitigations: structured output, candidate restriction, post-processing validation, manual audits.
- Offline batch LLM inference on fixed query sets is accurate but has scalability, maintenance and staleness problems, so embedding retrieval, BM25 and rules handle new or unseen queries. No real-time LLM inference described.

**DoorDash 2026 paper [primary]** ([arXiv 2603.01486](https://arxiv.org/html/2603.01486v1), Mar 2, 2026)
- LLM emits an ordered pair (primary intent, optional secondary intent), set size capped at 2; a "Pairwise Override" function with a whitelist of conflict pairs derived from historical win rates resolves to a single final intent. Business rules (for example "Restaurant-First Hierarchy") injected via a dynamic example bank.
- Deployed as an offline batch-and-cache system covering 95.9% of daily search; real-time inference via distilled "Student" models is named as future work. Latency not reported.
- Agentic web-search tool invoked for long-tail/cold-start queries not in the catalog.
- Secondary corroboration of a 2026 cost-reduction piece (more than 98% provider-cost cut by decoupling retrieval from reasoning) appears only in a search snippet citing [InfoQ](https://infoq.com/news/2026/11/doordash-decoupled-search); not opened. **[secondary, unverified]**
- Search snippet only: a 2026 DoorDash post on small language models for search ads says an offline LLM generates relevance labels, then a smaller bi-encoder is trained for low-latency online prediction (distillation pattern). **[secondary, unverified]**, June 15, 2026 per snippet — https://careersatdoordash.com/?p=16312 (not opened)

**Uber [primary]** ([Uber blog, Apr 14, 2026](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/))
- LLM used as embedding backbone: two-tower model on a Qwen backbone, fine-tuned on in-house Uber Eats data; one model for all verticals and markets. Query tower online; document tower offline. Generative LLM in the ranking path not described. Paper says Qwen2, InfoNCE with in-batch negatives plus Triplet-NCE for hard negatives, and Matryoshka Representation Learning (MRL). [arXiv 2603.06586](https://arxiv.org/abs/2603.06586)

**Secondary comparison** ([ByteByteGo](https://blog.bytebytego.com/p/why-doordash-instacart-and-uber-eats)): characterises LLM depth as shallow (DoorDash), middle (Instacart), deep (Uber embeddings). This is an editorial framing, not company wording. **[secondary]**

### Inferences
- Common safety pattern for an LLM-ready boundary: closed vocabulary or candidate set in, schema-constrained structured output, post-validation against taxonomy, cache keyed by normalised query, small distilled model only for cache misses.
- Instacart's 2% real-time share and DoorDash's 95.9% cache coverage give concrete numbers on how little of traffic needs live model calls.

### Gaps
- DoorDash 2026 paper does not state latency or how ground-truth labels were produced.
- No source found on Uber using LLMs for query rewriting or relevance judging.

## 3. What retrieval stack do they use, and how are lexical and vector results combined?

### Takeaway
Three different stacks: Instacart on sharded Postgres (GIN full-text plus pgvector hybrid, formerly FAISS beside Postgres), Uber on "Apache Lucene Plus" with HNSW and lexical fields plus pre-filters, DoorDash on an in-house Lucene-based engine with a hybrid of keyword, BM25, embedding and rule methods. Only Instacart documents how lexical and vector results are merged.

### Cited Findings
- Instacart evolution: Elasticsearch, then Postgres full-text (GIN, modified ts_rank), then FAISS standalone ANN (per-retailer HNSW) in parallel with Postgres, then hybrid search in Postgres with pgvector. In the FAISS era, "the application layer merged results into one list with a linear ranking model, then passed the top k to ranking and reranking". In the pgvector era both run inside Postgres and real-time availability is a pre-filter for semantic search. FAISS lacked attribute filtering, forcing overfetching. Bi-encoder based on Hugging Face MiniLM-L3-v2. pgvector A/B test: 6% drop in zero-result searches. ML features and model coefficients stored in separate Postgres tables and joined in SQL. **[primary]**, May 29, 2025 — [Instacart on Postgres](https://company.instacart.com/tech-innovation/how-instacart-built-a-modern-search-infrastructure-on-postgres)
- Caveat on Elasticsearch: a former Instacart engineer says it was not fully removed (per a search summary, not verified at the source). **[secondary]** — [InfoQ](https://www.infoq.com/news/2025/08/instacart-elasticsearch-postgres)
- Earlier Instacart embedding model paper (older, 2022): [An Embedding-Based Grocery Search Model at Instacart](https://arxiv.org/pdf/2209.05555) (title seen in search only, not read).
- Uber: "Apache Lucene Plus" is the "primary indexing and retrieval system"; ANN via HNSW graphs; vector index paired with "locale-aware lexical fields and boolean pre-filters" that run before ANN. Score fusion between lexical and vector not described. Reported experiments: lowering shard-level k from about 1,200 to about 200 gave 34% latency reduction and 17% CPU reduction with negligible recall impact; quantization (int7 scalar) more than halved latency vs fp32, recall kept above 0.95; MRL at 256 dimensions lost under 0.3% retrieval quality (English, Spanish) and cut storage nearly 50%; index refresh biweekly with blue/green embedding columns and non-prod replay of real queries comparing recall to production. **[primary]**, Apr 14, 2026 — [Uber blog](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/)
- DoorDash: hybrid for new/unseen queries combining embedding retrieval, BM25 and rules; ANN over taxonomy concepts (top 100) is used inside query understanding, not for item retrieval. **[secondary]** — [ZenML](https://www.zenml.io/llmops-database/llms-for-enhanced-search-retrieval-and-query-understanding)
- DoorDash 2026 catalog grounding: dense ANN retrieval of catalog entities, then re-ranking with weighted fuzzy score (TokenSet and PartialRatio) and threshold. **[primary]** — [arXiv 2603.01486](https://arxiv.org/html/2603.01486v1)
- DoorDash search stack Indexer/Searcher/Broker on Lucene (see section 1). **[secondary]**

### Inferences
- Instacart's "linear ranking model" merge of parallel lexical and ANN lists is the only documented fusion; Uber and DoorDash public material does not show reciprocal-rank-fusion or similar.
- Pre-filter before ANN (availability at Instacart; geography/fulfillment at Uber) is a shared design lesson.

### Gaps
- No source found on how DoorDash fuses keyword and vector item retrieval at serving time.
- Instacart's later ranking/reranking models and features are not detailed.
- Feature store terminology appears only at Uber ("feature store tables"); none found for DoorDash/Instacart in sources read.

## 4. How do they evaluate relevance offline and online?

### Takeaway
DoorDash has the most explicit LLM-judging story (AutoEval with a whole-page metric, explicitly not nDCG). Instacart relies on human labels and offline precision/recall for QU, LLM-as-judge for discovery content, and A/B tests. Uber's published evidence is recall-centred offline replay and controlled latency/recall experiments, with no relevance-labelling method described.

### Cited Findings
- DoorDash AutoEval: query sampling stratified by intent, frequency, geography and daypart; task-specific prompt templates (dish-to-store, cuisine-to-store, store-name matching); structured LLM judgments aggregated into WPR; external raters audit samples; internal experts build a "golden dataset" with justified labels; primary model GPT-4o (base and fine-tuned), chain-of-thought order exact match, then substitute, then off-target. Reported: 98% faster relevance-judgment turnaround, about nine-fold evaluation capacity. Summary notes the baseline was crowd annotators, not domain experts. nDCG not used since it assumes a vertical list; WPR weights blocks by visual prominence across a 2D layout and is used for daily production monitoring. **[secondary]**, Apr 30, 2025 — [ZenML](https://www.zenml.io/llmops-database/llm-powered-search-evaluation-system-for-automated-result-quality-assessment); original https://careersatdoordash.com/blog/doordash-llms-to-evaluate-search-result-pages/
- DoorDash retrieval results: popular-dish carousel trigger rate up nearly 30%; WPR for dish-intent queries up over 2%; ranker retraining on diverse engagement data added about 1.6% WPR. **[secondary]** — [ZenML](https://www.zenml.io/llmops-database/llms-for-enhanced-search-retrieval-and-query-understanding)
- DoorDash 2026 paper: accuracy vs ground truth on benchmarks Branded* (N=7,809), Retail (7,988), Tail synthetic (2,335), SOT (12,651); on SOT overall 94.0% vs legacy hybrid BERT+LLM 89.4% (+4.6 pp) and ungrounded Gemini-2.5-flash 83.1%; ablation on SOT Tail: baseline 77.7%, +Catalog 86.0%, +Agentic Search 89.2%, full 90.7%. How labels were created is not described. **[primary]** — [arXiv 2603.01486](https://arxiv.org/html/2603.01486v1)
- DoorDash LLM-as-a-judge for natural language search (dated May 14, 2026 per snippet) argues CTR and null rate are lagging and noisy. **[secondary, unverified snippet]** — https://careersatdoordash.com/?p=15853 (not opened); see also [daily.dev](https://app.daily.dev/posts/llm-as-a-judge-evaluating-natural-language-search-qzclaql93)
- Instacart intent-engine post: offline, query rewrites over 95% coverage with 90%+ precision (coverage up from 50% per ByteByteGo); category classifier fine-tuned model 96.4% precision, 95% recall, 95.7% F1 (baseline 95.4/96.2/95.8). Human evaluation is mentioned as the costly source of clean labels; no LLM-as-judge described in this post. A/B: real-time LLM improved bottom-2% (tail) query quality; post reports "average scroll depth" down 6% with marginal latency increase (the post's direction is as reported; interpret as a benefit of finding results sooner, my reading), and complaints about tail results down 50%. **[primary]**, Nov 21, 2025 — [Intent Engine](https://company.instacart.com/tech-innovation/building-the-intent-engine-how-instacart-is-revamping-query-understanding-with-llms)
- Instacart talk and discovery post: LLM-as-a-judge used for generated discovery content (prompted as an e-commerce recommendation expert scoring likely purchase) and for hallucination/requirement checks; team says evaluation was "far more important and far more difficult than anticipated"; online A/B exposed misalignment manual review missed ("protein" -> chicken/tofu vs supplements/shakes). Reported 18% engagement lift for sequential-search-term inspirational content. **[secondary]** — [ZenML talk summary](https://www.zenml.io/llmops-database/llm-enhanced-search-and-discovery-for-grocery-e-commerce), [ZenML discovery summary](https://www.zenml.io/llmops-database/using-llms-to-enhance-search-discovery-and-recommendations)
- Instacart hybrid retrieval: offline lab-scale replay of production traffic for FAISS vs pgvector, then an online A/B (6% fewer zero-result searches). **[primary]** — [Instacart on Postgres](https://company.instacart.com/tech-innovation/how-instacart-built-a-modern-search-infrastructure-on-postgres)
- Uber: controlled experiments over shard-level k, quantization and MRL dimension; metrics are recall, retrieval-quality loss, latency, CPU, storage; serving-time checks verify query model ID matches index model ID; deployment gates check completeness, backward compatibility, correctness. No human or LLM relevance labelling or nDCG described. **[primary]** — [Uber blog](https://www.uber.com/blog/evolution-and-scale-of-ubers-delivery-search-platform/)

### Inferences
- For a project vocabulary: "golden dataset" (DoorDash), "whole-page relevance" (DoorDash), "head/torso/tail" (Instacart) are the reusable evaluation terms; nDCG is not the headline metric at any of the three in sources read.
- The model-ID-match serving check at Uber is a good example of a bounded-rollout safety control for embedding model versus index versions.

### Gaps
- No source found giving nDCG numbers or LLM-judge agreement statistics for Instacart or Uber.
- Experimentation platform terms (A/B infrastructure names, interleaving) not found for any of the three in the sources read.
- DoorDash 2025-2026 posts beyond AutoEval were only seen as snippets (careersatdoordash.com/?p=15853, ?p=16312, ?p=15529, ?p=14757, ?p=15781); worth a manual read if the writer needs them.

## Source index (reliability)
- Read directly, primary: Uber blog (Apr 14, 2026); arXiv 2603.06586 abstract (Uber); arXiv 2603.01486 (DoorDash, Mar 2026); Instacart Intent Engine (Nov 2025); Instacart Postgres search (May 2025).
- Not readable (403): careersatdoordash.com posts; tech.instacart.com posts. Content from ZenML, ByteByteGo and search snippets is secondary.
