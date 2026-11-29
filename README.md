# agentic-search-discovery

Hybrid (lexical and vector) search and personalised discovery over OpenSearch, with model use optional and off by default and an LLM-ready safety boundary. The agentic capability is the roadmap, not a current feature.

## What is agentic here

**Not agentic yet.** There is no agent loop. Model use is optional and off by default (`no_model: True`). The only model call in the default path is Azure OpenAI embeddings for vector and hybrid retrieval. An optional Azure OpenAI chat provider for intent suggestions exists behind `IntentProvider` and is off by default; it has only been run in offline evaluations. Search can serve precomputed suggestions from a snapshot file (`DISCOVERY_INTENT_SNAPSHOT_PATH`, unset by default) with no model call at request time. The relevance judge and safety policy contain no model client.

**Evidence so far:** on a real product benchmark (ESCI, 200 held-out queries) the suggestions showed no measurable relevance gain, so this is not enabled anywhere. See `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`.

**Roadmap:** improve the intent provider until it shows a measured gain on real data, then an agent loop. See `docs/DISCOVERY_ARCHITECTURE.md` for the components.

**Not claimed:** LLM-powered or agentic search; learned personalisation or engagement gains (no consented behavioural data exists; the pilot runs a fictional catalogue).

## Layout

`services/discovery-api` (contracts in `app/contracts`), `apps/discovery-web`, `infra/terraform/azure-discovery-pilot`, `infra/terraform/github-repo`, `docs/execution/immersive-discovery`.

## Test

```bash
cd services/discovery-api && PYTHONPATH=. python3 -m pytest tests -q
```

## Status

Pilot stage. Nothing here is production, and no compliance certification is claimed. Cloud changes (Terraform apply,
deploys) are made only on the owner's explicit request. See `CLAUDE.md` for the working rules and
`docs/handoffs/CLAUDE_CODE_HANDOFF.md` for the current state.

## Related repositories

This repository was extracted from a monorepo with its history. The products are independent and import nothing from each other:

- `agentic-data-analytics`
- `agentic-resolution-intelligence`

## Licence

MIT (see `LICENSE`).
