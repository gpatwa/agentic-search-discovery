# Discovery architecture (component level)

Written 2026-11-29 from `b687ad7`; updated 2026-12-05 from `origin/main` after PR #43 (hybrid default depends on a real embedding model, benchmark results, ranking-module trace). One-line descriptions of modules come from each module's own docstring;
statements about behaviour come from code and tests I read or ran in the intent-layer work (marked "verified"). Modules I did
not read beyond their docstring are listed but not described further. This is a map, not a design approval. The decision
records are the ADRs in `docs/adr/`; this file does not replace them.

Model use is optional and off by default (`no_model=True`). The default embedder is the model-free hashing one. The only model calls
in the search path are embeddings, and only when `embedding_provider` is `local` (Arctic Embed 2.0 medium on a loopback endpoint) or
`azure_openai`. Vector and hybrid search default to on only in those two cases. The agentic capability is roadmap, not a feature.

## Diagrams (interactive, generated with Archify)

- [System: request path and backends](diagrams/discovery-system.html), spec `diagrams/discovery-system.architecture.json`
- [Intent layer: serving path and offline snapshot build](diagrams/discovery-intent-layer.html), spec `diagrams/discovery-intent-layer.architecture.json`

Open the HTML files in a browser (light and dark themes, pan and zoom, path tracing). The JSON specs are the source: edit
them and re-run `node bin/archify.mjs deliver architecture <spec> <html> --quality showcase` from the Archify skill.
Both diagrams passed the skill's showcase validation and its automated browser check at 1440x900 to 2048x1320. They were
drawn from this file and the module docstrings, not from a fresh trace of every route, and they omit the ranking and
candidate modules (see section 3).

## 1. System context

```
 browser --(Entra sign-in wall, easy-auth)--> discovery-web (nginx, static React app)
                                                  |  /api/discovery/*
                                                  v
                                           discovery-api (FastAPI)
                                       /          |            \
                         in-memory demo catalog   OpenSearch      Azure OpenAI embeddings
                         (default, fake provider) (search VM)     (optional, billable)
```

| Piece | Where | Notes |
|---|---|---|
| `apps/discovery-web` | Azure Container App | Vite and React, served by nginx; calls the API under `/api/discovery` |
| `services/discovery-api` | Azure Container App (internal ingress) | FastAPI; routes mounted at `/api/discovery`; `/health` is dependency-free |
| OpenSearch | on-demand Linux VM (`search` NIC, subnet, NSG, nightly shutdown schedule) | Optional backend; the API falls back to the in-memory catalog if the cluster is unreachable |
| Azure OpenAI | `compass-pilot-openai` (owned by the Compass pilot) | Embeddings today; the optional chat provider is off |
| Blob storage | storage account with a `datasets` container | Product subsets and data; Entra auth only |
| Identity | Entra app registrations, user-assigned identity for the apps, GitHub OIDC identities for deploy and infra | No stored secrets in CI |

Infrastructure is Terraform in `infra/terraform/azure-discovery-pilot` (resources: container apps and environment, ACR, VNet
and subnets, VM, storage, Log Analytics, budget, role assignments, app registrations) and `infra/terraform/github-repo`.
Workflows: `ci-discovery` and `ci-gate` (lint, test, Docker builds, Terraform validate), `infra` (plan on PRs, apply on
main, destroys need approval), `deploy-discovery-pilot-azure` (manual dispatch), `discovery-search-vm` (start and stop).
After the last deploy, an Infra plan reported no drift (checked 2026-11-11).

## 2. API surface (`app/routes`, mounted at `/api/discovery`)

| Route module | Purpose |
|---|---|
| `search.py` | `POST /v1/search`: typed experience search over the catalog |
| `products.py` | `POST /v1/products/search`: BM25 product search over the ESCI-style subset (needs the OpenSearch backend) |
| `catalog.py` | Self-serve catalogue API, authenticated by `X-API-Key`: sign-up, keys, product load and delete, search over the account's own index (hybrid when a model is configured). Off unless `DISCOVERY_ACCOUNTS_DB` is set; see `docs/CATALOG_API.md` |
| `merchandising.py` | Per-account rules (pin, boost, bury, hide) and synonym sets for the catalogue API, plus a with-and-without preview; deterministic, no model. Engine in `app/merchandising/`; see `docs/CATALOG_API.md` |
| `home.py` | Personalised home feed |
| `interactions.py` | Interaction events, feedback, explanations |

