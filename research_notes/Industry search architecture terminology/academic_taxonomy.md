# Academic and survey-level terminology for multi-stage search/recsys and their evaluation

## 1. Multi-stage ranking vocabulary (retrieval, pre-ranking, ranking, re-ranking, cascade/funnel)

### Takeaway
The accepted core is a funnel/cascade: **retrieval (a.k.a. candidate generation, matching)** then optional **pre-ranking**, then **ranking**, then optional **re-ranking/post-ranking**. Retrieval optimises recall and cheapness; ranking optimises precise ordering. "L0/L1/L2" is industry shorthand; I found no academic source defining it (see Gaps).

### Cited Findings
- YouTube (Covington et al., RecSys 2016) uses a two-stage design: a **candidate generation** model narrows the catalog, then a separate **ranking** model orders the candidates. This is the canonical industry citation for the two-stage recsys pattern. — [Google Research page](https://research.google/pubs/deep-neural-networks-for-youtube-recommendations/)
- Huang et al. survey of recsys retrieval: multi-stage cascade systems are common in industry; the pipeline is a "funnel" of rankers, each passing top-K items to the next. Retrieval and ranking are the two core stages; **pre-ranking and re-ranking are optional**. Retrieval prioritises recall, ranking prioritises precise ordering. — [arXiv 2407.21022](https://arxiv.org/html/2407.21022v2)
- The TOIS 2026 survey of industrial deep ranking (2012-2026) organises stages as **matching, pre-ranking, fine-grained ranking, post-ranking, and relevance ranking**, limited to methods validated online at scale. — [TOIS2026 DLTR PDF (author-hosted)](https://guyulongcs.github.io/files/TOIS2026_DLTR.pdf)
- Pre-ranking (e-commerce search): takes a very large candidate set from matching and passes the best few thousand to ranking; must trade effectiveness against latency; vector-product (two-tower-like) DNNs are common because item vectors can be precomputed and cached. — [arXiv 2305.13647](https://arxiv.org/pdf/2305.13647)
- "Ranking consistency" between pre-ranking and the final ranker is a studied evaluation concept for cascade stages. — [arXiv 2205.01289](https://arxiv.org/pdf/2205.01289)
- Joint training of retriever and ranker ("cooperative retriever and ranker") is a studied topic. — [arXiv 2206.14649](https://arxiv.org/pdf/2206.14649)
- In text ranking, Lin et al. use "multi-stage ranking architecture": a first-stage retriever (BM25) feeds rerankers; monoBERT (pointwise) and duoBERT (pairwise) are pipeline stages. — [Multi-Stage Document Ranking with BERT, arXiv 1910.14424](https://arxiv.org/abs/1910.14424)
- The Lin et al. text-ranking survey splits the field into "transformer models that perform reranking in multi-stage architectures" and "dense retrieval techniques that perform ranking directly"; stresses the effectiveness vs efficiency (latency, model and index size) tradeoff. — [Pretrained Transformers for Text Ranking, arXiv 2010.06467](https://arxiv.org/abs/2010.06467)

### Inferences
- A component that selects a few hundred to thousands of items cheaply from the full corpus maps to "retrieval / candidate generation" (recsys) or "first-stage retrieval" (IR); a cheap scoring pass over those is "pre-ranking" only when it is a distinct model stage before the main ranker.
- "Blending" (merging result lists from several sources/verticals) has no survey-level definition I could source; closest formal term is rank fusion (section 3) or post-ranking/re-ranking.

### Gaps
- No academic source found defining "L0/L1/L2" naming; treat as industry slang.
- No source found for "blending" as a formal term.

## 2. Query understanding taxonomy

### Takeaway
The standard reference is Chang and Deng (eds.), *Query Understanding for Search Engines* (Springer, 2020). Its chapter structure is the accepted taxonomy: query classification, segmentation and tagging, intent understanding, spelling correction, rewriting, auto-completion, suggestion. LLM-era surveys cluster around query expansion/rewriting/decomposition.

### Cited Findings
- Book chapters: introduction; query classification; query segmentation and tagging; query intent understanding; query spelling correction; query rewriting; query auto-completion; query suggestion. — [Springer book page](https://www.springer.com/book/9783030583330); TOC at [Holy Cross record](https://library.holycross.edu/Record/eres_on1225622507/Details)
- Song and Zheng (Tencent) survey frames "query optimization" for RAG with four atomic operations: **query expansion, query decomposition, query disambiguation, query abstraction**; argues earlier query-understanding surveys predate LLMs. — [arXiv 2412.17558](https://arxiv.org/html/2412.17558)
- Li et al. survey "Query Expansion in the Age of Pre-trained and Large Language Models" compares traditional and neural QE and maps applications (web, e-commerce, QA/RAG, conversational, code, cross-lingual). — [arXiv 2509.07794](https://arxiv.org/abs/2509.07794v2)
- LLMs for IR survey (Zhu et al.) uses a broad definition of **query rewriter**: any technique that improves retrieval by modifying the query. — [arXiv 2308.07107](https://arxiv.org/pdf/2308.07107)
- RAG survey names three query-manipulation approaches: query expansion, query reformulation, prompt-based rewriting. — [arXiv 2404.10981](https://arxiv.org/pdf/2404.10981)

### Inferences
- "Query relaxation" and "entity recognition/linking" are not chapter titles in the book; closest are "query rewriting" (relaxation as a rewriting form) and "segmentation and tagging" (NER-like). I did not source them separately.

### Gaps
- No dedicated survey source retrieved for query relaxation or entity linking in queries.
- I did not open the book chapters themselves; only the TOC.

## 3. Retrieval: sparse vs dense, bi/cross-encoder, late interaction, hybrid, RRF, learned sparse, ANN

### Takeaway
Lin's conceptual framework is the cleanest unifying vocabulary: scoring = encoders + comparison function; classify by **dense vs sparse** and **supervised (learned) vs unsupervised**. BEIR is the standard zero-shot benchmark where BM25 is a robust baseline. RRF (Cormack et al. 2009) is the standard parameter-light fusion, with k=60 default in tooling.

### Cited Findings
- Lin (SIGIR Forum 2021): split retrieval into a logical scoring model (query and document encoders plus comparison function) and a physical retrieval model; grid of dense/sparse by supervised/unsupervised. Companion note places BM25/tf-idf as unsupervised sparse, DPR/ANCE as supervised dense, DeepImpact/COIL as supervised (learned) sparse. — [arXiv 2110.01529](https://arxiv.org/abs/2110.01529v2); [arXiv 2106.14807](https://arxiv.org/pdf/2106.14807)
- BEIR: zero-shot benchmark of 18 datasets; BM25 is a robust baseline; re-ranking and late-interaction models give best average zero-shot results at high compute cost; dense and sparse retrievers are more efficient but often underperform. — [BEIR, arXiv 2104.08663](https://arxiv.org/abs/2104.08663)
- ColBERT is the **late interaction** model (the "ColBERTv2: lightweight late interaction" paper). Original ColBERT beat single-vector DPR/ANCE/MoDIR on most BEIR tasks. — [ColBERTv2, arXiv 2112.01488](https://arxiv.org/pdf/2112.01488), via [search summary](https://arxiv.org/pdf/2306.07471v1.pdf)
- SPLADE is a **learned sparse retrieval** example; generalisation versus ColBERT/BM25 is mixed and dataset dependent. — [Mistral-SPLADE, arXiv 2408.11119](https://arxiv.org/pdf/2408.11119); [Resources for Brewing BEIR, arXiv 2306.07471](https://arxiv.org/html/2306.07471v1)
- RRF: score of a document = sum over result lists of 1/(k + rank), rank starting at 1; Elastic's default rank_constant is 60; described as requiring no tuning. Original is Cormack, Clarke, Buettcher, SIGIR 2009. — [Elastic docs](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/reciprocal-rank-fusion); original paper PDF [cormacksigir09-rrf.pdf](http://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf) (I could not extract its text; formula taken from Elastic's description of it)
- HNSW (Malkov and Yashunin): layered proximity graph for approximate nearest neighbour search; random layer assignment, top-down greedy search, `ef` tunes recall, logarithmic scaling; TPAMI 2018. — [arXiv 1603.09320](https://arxiv.org/abs/1603.09320v2)
- monoBERT = pointwise reranker, duoBERT = pairwise reranker. — [arXiv 1910.14424](https://arxiv.org/abs/1910.14424)
- Hybrid retrieval gains are not guaranteed; one preprint ("Fusion Tax") examines when hybrid hurts. Single-source, not verified. — [arXiv 2610.30612](https://arxiv.org/pdf/2610.30612)

### Inferences
- "Bi-encoder"/"two-tower" and "cross-encoder" are universally used in the literature but the sources I retrieved did not define them verbatim (the Lin survey abstract does not use the words). Definition by function: bi-encoder encodes query and document independently (precomputable, retrieval/pre-ranking); cross-encoder scores the pair jointly (re-ranking). This is my characterisation, not a retrieved quote.

### Gaps
- Original RRF text, DPR, and ColBERT v1 papers were not fetched directly.
- No retrieved definition of "bi-encoder", "two-tower" or "cross-encoder" from a primary source.

## 4. Learning to rank, feature store, training-serving skew

### Takeaway
LTR families are pointwise, pairwise and listwise; LambdaMART (boosted trees with lambda gradients scaled by NDCG change) is the standard industrial baseline. "Training-serving skew" is the standard ML-systems term, defined in Google's Rules of ML.

### Cited Findings
- Burges, "From RankNet to LambdaRank to LambdaMART: An Overview" (MSR-TR-2010-82): LambdaMART is the boosted-tree version of LambdaRank, which builds on RankNet; an ensemble won Yahoo! LTR Challenge Track 1. LambdaRank scales RankNet gradients by the NDCG change from swapping pairs. — [Microsoft Research](https://www.microsoft.com/en-us/research/?p=159784); [retrospective](https://microsoft.com/en-us/research/?p=4852)
- Pointwise/pairwise labels in BERT-era rankers: monoBERT pointwise, duoBERT pairwise. — [arXiv 1910.14424](https://arxiv.org/abs/1910.14424)
- Training-serving skew: "a difference between performance during training and performance during serving"; causes: data handled differently in training and serving pipelines, data changing between the two, and feedback loops. Rule 29 (log serving-time features and reuse for training) and Rule 32 (share code between training and serving). — [Google Rules of Machine Learning](https://developers.google.com/machine-learning/guides/rules-of-ml)

### Inferences
- The Rules of ML page does not mention "feature store"; that term is industry tooling vocabulary, and its academic standing is weak.

### Gaps
- No primary source fetched for the pointwise/pairwise/listwise trichotomy (typically Liu, "Learning to Rank for Information Retrieval", 2009) or for feature store.

## 5. Evaluation (qrels, nDCG, pooling, LLM-as-judge, interleaving, A/B, counterfactual)

### Takeaway
LLM relevance labelling is a live, contested topic: Thomas et al. (SIGIR 2024) report LLM labels agreeing with searchers about as well as trained humans; Faggioli et al. (ICTIR 2023) offer a human-machine collaboration spectrum and caution on fully automatic judgments. Interleaving is a validated online method.

### Cited Findings
- Thomas, Spielman, Craswell, Mitra (Microsoft, SIGIR 2024): LLM labellers matched or exceeded several human labeller populations versus real-searcher feedback; method is to calibrate an LLM and prompt against a small set of careful searcher feedback, then label at scale. — [MSR page](https://www.microsoft.com/en-us/research/publication/large-language-models-can-accurately-predict-searcher-preferences/); [arXiv 2309.10621](https://arxiv.org/abs/2309.10621)
- Faggioli et al. (ICTIR 2023): "human-machine collaboration spectrum" categorising relevance-judgment strategies by reliance on machines; pilot experiment on correlation with trained assessors; authors say LLMs may not yet support fully automatic judgments but already help humans. — [arXiv 2304.09161](https://arxiv.org/abs/2304.09161v2)
- Interleaving: Chapelle, Joachims, Radlinski, Yue (ACM TOIS 2012) validate it on two commercial engines plus arXiv.org search, comparing agreement with manual judgments and implicit feedback, and statistical efficiency. — [DOI 10.1145/2094072.2094078](https://www.doi.org/10.1145/2094072.2094078); [MSR page](https://www.microsoft.com/en-us/research/?p=162219)
- BEIR is the standard heterogeneous zero-shot retrieval benchmark (see section 3). — [arXiv 2104.08663](https://arxiv.org/abs/2104.08663)

### Inferences
- "Offline replay / counterfactual evaluation" is established in recsys literature but I retrieved no source; the codebase should cite one before using the label.

### Gaps
- Not sourced: qrels/TREC pooling definitions, nDCG (Jarvelin and Kekalainen 2002), graded relevance, A/B testing (Kohavi et al.), counterfactual/off-policy evaluation. All are standard; I did not retrieve citable pages within the time limit.

## 6. Safety/guardrails vocabulary, semantic cache, offline precomputation

### Takeaway
"Guardrail" has a survey-level definition (algorithm taking inputs/outputs of an LLM and deciding on enforcement actions); input/output validation and grounding checks are standard categories. "Semantic cache" is attached to GPTCache. "Offline precomputed rewrites served from cache" is described as an established deployment pattern with a staleness drawback, but without a single standard name.

### Cited Findings
- Safeguarding LLMs survey defines a guardrail as an algorithm that takes a set of objects (e.g. LLM input and output) and determines whether and how enforcement actions are taken; compares Llama Guard, NeMo Guardrails, Guardrails AI. — [arXiv 2406.02622](https://arxiv.org/html/2406.02622v1)
- AI Review 2025 survey of safeguarding mechanisms, attacks on them and reinforcement. — [Springer](https://link.springer.com/article/10.1007/s10462-025-11389-2)
- Practitioner guide (non-academic): layered input checks (normalisation, length caps, format rejection) and output checks (PII/secret detection, grounding checks for hallucination). — [DataCamp](https://www.datacamp.com/blog/llm-guardrails)
- NeMo Guardrails categories: topical, safety, security. — via [arXiv 2406.02622](https://arxiv.org/html/2406.02622v1) and DataCamp above
- GPTCache (NLP-OSS 2023) is the open-source **semantic cache** for LLM applications; it checks stored answers before a request reaches the LLM. Exact-match caching is described as poor for LLM queries; false-positive/false-negative hit tradeoffs exist. — [ACL Anthology](https://aclanthology.org/2023.nlposs-1.24.pdf); [repo fork](https://github.com/VeryGoodStudy/GPTCache)
- GPT Semantic Cache (Regmi, Pun 2024): embeds queries, ANN lookup in Redis; reports up to 68.8% API-call reduction. — [arXiv 2411.05276](https://arxiv.org/html/2411.05276v2)
- Offline query rewriting: MiniELM says LLMs are often deployed "offline", precomputing rewrites for popular searches and storing them in a cache, which lowers latency but causes information staleness (attributing it to Agrawal et al., 2023). — [arXiv 2501.18056](https://arxiv.org/html/2501.18056v2)
- Taobao long-tail rewriting: LLM generates rewrites scored by the offline system; Alibaba 2026 paper distills an offline rewriting model into the online retriever. — [arXiv 2311.03758](https://arxiv.org/html/2311.03758v3); [arXiv 2602.23620](https://arxiv.org/html/2602.23620v1)

### Inferences
- Nearest named patterns for "model output computed offline and served as lookup": **offline query rewriting** (precomputed rewrites for popular/head queries in a cache) and **offline distillation into an online model**. "Query-to-intent cache" and "head-query precomputation" are descriptive rather than standard terms; I found no source naming them.
- "Allow-list" validation of model output (restricting outputs to known fields/values) is general security vocabulary; no retrieved source ties it to LLM guardrails. A cache keyed on exact normalised query is a "query cache"; one keyed on embedding similarity is a "semantic cache".

### Gaps
- No source found for "allow-list" in the guardrails literature, for "query cache" as a formal term, or for "head-query precomputation" by name.
- Search 3 (guardrails) returned one practitioner blog; treat as non-authoritative.
