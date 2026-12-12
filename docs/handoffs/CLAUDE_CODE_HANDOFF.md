# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-12, after PR #93 (Postgres store). Supersedes the 2026-12-11 notes; history is in `git log`.

## Read first

- `CLAUDE.md`: the rules. It is binding.
- `docs/CATALOG_API.md`: the self-serve catalogue API, the current track: accounts, keys, loading, search,
  merchandising, analytics and events.
- `docs/QUICKSTART.md`: the five-minute local path with `curl`.
- `docs/SELF_RUN.md`: the one-command self-run stack (`scripts/self_run.sh`), the launch route the owner chose.
- `docs/KEYCLOAK.md`: Keycloak as the sign-up identity provider, run locally.
- `docs/gtm/POSITIONING.md`: positioning, competitor table, and the owner's decisions so far (section 7). Still a
  draft beyond those decisions.
- `docs/BACKLOG.md`: accepted future scope, including the Meilisearch plan and the follow-ups to each feature.
- `docs/DISCOVERY_ARCHITECTURE.md`: the components.
- `docs/research/retrieval-benchmarks.md`, `embedding-model-options.md` and `relevance-judge-calibration.md`: every
  relevance number and how it was measured.
- `docs/DISCOVERY_STATUS.md`: older register. Where it disagrees with this file, this file wins.

## Standing rules from the owner

- **Azure is on hold.** No deploys, cloud changes, Terraform apply or live validation unless the owner asks in the
  current task. The full-corpus TREC run is deferred too; do not re-offer it. Both wait until local work is done.
- Local work is fine: Docker, a local OpenSearch, the local embedding model, and Claude CLI runs when the owner asks.
- Models run offline only. LLM query rewrite and expansion are built offline and approved by a person; nothing calls a
  model at query time. Merchandising rules are deterministic.
- Downloads, new packages, and anything a person must approve (rewrites, thresholds, security, licensing, go/no-go)
  need the owner's explicit yes. Never infer it.
- Plan and review on the strongest model; hand decided, well-specified implementation to a cheaper model. Then review
  the diff yourself, run the full suite and do a live local check before opening the PR. Recent PRs had real bugs that
  only the review or the live check caught.
- Branch from `origin/main` for every change. Merge your own PR once every check is green
  (`gh pr merge <n> --auto --merge`).
- Never commit `reports/` or `research_notes/` (owner files), Terraform backend or variable files, or plan files.
- Benchmark datasets (WANDS, ESCI, TREC): the owner decided their terms are not a blocker for internal evaluation. They
  are never shown to customers and never committed.
- Docker containers named `hr-stack-*` belong to another project. Stop only what you started.
- Never claim a test or benchmark passed unless you ran it. Say what you did not run.

## State

- `origin/main` after PR #93. Its author session reported `pytest` 1054 passed without a Postgres URL and 1285 passed
  with one (Postgres 16 and 17). Nothing is deployed.
- Catalogue API (the SaaS track), all merged:

| Area | PRs | What exists |
|---|---|---|
| Accounts, keys, load, search | #55, #58, #60 | Self-serve accounts and API keys; hybrid search per catalogue; vector profiles |
| Search analytics | #61, #62 | Query log with UBI field names; summaries; 90-day retention |
| Merchandising | #63, #64 | Rules (pin, boost, bury, hide), synonyms, attributes, filters, boosts |
| Zero-result rewrites | #65 | Offline suggestions, human approval, once-only fallback at search time |
| Facets | #66 | Facet counts over the same set as `total_matches` |
| Sign-up protection | #67 | `DISCOVERY_SIGNUP_MODE` off/open/verified (OIDC token), slowapi rate limits |
| Background rebuilds | #68 | 202 jobs, progress, cross-process lease in SQLite |
| Account deletion | #69 | Confirmed deletion of indexes and every `account_id` table |
| Click and conversion events | #71 | UBI 1.3.0 events; click-through, conversion, low-engagement queries; UBI export |
| Plans, quotas, usage | #85 | `free`/`usage` plans (operator command only); monthly counters; free caps `DISCOVERY_FREE_MAX_*` (0 = unlimited); `GET /v1/usage` |
| Public keys and CORS | #88 | `dpk_` keys: search and events only (default deny, route-walk test); 1 to 20 exact origins; CORS on those two routes only; per-key and per-IP limits; `GET /v1/account/keys` |

