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

Status: implemented as the default on 2026-12-04, with the model server and model weights not yet downloaded or run here.

Chosen model: **Arctic Embed 2.0 medium** (`Snowflake/snowflake-arctic-embed-m-v2.0`). It is Apache 2.0, covers 74 languages, is small enough for CPU and publishes its training and evaluation. This is a reasoned choice, not a measured one: it has not been run on this project's data.

1. **Model-backed embeddings are now one setting away.** `embedding_provider=local` uses the chosen model through any OpenAI-compatible server on this machine (Ollama, vLLM, llama.cpp, Text Embeddings Inference). It is free and sends no text off the machine.
2. **It is now the default provider** (`embedding_provider=local`, 768 dimensions). Default search is lexical-only, so no model is called until vector or hybrid search is switched on. Then:
   - Vector or hybrid with the default provider requires `no_model=False`; otherwise settings are rejected with a message that says so (or set `embedding_provider=hashing`).
   - **In-memory demo:** if the local model server is not running, it logs a warning and uses the model-free hashing embedder, for documents and queries alike.
   - **OpenSearch:** no fallback. The index holds one model's vectors, so a missing server is an error, never a silent switch.
   - **Deployed pilot:** it enables vector and hybrid search with a 384-dimension index and no model server, so the Terraform now pins `DISCOVERY_EMBEDDING_PROVIDER=hashing` and `DISCOVERY_EMBEDDING_DIMENSIONS=384`. Without those lines the next release would refuse to start. The change applies on the next owner-approved deploy; nothing was applied.
   - **Dimensions:** the default is 768 (see the check below); hashing can use any size, and an existing 384-dimension index needs `DISCOVERY_EMBEDDING_DIMENSIONS=384` or a new index generation.
3. **Keep `text-embedding-3-small` as the hosted baseline.** It is already provisioned.
4. **Back-ups to test alongside:** Qwen3-Embedding-0.6B, EmbeddingGemma, multilingual-e5-large-instruct.
5. **Confirm by measurement.** Run the candidates and BM25 on a multilingual product-search set, report nDCG@10 per language with bootstrap intervals (the method the ESCI evaluation already uses), and keep the model only if it beats BM25 and `text-embedding-3-small` in the languages you serve. ESCI has Japanese and Spanish locales, subject to the owner approving any download and confirming the data terms.

### Running Arctic Embed 2.0 medium

The provider, model and 768 dimensions are the defaults. To use vector search with them:

```bash
export DISCOVERY_NO_MODEL=false
export DISCOVERY_FEATURE_VECTOR=true   # or DISCOVERY_FEATURE_HYBRID=true
# optional, these are the defaults:
export DISCOVERY_LOCAL_EMBEDDING_ENDPOINT=http://localhost:11434
export DISCOVERY_LOCAL_EMBEDDING_MODEL=Snowflake/snowflake-arctic-embed-m-v2.0
```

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
