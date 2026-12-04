# Embedding model options and how to switch

Status: recommendation, not a measurement. No candidate below has been run on this project's data. Facts about this repository come from the code; facts about models come from the cited pages, read through search results, and should be checked against each model card before use.

## What the system uses today

| Mode | Where | What it is |
|---|---|---|
| `hashing` (default) | `app/embedding/hashing.py` | Feature hashing of words and word pairs into 384 dimensions. No model, no network call. It matches shared tokens, so it has no cross-language or synonym understanding. |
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

## Recommendation

1. **Keep `hashing` as the default.** It keeps the system model-free and deterministic.
2. **Keep `text-embedding-3-small` as the hosted baseline.** It is already provisioned.
3. **First open candidate: Arctic Embed 2.0 medium.** It is Apache 2.0, covers 74 languages, is small enough to run on CPU or through Ollama, and its training and evaluation are published. This is a reasoned first pick, not a proven best.
4. **Back-ups to include in the test:** Qwen3-Embedding-0.6B, EmbeddingGemma and multilingual-e5-large-instruct.
5. **Decide by measurement.** Run the candidates and BM25 on a multilingual product-search set, report nDCG@10 per language with bootstrap intervals (the method the ESCI evaluation already uses), and adopt a model only if it beats both BM25 and `text-embedding-3-small` in the languages you serve. ESCI also has Japanese and Spanish locales, subject to the owner approving any download and confirming the data terms.

## How to switch models

The seam is the embedder interface: `embed(text)`, `embed_document(title, description, tags)`, a `dimensions` value and a `model_version` string. `create_embedder` in `app/embedding/__init__.py` picks the implementation from `embedding_provider`, which is currently limited to `hashing` and `azure_openai`.

To add a model:
1. Write a class with that interface (an OpenAI-compatible local endpoint works for Ollama and most servers) and give it a distinct `model_version`, for example `arctic-embed-2-m-d768`.
2. Add its name to the `embedding_provider` options in `app/config.py` and a branch in `create_embedder`.
3. Set `embedding_dimensions` to the model's size.
4. Create a new index generation and re-embed the catalogue. The index records the model version, dimensions and similarity, and a change in any of them is reported as an incompatible mapping, so vectors from two models never mix in one index.
5. Run the evaluation and tests before switching traffic.

Two things to check per model. Some models expect different prefixes for queries and documents; the interface already separates `embed` (queries) from `embed_document`, so prefixes fit, but confirm the model card's rule. And the dimensions setting must match the model.

Nothing in this document was deployed or run.
