# agentic-search-discovery

Hybrid (lexical and vector) search and personalised discovery over OpenSearch. Model use is optional and off by default, and a safety boundary sits between the search path and any language model.

## Where AI fits

- **Search is hybrid by default and runs without a language model.** Lexical and vector results are blended by rank fusion (RRF). The default embedder is a local hashing one with no model; an embeddings model (local or Azure OpenAI) is optional. No language-model call is made.
- **Embeddings.** The chosen model is Arctic Embed 2.0 medium (Snowflake, Apache 2.0, 768 dimensions), run locally and opt-in through `embedding_provider=local`. On WANDS (480 queries, 42,994 products) it beat BM25 on nDCG@10: 0.781 against 0.677, and fused with BM25 0.777. It also beat BM25 on ESCI English, Spanish and Japanese and on TREC. LLM query expansion, built offline, did not help hybrid search. See `docs/research/embedding-model-options.md` and `docs/research/retrieval-benchmarks.md`.
- **Intent suggestions are optional.** Query rewrites and expansions sit behind a `QueryUnderstandingProvider` interface. A provider can be Azure OpenAI, a local model (Ollama) or the Claude CLI. Suggestions are built offline into a snapshot file, and search can serve them with no model call at request time. This is off by default.
- **Guardrails.** Model output is treated as untrusted. It is validated and checked against the catalogue vocabulary before it can affect results.
- **Agent loop: planned.** The agent loop is the next step. Today the project has no loop that plans, calls tools and acts.
- **Evaluation.** An LLM relevance judge is calibrated against human labels on WANDS: Claude Haiku reached 77% accuracy (weighted kappa 0.81), a local qwen3 model 64% (0.63). See `docs/research/relevance-judge-calibration.md`.
- **Evidence.** On a real product benchmark (ESCI, 200 held-out queries) none of four models beat the lexical baseline, so suggestions are not enabled. See `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`.

## Architecture

Request path and backends:

![System architecture](docs/images/system.png)

Intent layer (serving path and offline snapshot build):

![Intent layer](docs/images/intent-layer.png)

Details: [architecture and components](docs/DISCOVERY_ARCHITECTURE.md), [industry terminology](docs/research/industry-search-architecture-terminology.md). Interactive versions of the diagrams (download and open in a browser): [system](docs/diagrams/discovery-system.html), [intent layer](docs/diagrams/discovery-intent-layer.html).

## Layout

- `services/discovery-api`: search API and intelligence layer
- `apps/discovery-web`: web front end
- `infra/terraform`: Azure deployment
- `docs`: architecture, evaluation results and decisions

## Test

```bash
cd services/discovery-api && PYTHONPATH=. python3 -m pytest tests -q
```

## Status

Pilot stage on a fictional catalogue. Not production, and no compliance certification is claimed. See `CONTRIBUTING.md` to contribute.

## Licence

Apache License 2.0. See `LICENSE` and `NOTICE`.