- Go-to-market (2026-12-10/11). Owner decisions on 2026-12-11: launch self-run first; test the "OpenSearch teams"
  customer hypothesis first; keep the name and lead with merchandising and analytics; Keycloak for sign-in; local only
  (no deploy or Azure; hostname chosen, not set up); pricing model free tier plus usage, no prices set; landing page claims limited to built
  features.

| Item | PR | State |
|---|---|---|
| README catalogue section, `docs/QUICKSTART.md` | #73 | Every quickstart command run as written |
| `docs/gtm/POSITIONING.md` and its updates | #74, #78–#80, #85 | Decisions recorded; benchmarks section internal only |
| `/signup` page (open mode, generic OIDC with PKCE) | #75 | Owner approved the security review |
| Landing page at `/welcome/` in the web app, CSP and security headers | #76, #81, #83 | Built-feature claims only; `noindex`; not deployed |
| Keycloak 26.8.2 locally (`scripts/keycloak/`) | #84 | Owner approved; API no longer checks `at_hash` (it never receives the access token) |
| Self-run stack (`deploy/self-run/compose.yaml`, `scripts/self_run.sh`) | #87 | Run from clean volumes: up, smoke, browser sign-up, restart keeps data, reset |
| Postgres store for several hosts (`DISCOVERY_DATABASE_URL`) | #93 | SQLite stays the default; tested on 16 and 17, two local API processes; not deployed |
| Web tooling: Vite 8, Vitest 4, package renamed `discovery-web` | #90 | `npm audit` reported 0 findings |
| API dependencies: FastAPI 0.167, Pydantic 2.14, PyJWT replaces `python-jose` | #91 | Owner accepted the stricter token checks: no `aud` claim means 401 |
| Public hostname `discovery.koraiq.dev` | #92 | Decision 13; no DNS, hosting or certificate |
| Agentic search spike and roadmap | #82 | Research only (`docs/research/agentic-search-spike.md`) |

- Data store: SQLite by default, Postgres when `DISCOVERY_DATABASE_URL` is set (`app/storage`,
  `docs/POSTGRES_STORE_DESIGN.md`). Store tests run on both with `DISCOVERY_TEST_POSTGRES_URL`.
- Local development uses OpenSearch 3.10.1. The pilot VM's cloud-init still pins 2.15.0 (Azure on hold).
- Deployed pilot: last known images `d95a10d` (2026-11-11). Not re-checked; none of the work since is deployed.

## Search defaults (what the code does today)

| Setting | Default | Notes |
|---|---|---|
| Lexical (BM25) | on | Japanese and Chinese text is split into character bigrams (`cjk_bigram`), mapping `v2`. |
| `embedding_provider` | `hashing` | `local` (Arctic Embed 2.0 medium via `scripts/local_model.sh`) or `azure_openai` are the real models. |
| Vector and hybrid | on only with a real embedding model | The hashing embedder scored below BM25 everywhere (WANDS fused 0.610 vs BM25 0.677). Explicit `DISCOVERY_FEATURE_*` flags win. |
| `hybrid_vector_weight` | 3.0 | Weighted RRF, vector counted 3 to 1 against lexical (`DISCOVERY_HYBRID_VECTOR_WEIGHT`). |
| `hybrid_vector_weight_cjk` | 2.0 | The same for queries with kana or CJK characters (`DISCOVERY_HYBRID_VECTOR_WEIGHT_CJK`). Chosen on Japanese; Chinese not benchmarked. |
| `no_model` | `True` | Model use is optional and off by default. |
| `intent_provider` | `none` | The intent layer stays off. |

## Evidence behind the defaults

- Weighted fusion: on held-out halves, weight 3 beat equal fusion by +0.013 nDCG@10 on WANDS, +0.030 on ESCI English,
  +0.033 Spanish. TREC showed no clear change. The weight was chosen on the same sets, so it is not itself a held-out
  number.
- Japanese with bigram BM25 (PR #50): both halves chose weight 2; held-out against equal fusion +0.001 (-0.006 to
  +0.008); w=3 scored 0.632 against 0.635 for w=1. The owner chose a lower weight for these queries, so CJK queries use 2.
