# agentic-search-discovery

Hybrid (lexical and vector) search and personalised discovery over OpenSearch. Model use is optional and off by default, and a safety boundary sits between the search path and any language model.

## Where AI fits

- **Search runs without a model.** By default, lexical, vector and hybrid retrieval need no language-model call. Vector retrieval uses an embeddings model.
- **Intent suggestions are optional.** Query rewrites and expansions sit behind an `IntentProvider` interface. A provider can be Azure OpenAI, a local model (Ollama) or the Claude CLI. Suggestions are built offline into a snapshot file, and search can serve them with no model call at request time. This is off by default.
- **Guardrails.** Model output is treated as untrusted. It is validated and checked against the catalogue vocabulary before it can affect results.
- **Agent loop: planned.** The agent loop is the next step. Today the project has no loop that plans, calls tools and acts.
- **Evidence.** On a real product benchmark (ESCI, 200 held-out queries) none of four models beat the lexical baseline, so suggestions are not enabled. See `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`.

Architecture and component diagrams: `docs/DISCOVERY_ARCHITECTURE.md`.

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