`security/auth.py` verifies Entra bearer tokens when `auth_enabled`, and makes the verified identity authoritative for the
request. `app/main.py` wires the backend, embedder, auth verifier and the optional intent snapshot at startup.

## 3. Search request path (`routes/search.py`)

1. Bind identity, build the discovery context, compile eligibility (`policy/eligibility.py`, fail-closed on age, safety,
   consent). A rejected context returns a typed error and no token.
2. `query/parser.py` parses the query deterministically into text plus constraints (locale, device, age rating, genres,
   themes), bounded by closed enums.
3. Retrieval, one or more candidate sources (`search/lexical.py`, `search/vector.py`, or the OpenSearch retriever):
   - `LocalSearchService` over the in-memory catalog; `OpenSearchSearchService` (`opensearch/service.py`) ranks through
     OpenSearch and degrades to the local service on failure.
   - Feature flags (`lexical`, `vector`, `hybrid`, `learned`, `llm`) pick sources. `lexical` is on by default. `vector` and `hybrid` default to on only when `embedding_provider` is a real model (`local` or `azure_openai`); with the model-free hashing embedder they default to off, so search is lexical. When on, the sources are blended by RRF fusion in step 5, with the vector source weighted 3 (`hybrid_vector_weight`), or 2 for queries with kana or CJK characters (`hybrid_vector_weight_cjk`). `DISCOVERY_FEATURE_*` overrides each default.
4. **Optional intent suggestions** (section 4): up to 3 extra lexical sources, off unless a snapshot file is configured.
5. Blocked IDs are removed from every source; `search/fusion.py` fuses sources (unique source names, per-request scope
   checked).
6. `ranking/router.py` routes the fused list through the bounded ranking stage; results are paged, an impression token is
   issued, and a decision trace records each stage's outcome and the source names.

Not on the search path today (traced 2026-12-05 by imports under `app/`): of `ranking/`, only `router.py` is imported by a route
(`routes/search.py`); `exploration`, `final_rerank`, `inference`, `objectives`, `pre_rank` and `registry` are imported by no route
(`inference` imports `pre_rank` and `registry`, and nothing imports `inference`). Of `candidates/`, only `contracts.py` is used;
`orchestrator`, `cold_start`, `similar`, `trending`, `consented_social` and `social_graph` are imported by nothing outside
`candidates/`. They have their own tests. Import tracing does not rule out use by scripts or tests.

## 4. Intent layer (`app/intelligence`), the part added in November 2026

Purpose: optionally turn a query into extra search phrases ("expansions" and typed "rewrites") without letting a model
change meaning, identity or eligibility. Everything is behind the `QueryUnderstandingProvider` protocol. Verified by tests unless noted.

| Module | Role |
|---|---|
| `intent.py` | `StructuredDiscoveryIntent` (strict, frozen, `extra=forbid`, version `imd-intent-v2`): parser-owned fields plus bounded `expansions` and typed `rewrites` (`synonym`, `broader`, `substitute`). No identity, tenant, safety or eligibility fields exist in it. |
| `adapter.py` | `GuardedIntentGenerator`: treats provider output as untrusted; validates it; rejects any change to parser-owned meaning or caller catalog IDs; on timeout, miss or invalid output returns the deterministic intent with a reason (`model_off`, `provider_timeout`, `provider_miss`, `provider_invalid`). Includes `ScriptedQueryUnderstandingProvider` (fake) and the `QueryIntentMiss` signal. |
| `guardrail.py` | `CatalogGroundingGuardrail` and `apply_catalog_guardrail`: drop expansions and rewrites sharing no word with the catalogue vocabulary or the query. A lexical check, not a semantic one. |
| `cache.py` | `QueryIntentCache`: exact normalised-query cache with TTL and size bound, scoped by provider name and intent version; never stores failures, invalid output or caller catalog IDs; hits are re-validated by the adapter. In-memory, per process. |
| `telemetry.py` | `InstrumentedIntentProvider`: one record per request (outcome, cache result, bucketed latency, guardrail drops, estimated cost); no query text or identifiers. |
| `chat_provider.py` | `ChatQueryUnderstandingProvider`: Azure OpenAI chat provider. **Off by default** (`intent_provider=none`; enabling needs `no_model=False` and full https and auth config). Query goes in as quoted JSON data; the model may supply only `expansions` and `rewrites`; request cap, spend ceiling, bounded retries, errors carry status only; runs the safety policy first. `local=True` talks to an OpenAI-compatible server on this machine (Ollama): loopback `http` only, no key, non-billable. `intent_from_model_text` is the shared reply check (two-field contract, rebuild from the parse). Tested with a fake transport; run live only in offline evaluations. |
| `claude_cli_provider.py` | `ClaudeCliQueryUnderstandingProvider`: asks Claude through the local `claude -p` command (subscription). Every tool, settings source, slash command and session persistence disabled, empty temp directory, query on stdin as quoted JSON, request cap, errors carry a short reason only. Offline evaluation only; not reachable from settings or serving; the scripts need `--confirm-live`. |
| `precompute.py` | Offline head-query snapshot: `select_head_queries`, `run_offline_query_understanding_batch` (full adapter plus guardrail; records `skipped` counts by reason: exception type name, `emptied_by_guardrail`, `model_returned_nothing`; no query text), atomic `save_snapshot`, strict `load_snapshot` (format and intent-version checked), `PrecomputedQueryUnderstanding` (serving; no network; a miss raises `QueryIntentMiss`). Entries hold only expansions and rewrites; the served intent is rebuilt from the real query's parse. |
| `safety.py` | `IntelligenceSafetyPolicy`: kill switch, input and output token budgets, secret redaction (bearer tokens, key/token/password values; **emails and phone numbers are not redacted**), prompt-injection quarantine. |
| `judge.py`, `refinement.py` | Offline relevance judge with a scripted provider (no model client) and session refinement over the adapter. Not read in depth in this pass. |

