# Agentic Search Discovery

Hybrid (lexical and vector) search and personalised discovery over OpenSearch. Model use is optional and off by default, and a safety boundary sits between the search path and any language model.

## Self-serve catalogue API

A customer signs up, gets an API key, loads its own products and searches them. It covers:

- **Accounts and API keys:** sign-up (open for local use, or verified with a sign-in token), key rotation and revocation, and account deletion.
- **Product load:** up to 1000 products per call by `product_id`, with custom attributes for filters, facets and chosen keyword search.
- **Search:** keyword search by default, hybrid (keyword and vector) once an embeddings model is configured, with filters and facets.
- **Merchandising:** pin, boost, bury and hide rules, synonym sets, and a preview of their effect.
- **Zero-result rewrites:** approved rewrites for queries that find nothing. Suggestions come from an optional offline job and a person approves each one; no model runs at query time.
- **Analytics:** search volume, zero-result rate, latency, top and zero-result queries.
- **Click and conversion events:** clicks, add-to-carts and purchases in the OpenSearch User Behavior Insights (UBI) 1.3.0 shape, with click-through and conversion reports and a UBI export.

A merchandiser console at `/admin` in the web app covers rules, synonyms and rewrites, analytics, and keys and usage, signed in with the account's secret key; see [docs/CATALOG_API.md](docs/CATALOG_API.md#admin-console).

Start with the [five-minute quickstart](docs/QUICKSTART.md); the full reference is [docs/CATALOG_API.md](docs/CATALOG_API.md).

To run the whole stack (OpenSearch, API, web app, sign-up) on one machine with Docker Compose, see [docs/SELF_RUN.md](docs/SELF_RUN.md).

Accounts, keys, jobs and logs live in one SQLite file by default. To run the API on several hosts, set
`DISCOVERY_DATABASE_URL=postgresql://...` and they live in Postgres instead; see
[docs/CATALOG_API.md](docs/CATALOG_API.md#postgres-for-several-hosts).

## Where AI fits

- **Search is lexical by default and becomes hybrid once an embeddings model is configured.** With `embedding_provider=local` or `azure_openai`, lexical and vector results are blended by rank fusion (RRF), with the model weighted 3 to 1 because it ranks better than BM25 on every benchmark. With the default model-free hashing embedder, search stays lexical, because hashing scored below BM25 on every benchmark. `DISCOVERY_FEATURE_VECTOR` and `DISCOVERY_FEATURE_HYBRID` override this. No language-model call is made.
- **Embeddings.** The chosen model is Arctic Embed 2.0 medium (Snowflake, Apache 2.0, 768 dimensions), run locally and opt-in through `embedding_provider=local`. On WANDS (480 queries, 42,994 products) it beat BM25 on nDCG@10: 0.781 against 0.677, and fused with BM25 0.777. It also beat BM25 on ESCI English, Spanish and Japanese and on TREC. Japanese and Chinese text is split into character pairs for lexical search. LLM query expansion, built offline, did not help hybrid search. See `docs/research/embedding-model-options.md` and `docs/research/retrieval-benchmarks.md`.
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

## Run with the local model (hybrid search)

```bash
scripts/local_model.sh            # first run installs into .local-model/ and downloads Arctic Embed 2.0 medium (about 1.2 GB)
eval "$(scripts/local_model.sh env)"   # in another terminal: point the API at it
```

The server listens on `127.0.0.1:11435` only (11434 is left to Ollama) and sends nothing off the machine while serving. The first run took about 17 minutes here (pinned packages from `scripts/local_model/requirements.txt`, then the model). With it configured, vector and hybrid search turn on by themselves. `scripts/local_model.sh check` confirms the server answers with 768 dimensions. The API also needs an OpenSearch (`DISCOVERY_OPENSEARCH_URL`, `http://localhost:9200` in the printed exports). The full path, tested end to end on OpenSearch 3.10.1 (and earlier on 2.15):

```bash
docker run -d --name discovery-opensearch -p 127.0.0.1:9200:9200 -e discovery.type=single-node \
  -e DISABLE_SECURITY_PLUGIN=true -e DISABLE_INSTALL_DEMO_CONFIG=true opensearchproject/opensearch:3.10.1
cd services/discovery-api && eval "$(../../scripts/local_model.sh env)"
PYTHONPATH=. python3 -m app.opensearch.bootstrap      # embeds and indexes the demo catalogue
PYTHONPATH=. python3 -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8110
```

## Test

```bash
cd services/discovery-api && PYTHONPATH=. python3 -m pytest tests -q
```

## Status

Pilot stage. The demo runs on a fictional catalogue, and the catalogue API runs locally on your own products. Not production, and no compliance certification is claimed. See `CONTRIBUTING.md` to contribute.

## Licence

Apache License 2.0. See `LICENSE` and `NOTICE`.
