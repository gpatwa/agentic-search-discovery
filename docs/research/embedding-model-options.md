# Embedding model options and how to switch

Status: recommendation, not a measurement. No candidate below has been run on this project's data. Facts about this repository come from the code; facts about models come from the cited pages, read through search results, and should be checked against each model card before use.

## What the system uses today

| Mode | Where | What it is |
|---|---|---|
| `hashing` (default) | `app/embedding/hashing.py` | Feature hashing of words and word pairs into 384 dimensions. No model, no network call. It matches shared tokens, so it has no cross-language or synonym understanding. |
| `local` (optional) | `app/embedding/local_model.py` | A model on this machine through an OpenAI-compatible endpoint (loopback only, no key, no cost). Needs `no_model=False` and the OpenSearch backend. |
| `azure_openai` (optional) | `app/embedding/azure_openai.py` | Azure OpenAI `text-embedding-3-small`, the deployment the Terraform defines. A billable call. Needs `no_model=False`, the OpenSearch backend and `embedding_provider=azure_openai`. |

Relevance has only been evaluated on English (the ESCI US locale). There is no multilingual measurement for either mode.

## Candidates

| Model | Source | Size and languages | Licence | Notes |
|---|---|---|---|---|
| Arctic Embed 2.0 (medium, large) | Snowflake | About 305M and 568M parameters; 74 languages | Apache 2.0 | Open weights on Hugging Face and Ollama. Medium is built on GTE-multilingual. [Blog](https://www.snowflake.com/en/blog/engineering/snowflake-arctic-embed-2-multilingual/), [paper](https://arxiv.org/abs/2412.04506), [model card](https://huggingface.co/Snowflake/snowflake-arctic-embed-l-v2.0) |
| Qwen3-Embedding-0.6B | Alibaba | About 600M parameters; multilingual | Check the model card | Listed by Databricks Foundation Model APIs as a public preview. [Databricks docs](https://learn.microsoft.com/en-us/azure/databricks/machine-learning/foundation-model-apis/supported-models) |
| EmbeddingGemma | Google | Under 500M parameters; multilingual | Check the model card | Its authors report first place among models under 500M on the MTEB multilingual leaderboard. [Paper](https://arxiv.org/pdf/2509.20354) |
| multilingual-e5-large-instruct | Microsoft | 560M parameters | Check the model card | Best public model in the early-2025 MMTEB paper, so possibly dated. [MMTEB](https://arxiv.org/abs/2502.13595v2) |
| `text-embedding-3-small` | OpenAI via Azure | Hosted | Hosted service | The current optional provider. Hosted baseline. |
| GTE Large, BGE Large (English) | Alibaba, BAAI via Databricks | 1024 dimensions | Apache 2.0 for GTE | English only, so not candidates for multilingual search. |

Databricks hosts open models through its Foundation Model APIs and, as far as the sources show, does not publish its own embedding model. Snowflake publishes Arctic Embed itself.

Other models people commonly cite (BGE-M3, Cohere embed, Google Gemini embeddings, OpenAI `text-embedding-3-large`) were not part of this research. Add them to the comparison if they matter.

Do not choose from leaderboard averages alone. A [2026 AACL paper](https://aclanthology.org/2026.aacl-short.28.pdf) reports models in the global top half that fail on specific languages. Check per-language results. The live leaderboard is `mteb/leaderboard` on Hugging Face.

## Decision and recommendation

Chosen model: **Arctic Embed 2.0 medium** (`Snowflake/snowflake-arctic-embed-m-v2.0`). It is Apache 2.0, covers 74 languages, is small enough for CPU and publishes its training and evaluation. This is a reasoned choice, not a measured one: it has not been run on this project's data.

1. **Model-backed embeddings are now one setting away.** `embedding_provider=local` uses the chosen model through any OpenAI-compatible server on this machine (Ollama, vLLM, llama.cpp, Text Embeddings Inference). It is free and sends no text off the machine.
2. **The in-code default is still `hashing`.** Making the model the default for every run would need a model server in CI and in every local run, would make the default settings invalid (a model embedder requires `no_model=False`), would change the README claim that model use is off by default, and would break the deployed pilot on its next release, because a container cannot reach a laptop's `localhost`. Flipping it is a one-line change once those four points are accepted.
3. **Keep `text-embedding-3-small` as the hosted baseline.** It is already provisioned.
4. **Back-ups to test alongside:** Qwen3-Embedding-0.6B, EmbeddingGemma, multilingual-e5-large-instruct.
5. **Confirm by measurement.** Run the candidates and BM25 on a multilingual product-search set, report nDCG@10 per language with bootstrap intervals (the method the ESCI evaluation already uses), and keep the model only if it beats BM25 and `text-embedding-3-small` in the languages you serve. ESCI has Japanese and Spanish locales, subject to the owner approving any download and confirming the data terms.

### Running Arctic Embed 2.0 medium

```bash
export DISCOVERY_NO_MODEL=false
export DISCOVERY_SEARCH_BACKEND=opensearch
export DISCOVERY_OPENSEARCH_URL=http://localhost:9200
export DISCOVERY_EMBEDDING_PROVIDER=local
export DISCOVERY_LOCAL_EMBEDDING_ENDPOINT=http://localhost:11434
export DISCOVERY_LOCAL_EMBEDDING_MODEL=Snowflake/snowflake-arctic-embed-m-v2.0
export DISCOVERY_EMBEDDING_DIMENSIONS=768
```

The `scripts/local_model.sh` wrapper does the serving part in one command (private virtual environment, numpy and sentence-transformers, Arctic Embed 2.0 medium on `127.0.0.1:11435` (11434 is left to Ollama), an OpenAI-compatible `/v1/embeddings`), and `scripts/local_model.sh env` prints the matching exports. Tested against the service's own `LocalModelEmbedder`: 768 dimensions, and an oak-table query scored 0.53 against a table document and 0.08 against a rug. It uses `trust_remote_code`, which runs code supplied by the model repository (the model revision is not pinned yet); use a local directory through `LOCAL_MODEL` to avoid the download. Package versions are pinned in `scripts/local_model/requirements.txt`: with unpinned transformers 5.x and sentence-transformers 6.x the model loaded but failed on every request with an index error. A clean first run took about 17 minutes. An end-to-end run (OpenSearch 2.15, model, API) returned results with vector evidence from the cluster.

Check before relying on it:
- **Vector size.** 768 is my recollection for the medium model and the large model is 1024. The embedder checks the size of every response and fails with a message naming the setting if it is wrong.
- **Prefix.** The embedder sends `query: ` before queries and nothing before documents, which is what I recall the model card saying for retrieval. Set `DISCOVERY_EMBEDDING_QUERY_PREFIX` and `DISCOVERY_EMBEDDING_DOCUMENT_PREFIX` if the card says otherwise.
- **Serving name.** On Ollama, the `snowflake-arctic-embed2` tag is, as far as I know, the large model, not the medium one. Use the large model with 1024 dimensions, or serve the medium weights through another server or a converted file. Pulling any model is a download that needs the owner's approval.
- A new model needs a new index generation and a re-embed (see below).

## How to switch models

The seam is the embedder interface: `embed(text)`, `embed_document(title, description, tags)`, a `dimensions` value and a `model_version` string. `create_embedder` in `app/embedding/__init__.py` picks the implementation from `embedding_provider`, which is currently limited to `hashing` and `azure_openai`.

To add a model:
**Another model on an OpenAI-compatible server needs no code:** set `DISCOVERY_LOCAL_EMBEDDING_MODEL`, `DISCOVERY_EMBEDDING_DIMENSIONS` and the two prefixes, then follow steps 4 and 5. For any other kind of service:
1. Write a class with the embedder interface and give it a distinct `model_version`.
2. Add its name to the `embedding_provider` options in `app/config.py` and a branch in `create_embedder` (see `app/embedding/local_model.py` for a small example).
3. Set `embedding_dimensions` to the model's size.
4. Create a new index generation and re-embed the catalogue. The index records the model version, dimensions and similarity, and a change in any of them is reported as an incompatible mapping, so vectors from two models never mix in one index.
5. Run the evaluation and tests before switching traffic.

Two things to check per model. Some models expect different prefixes for queries and documents; the interface already separates `embed` (queries) from `embed_document`, so prefixes fit, but confirm the model card's rule. And the dimensions setting must match the model.

Nothing in this document was deployed or run.

## Result: Arctic Embed 2.0 medium on WANDS (2026-12-04)

Run with `scripts/wands_embedding_benchmark.py`. WANDS (Wayfair, MIT, English home goods): 480 queries, 42,994 products. Full model on Apple silicon, documents cut to 256 tokens. All 480 queries were scored once and nothing was tuned. Graded nDCG@10 with gains Exact 1.0 and Partial 0.5 (assumed from memory of the paper, not confirmed); unjudged products count as irrelevant. Intervals are paired bootstrap against BM25.

| Method | nDCG@10 | Change vs BM25 (95% interval) | Queries better / worse | Recall@100 |
|---|---|---|---|---|
| BM25 (the repository's baseline) | 0.677 | n/a | n/a | 0.364 |
| Arctic Embed 2.0 medium alone | 0.781 | +0.103 (+0.083 to +0.124) | 263 / 110 | 0.400 |
| Fusion: equal-weight RRF of both | 0.777 | +0.100 (+0.086 to +0.114) | 289 / 63 | 0.399 |

What it supports:
- On this English product set the model beats BM25 outside noise, by about 0.10 nDCG@10.
- Fusion has the fewest queries that get worse (63 against 110), but a slightly lower average than the model alone. I did not test the model-versus-fusion difference, so I make no claim about which is better.
- Recall@100 is low for every method because many queries have hundreds or thousands of relevant products, so it is not a useful absolute number here.

Limits:
- English only and one catalogue. This says nothing about the multilingual cases that motivated the model choice.
- The BM25 is the repository's small baseline and was not tuned. A tuned BM25 would narrow the gap.
- Documents were truncated to 256 tokens, which may cost the model some accuracy. The gain values are assumed. The judged pool was built around the queries, which favours methods that retrieve what the pool contains.
- Not compared with `text-embedding-3-small` or any other candidate yet, so this does not show Arctic Embed is the best choice, only that a good embedding model helps here.
- Embedding the 42,994 products took about 39 minutes on this laptop (2,338 seconds).


## Result: the model-free hashing embedder on WANDS (2026-12-04)

Same data, queries, scoring and bootstrap as the Arctic result above, run with `scripts/wands_embedding_benchmark.py --embedder hashing` (384 dimensions, the service default). Embedding 42,994 products took 11.6 s.

| Method | nDCG@10 | Change vs BM25 (95% interval) | Wins / losses | Recall@100 |
|---|---|---|---|---|
| BM25 | 0.6773 | | | 0.3642 |
| Hashing embedder alone | 0.3575 | -0.3198 (-0.3510 to -0.2904) | 48 / 396 | 0.1707 |
| BM25 + hashing, RRF | 0.6102 | -0.0671 (-0.0846 to -0.0495) | 119 / 270 | 0.2974 |
| Arctic Embed 2.0 medium, for comparison | 0.7807 | +0.1034 | 263 / 110 | 0.4000 |
| BM25 + Arctic, RRF, for comparison | 0.7768 | +0.0995 | 289 / 63 | 0.3987 |

Reading: on this catalogue the hashing embedder is not neutral. Fusing it with BM25 lowers nDCG@10 by about 0.07, and the interval excludes zero. The hashing embedder measures word overlap only, so it adds noisy candidates to a lexical source that is already good at overlap. Hybrid search with the hashing embedder should therefore not be treated as an improvement over lexical search; hybrid helps when the vector source is a real model. One catalogue, English, 480 queries; direction only.