### Two flows

Serving (no model call):
```
query -> parse -> adapter.resolve(query)
                    -> PrecomputedQueryUnderstanding (hit: expansions/rewrites | miss: QueryIntentMiss -> deterministic)
                    -> validate -> guardrail -> intent
       -> up to 3 extra lexical sources (intent_lexical_1..3, top 10 each) -> fusion with the main source
```
Wired only when `DISCOVERY_INTENT_SNAPSHOT_PATH` points at a valid snapshot; a missing or invalid file is logged and ignored,
and any adapter error is swallowed per request, so search never fails because of this feature. Extra sources use the same
retriever, eligibility and blocked-ID handling as the main source and, for the OpenSearch service, lexical lookups only (no
embedding call).

Offline build (billable, explicit flags): `intent_precompute` or `offline_evaluation` selects head queries, calls the chat
provider once per query (capped; Azure and Claude CLI need `--confirm-live`, the Azure key only from a named environment variable; `--local` uses Ollama at no cost), validates and guardrails
the answers, and writes the snapshot file. A snapshot holds query text and model suggestions; treat it like the query log.

### Evaluation tools (`app/evaluation`)

| Module | What it does |
|---|---|
| `intent_eval.py` | Fake-provider plumbing report on the golden queries |
| `intent_live_eval.py` | Live safety-bar run: contract violations, fallback rate, latency |
| `intent_precompute.py` | Build a snapshot and measure serving from it |
| `intent_relevance.py` | Golden-corpus relevance: baseline vs suggestions vs a shuffled control |
| `product_search.py` | ESCI product evaluation: BM25 baseline, held-out split, graded nDCG |
| `offline_evaluation.py`, `hybrid_weight_optimizer.py` | Suggestions on real ESCI subset; weight tuning on dev; `--local` and `--claude-cli` model choices; reports include skip reasons |
| `scripts/esci_pool_prepare.py`, `trec_pool_prepare.py`, `wands_query_expansion_benchmark.py` | Offline benchmark helpers: ESCI and TREC evaluation pools in the WANDS layout, and the offline query-expansion test by query length. Results: `docs/research/retrieval-benchmarks.md` |
| `relevance_judge.py`, `calibrate_relevance_judge.py` | LLM relevance judge (Exact, Partial, Irrelevant) with a local-model backend and a Claude CLI backend, and its calibration against the human labels in WANDS: confusion matrix, per-class precision and recall, accuracy and kappa with bootstrap intervals. Evaluation only; the Claude backend needs `--confirm-live`. Calibration results: `docs/research/relevance-judge-calibration.md` |
| `scripts/wands_embedding_benchmark.py` | BM25 vs a dense embedding model vs fusion on WANDS; needs numpy and sentence-transformers, not run in CI |
| `metrics.py` | Pure retrieval metrics (recall, MRR, nDCG, coverage, diversity, calibration) |

