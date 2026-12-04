# agentic-search-discovery

Hybrid (lexical and vector) search and personalised discovery over OpenSearch. Model use is optional and off by default, and a safety boundary sits between the search path and any language model.

## Where AI fits

- **Default search calls no model.** Lexical retrieval is the default and needs none. Vector and hybrid retrieval are switched on with feature flags; they use an embedding model, by default Snowflake Arctic Embed 2.0 medium served on the same machine (`embedding_provider=local`, no cost, no data leaves the machine). If that server is not running, the in-memory demo falls back to a model-free hashing embedder; with OpenSearch it fails instead of mixing models in one index. Azure OpenAI embeddings are an option. See `docs/research/embedding-model-options.md`.
- **Intent suggestions are optional.** Query rewrites and expansions sit behind a `QueryUnderstandingProvider` interface. A provider can be Azure OpenAI, a local model (Ollama) or the Claude CLI. Suggestions are built offline into a snapshot file, and search can serve them with no model call at request time. This is off by default.
- **Guardrails.** Model output is treated as untrusted. It is validated and checked against the catalogue vocabulary before it can affect results.
- **Agent loop: planned.** The agent loop is the next step. Today the project has no loop that plans, calls tools and acts.
- **Evidence.** On a real product benchmark (ESCI, 200 held-out queries) none of four models beat the lexical baseline, so suggestions are not enabled. See `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`.

## Architecture

Request path and backends:

![System architecture](docs/images/system.png)

Intent layer (serving path and offline snapshot build):

![Intent layer](docs/images/intent-layer.png)

Details: [architecture and components](docs/DISCOVERY_ARCHITECTURE.md). Interactive versions of the diagrams (download and open in a browser): [system](docs/diagrams/discovery-system.html), [intent layer](docs/diagrams/discovery-intent-layer.html).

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