- Short and long queries (PR #52, a stand-in for head/torso/tail, not traffic data): the model and w=3 beat BM25 in every
  third on WANDS and ESCI en/es; w=3 trails equal fusion on Japanese short queries and TREC's shortest third.
- Japanese BM25 on the ESCI ja pool: whole runs 0.371, single characters 0.515, bigrams 0.594 nDCG@10. Kuromoji was not
  tried (it needs a plugin).
- Intent layer: no model beat the BM25 baseline outside noise on real ESCI (Azure, local Ollama models, Claude Haiku).
  Offline Haiku expansion lowered hybrid nDCG on WANDS by 0.046. Do not quote the golden-corpus +0.19.

## Not verified

- Redis storage for rate limits (counts are per process today; the `redis` package is not in requirements).
- A hosted identity provider: Keycloak runs only locally in `start-dev` with an embedded database.
- The self-run package: one host, http on 127.0.0.1, keyword search only (the local embedding model is not reachable
  from the containers yet), and its backup commands were not run.
- Postgres store: TLS to the database, separate machines, and the full self-run stack on Postgres. Checked only with two
  API processes on one machine. With SQLite, leases and jobs still cover one host only.
- Public keys were checked in a local browser only. Accepted risks (documented): the key is visible in the page, the
  origin check stops other websites but not scripts, fake events can skew analytics, abuse can use the account's quota.
- Chinese: the CJK vector weight comes from Japanese data only.
- Real head, torso and tail by traffic: no production traffic exists yet.
- Anything on Azure.

## Gotchas

- Catalogue routes sit under `/api/discovery` (for example `/api/discovery/v1/catalog/search`). `/v1/products/search` is
  the shared demo index.
- A live catalogue API needs `DISCOVERY_ACCOUNTS_DB`, `DISCOVERY_SEARCH_BACKEND=opensearch` and
  `DISCOVERY_OPENSEARCH_URL`; for local sign-up add `DISCOVERY_SIGNUP_MODE=open`. Products need `product_id`, `title` and
  `locale`.
- Routes in modules with `from __future__ import annotations` must use `rate_limit.limit(...)`, not `limiter.limit`.
  `tests/conftest.py` resets rate limits before every test.
- `FakeCluster` in `tests/test_catalog_api.py` emulates aliases, async `_reindex` tasks and `_cat/indices`; use
  `InlineExecutor` to run rebuild jobs synchronously.
- zsh: quote URLs containing `?` in curl.
- `scripts/local_model/server.py` pins the default model to a revision (PR #49). The remote code ships in the model's
  own repository, so the one revision pins both weights and code. Pass `--revision` for another model.
- The local model server uses port 11435, because Ollama usually owns 11434.
- Indexes built before PR #47 use the old analyzer. Rebuild with `python -m app.opensearch.bootstrap` to get bigrams.
- Benchmark CSVs are tab-separated. The evaluation BM25 tokenizer is `[a-z0-9]+`; pass `--bm25-unicode` for non-English
  sets.
- `create_app()` replaces the module globals `search.service`, `products.service` and `home.service`; tests that call it
  with special env restore them with monkeypatch (see `tests/test_app_wiring.py`).
- Never use `str.splitlines()` on product text (U+2028, U+0085).
- `ubuntu-latest` is Ubuntu 26.04; CI is pinned to `ubuntu-24.04`. Deploy, infra and VM workflows are not.
- macOS: `sed -i ''`, no `timeout` command, `gzip -dc` instead of `zcat`.
- Do not `git add docs/diagrams/*` with a glob: it picks up ignored visual-check sidecars.

## Next actions

1. The owner picks the next item. Candidates: MCP tools over merchandising, rewrites and analytics (agentic roadmap,
   `docs/BACKLOG.md`); an admin console for merchandisers; autocomplete and query suggestions; Redis for rate limits;
   making the local embedding model work in the self-run stack; the Meilisearch engine interface and benchmark gate.
   Smaller follow-ups: copy existing SQLite data to Postgres; a rolling restart can fail a rebuild that has been queued
   for a long time on another host; the LightGBM trainer always falls back to the linear one, because `_fit_lightgbm`
   passes a list of tuples instead of a numpy array.
2. Still the owner's: prices, hosting, and any public claim beyond built features. Do not decide or publish.
3. On hold until the owner says Azure is fixed: compare with `text-embedding-3-small`; re-check the live pilot.
4. Deferred by the owner: a full-corpus TREC 2023 run.