Embedding model options, the chosen model (Arctic Embed 2.0 medium through `embedding_provider=local`) and how to switch: `docs/research/embedding-model-options.md`. The in-code default is still the model-free `hashing` embedder.

### Renames to industry terms (2026-12-04)

Applied from `docs/research/industry-search-architecture-terminology.md`. Results sections below and in the chapter plan keep old module names and commands because they record what was run; class names there were updated.

| Old | New |
|---|---|
| `build_snapshot` | `run_offline_query_understanding_batch` |
| `app.evaluation.product_intent_eval` | `app.evaluation.offline_evaluation` |
| `app.evaluation.product_intent_tune` | `app.evaluation.hybrid_weight_optimizer` |
| `IntentProvider` | `QueryUnderstandingProvider` |
| `BoundedIntentAdapter` | `GuardedIntentGenerator` |
| `CatalogVocabulary` | `CatalogGroundingGuardrail` |
| `CachedIntentProvider` | `QueryIntentCache` |
| `ObservedIntentAdapter` | `InstrumentedIntentProvider` |
| `IntentSnapshot` | `QueryIntentSnapshot` |
| `SnapshotIntentProvider` | `PrecomputedQueryUnderstanding` |
| `IntentMiss` | `QueryIntentMiss` |
| `ChatIntentProvider`, `ClaudeCliIntentProvider`, `ScriptedIntentProvider` | `ChatQueryUnderstandingProvider`, `ClaudeCliQueryUnderstandingProvider`, `ScriptedQueryUnderstandingProvider` |

Not renamed: module and file names (`adapter.py`, `precompute.py` and so on), the `intent_provider` setting, the `DISCOVERY_INTENT_SNAPSHOT_PATH` variable and the `intent_lexical_N` source names, which appear in configuration and responses. The research rates several of these class names moderate or weak; there is no published industry name for the wrapper and lookup classes.

### Evidence so far (what the numbers do and do not say)

- Safety, live (`gpt-6-luna`, 30 synthetic queries): 0 contract violations served; fallback 3.3%; p95 latency 9.8 s, over the
  1.5 s bar. The snapshot design takes the model off the query path (serve p95 0.19 ms in-process).
- Relevance on the 30-query golden corpus: nDCG@10 0.377 to 0.567. A hand-written, tiny corpus; direction only.
- Relevance on real ESCI (US 25k subset, 200 held-out queries, BM25 nDCG@10 0.441), weight 1.0 with 3 suggestions, mean
  paired delta with 95% interval: `gpt-6-luna` +0.009 (-0.026 to +0.041); Claude Haiku -0.0004 (-0.041 to +0.037);
  `qwen3` 8B -0.027 (-0.056 to +0.003); `llama3` 8B -0.098 (-0.137 to -0.061). Wrong suggestions cost about -0.25 to -0.30
  every time. Weight tuning on dev found no setting that beats baseline for any model. Coverage 161 to 200 of 200.
- The ESCI test is biased against suggestions (90% of the top 10 unjudged, tail queries, off-domain); see the chapter plan.
- Conclusion carried in `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`: keep the snapshot setting unset; the golden-corpus gain
  should not be quoted. The owner has said the intent layer stays and the gaps are to be worked on; the wiring is still off.

## 5. Data and ranking components (docstring-level map)

| Area | Modules |
|---|---|
| Catalog and domain | `domain/models.py` (immutable contracts), `adapters/catalog.py` (provenance-gated fixture adapter), `generation/catalog.py` (seedable demo catalog), `demo_data.py`, `enrichment/workflow.py` (review-gated metadata) |
| Search and index | `search/*` (lexical, vector, fusion, mapper, OpenSearch mapping), `engine/*` (the catalogue's search-engine interface, below), `opensearch/*` (client, index, bootstrap, retriever, service, products), `indexing/*` (outbox worker, maintenance), `embedding/*` (hashing and Azure OpenAI) |
| Candidates | `candidates/*`: cold start, consented social, social graph, similar items, trending, orchestrator (bounded, degradable sources) |
| Ranking | `ranking/*`: contracts, pre-rank, exploration, objectives, inference with closed-world fallback, final rerank, router, registry; `retrieval/two_tower.py` (CPU baseline); `training/*` (offline, synthetic) |
| Signals and features | `events/*`, `event_lake/writer.py`, `features/*` (point-in-time), `profiles/builder.py`, `integrity/defenses.py`, `experiments/assignment.py`, `simulation/behavior.py` |
| Governance | `policy/eligibility.py`, `privacy/workflow.py` (consent, retention, export, deletion), `audit/ranking.py`, `telemetry/discovery.py`, `monitoring/gates.py`, `persistence/*` (DTOs and migrations) |
| Product ingest | `ingest/*`: build a reproducible product subset from ESCI-shaped files; local directory or private blob store |

### Search engine interface (`app/engine`), added 2026-12-21

The catalogue API reaches its search engine only through one protocol, `app.engine.SearchEngine`. That is the first
step towards Meilisearch as a second engine ([BACKLOG.md](BACKLOG.md#search-engines-meilisearch-support-agreed-2026-12-10)).
OpenSearch (`app/engine/opensearch.py`, `OpenSearchEngine`) is the only implementation: thin wrappers over
`app/opensearch`, with no change in behaviour.

- **What the protocol covers (17 methods):**
  - Indexes: create (with or without a vector field), exists, count, read the embedding spec, the attribute
    types and attribute statistics, add the attributes field to old indexes, rebuild and swap, list and delete an
    account's indexes.
  - Products: load, delete one, check which IDs exist (for the free-plan quota), fetch by ID (rule pins).
  - Queries: keyword search, hybrid search and suggest. Each takes filters, facet kinds, synonym variants and a
    rerank function.
  - `close`.
- **What stays above it:** accounts, quotas, synonyms, rules and approved rewrites (`app/merchandising`), choosing
  keyword or hybrid per index, caching index facts, analytics. Callers pass text, filters and functions; they never
  build query bodies.
- **Engine-neutral types** (`app/engine/types.py`: product hits, facets, pages, embedding specs, vector profiles,
  index-name constants) moved out of `app/opensearch/products.py`, which re-exports them. `EngineError` and
  `EngineUnavailable` are what callers catch; `OpenSearchError` and `OpenSearchUnavailable` subclass them.
- **Wiring:** `app/main.py` builds one `OpenSearchEngine` and sets `catalog.engine`, `products.service`
  (`ProductSearchService`, which the demo route `/v1/products/search` shares) and `products.suggest_engine`.
  Command-line tools and background jobs call `app.engine.create_engine(settings)`.
- **Boundary test:** `tests/test_engine_boundary.py` fails if any module under `app/` imports `app.opensearch`, except
  the package itself, the OpenSearch engine, `app/main.py` (which also runs the legacy experience search
  `/v1/search`) and `app/evaluation/product_search.py` (the offline BM25 benchmark over the demo index). It also
  checks that `OpenSearchEngine` has every protocol method with the same parameters.
- **OpenSearch specifics, recorded rather than abstracted:**
  - An account's index name is an alias over a dated index, and a rebuild polls an in-cluster reindex task.
    `poll_seconds` is passed through.
  - Hybrid search is weighted reciprocal rank fusion of two queries. The protocol promises fused results, not RRF.
  - Facet kinds use the OpenSearch mapping type names (`keyword`, `boolean`, `double`).
  - Index names keep the mapping version (`v2`), so existing indexes keep their names under any engine.

## 6. Configuration gates (`app/config.py`)

| Setting | Default | Effect |
|---|---|---|
| `no_model` | `True` | Model-backed features refuse to start unless `False` |
| `embedding_provider` | `hashing` | `azure_openai` is a billable model call; needs `no_model=False` and the OpenSearch backend |
| `intent_provider` | `none` | `azure_openai_chat` needs `no_model=False`, endpoint, deployment, https and auth settings; caps via `intent_max_requests`, `intent_cost_per_request_usd`, `intent_max_spend_usd` |
| `intent_snapshot_path` (`DISCOVERY_INTENT_SNAPSHOT_PATH`) | unset | Serve precomputed suggestions; no model call at serve time |
| `search_backend` | `memory` | `opensearch` needs `opensearch_url`; staging and production need https and credentials |
| `auth_enabled` | `False` | Entra token verification; production requires auth, TLS and audit logging on |

## 7. What is not verified or not done

- What is live in Azure now (last known: images `d95a10d`; not re-checked, and the Azure account is being fixed).
- Relevance for the experiences catalogue on real data (none exists; the pilot runs a fictional catalogue).
- ESCI and TREC data terms: the owner decided on 2026-12-05 that the data is for internal evaluation only and never shown to customers; the files stay local and untracked.
- Any claim of LLM-powered or agentic search, learned personalisation, or engagement gains: not made.
