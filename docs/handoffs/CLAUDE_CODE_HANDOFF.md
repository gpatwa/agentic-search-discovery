# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-19, after PR #122 (scheduled rewrites). Supersedes the 2026-12-17 notes; history is in `git log`.

## Read first

- `CLAUDE.md`: the rules. It is binding.
- `docs/CATALOG_API.md`: the self-serve catalogue API, the current track: accounts, keys, loading, search,
  merchandising, analytics and events.
- `docs/QUICKSTART.md`: the five-minute local path with `curl`.
- `docs/SELF_RUN.md`: the one-command self-run stack (`scripts/self_run.sh`), the launch route the owner chose. Hybrid
  search is on by default there (bundled CPU embedder); `SEARCH_MODE=keyword` turns it off.
- `apps/landing/`: the public landing page, live at https://discovery.koraiq.dev (Cloudflare Pages).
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
- Merging anything under `apps/landing/**` deploys the live site (`.github/workflows/landing-deploy.yml`), so landing
  PRs need the owner's yes. Run `scripts/sync_landing.sh` after an edit; `--check` fails if the in-app copy drifted.
- Never commit `reports/` or `research_notes/` (owner files), Terraform backend or variable files, or plan files.
- Benchmark datasets (WANDS, ESCI, TREC): the owner decided their terms are not a blocker for internal evaluation. They
  are never shown to customers and never committed.
- Docker containers named `hr-stack-*` belong to another project. Stop only what you started.
- Never claim a test or benchmark passed unless you ran it. Say what you did not run.

## State

- `origin/main` after PR #122 (`8418556`); CI on main passed with #121 and #122 together. CI (full suite on Postgres
  17) runs on every PR. The API is not deployed anywhere; only the static landing page is live.
- Nothing in flight on 2026-12-19: no open PRs, no running side sessions.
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
| SQLite to Postgres copy | #96 | `python -m app.accounts.copy_to_postgres --sqlite PATH [--postgres-url] [--schema] [--dry-run]` |
| SQLite to Postgres move at start-up | #121 | Setting `DISCOVERY_DATABASE_URL` with `DISCOVERY_ACCOUNTS_DB` still set copies the file into an empty schema once (`app/accounts/sqlite_import.py`; marker row `copied_from_sqlite` in `discovery_migrations`; advisory lock; `all`/`control` only; a failed copy stops start-up). The command stays for `--dry-run` |
| Rebuild sweep across hosts | #97 | Owner heartbeat table `rebuild_owners` (Postgres migration `0002_rebuild_owners`); a restart or `kill -9` no longer strands jobs |
| Admin console at `/admin` (part 1) | #109 | React Router 7.18.8; sign-in with the account's secret key (sessionStorage only, `dpk_` refused); merchandising rules with before/after preview. Radix switch, tabs and toast only; the browser's own dialog and select, because Radix dialog and select inject `<style>` tags the CSP blocks |
| Control and data plane roles | #113 | `DISCOVERY_ROLE=all\|control\|data` (default `all`, unchanged). `data` mounts only catalogue search and events, `/health` and `/ready`, and runs no rebuilds. Demo routes and MCP are control plane. `app/planes.py` assigns every route; an unassigned route fails a test and stops a `control` or `data` process |
| Autocomplete | #119 | `POST /v1/catalog/suggest` (data plane, secret and `dpk_` keys, not metered, not logged): mined query completions (`python -m app.suggestions.mine`, 5 searches on 2 days, privacy filter) plus `bool_prefix` product, brand and category matches with no re-index; demo type-ahead with an ARIA combobox |
| Data plane config snapshot and writes | #115, #117 | A `data` process polls a per-account config version about every 2 s and serves the last snapshot for up to 24 h if the database is down (`/ready` reports `degraded`); query-log and event writes are queued in the background with a database deadline. Live-checked with one `control`, two `data` and one `all` process on Postgres |
| Synonym drafts | #116 | Synonym sets have an `enabled` state; MCP `create_synonym_set` creates disabled sets only |
| Proposals screen | #118 | Console screen to review MCP proposals (suggested rewrites, disabled rules and synonym sets) |
| Automatic suggestion mining | #120 | Job scheduler on the control plane (`app/jobs`, `job_runs` table as lease); mining daily by default (`DISCOVERY_SUGGESTION_MINING_SECONDS`, `0` = off); status, "Refresh now" (rate-limited) and block-list screens in the console |
| Scheduled rewrites | #122 | `DISCOVERY_REWRITE_PROVIDER=none` (default) \| `azure_openai_chat` \| `claude_cli` \| `scripted` (local and test only); live providers need `DISCOVERY_NO_MODEL=false` and a per-account opt-in with a notice on the Proposals screen; daily, 50 queries, 3 candidates, stops at 50 pending; `looks_private` runs before anything reaches a model; model replies stay `suggested` until a person approves |
| MCP tools | #107 | `POST /api/discovery/v1/mcp`, off unless `DISCOVERY_MCP_ENABLED=true`; secret keys only (`X-API-Key` or Bearer), `dpk_` and browser `Origin` refused; 9 read tools; `propose_rewrite` (stored as suggested) and `create_rule` (always disabled); no approve, enable or delete tool; no synonym write tool; `search_preview` counts toward the monthly quota; MCP 2025-11-25, stateless, JSON only, no SDK |
| Admin console | #109, #110 | `/admin` in the web app (front end only): sign-in with a pasted secret key (`sessionStorage`); rules with preview; synonyms and rewrites (with source); analytics with links to a rule or rewrite; keys and usage. Native `<dialog>`, CSP unchanged. Live-checked locally in the Docker image; no Keycloak sign-in yet |

- Go-to-market (2026-12-10/11). Owner decisions on 2026-12-11: launch self-run first; test the "OpenSearch teams"
  customer hypothesis first; keep the name and lead with merchandising and analytics; Keycloak for sign-in; pricing
  model free tier plus usage, no prices set; landing page claims limited to built features. Later: the landing page is
  live and indexable (2026-12-15/16); the API is still local only.

| Item | PR | State |
|---|---|---|
| README catalogue section, `docs/QUICKSTART.md` | #73 | Every quickstart command run as written |
| `docs/gtm/POSITIONING.md` and its updates | #74, #78–#80, #85 | Decisions recorded; benchmarks section internal only |
| `/signup` page (open mode, generic OIDC with PKCE) | #75 | Owner approved the security review |
| Landing page at `/welcome/` in the web app, CSP and security headers | #76, #81, #83 | Built-feature claims only; the in-app copy stays `noindex` |
| Landing on Cloudflare Pages at `discovery.koraiq.dev` | #98–#102 | Deploys on merge from `landing-deploy.yml`; checks HSTS, CSP, `nosniff`, `no-referrer` after each deploy |
| Landing redesign and indexing | #103, #106 | `robots.txt` allows all crawlers, `sitemap.xml`, `llms.txt`, canonical and Open Graph tags; no "model off" line; hybrid card says self-run is hybrid by default |
| Keycloak 26.8.2 locally (`scripts/keycloak/`) | #84 | Owner approved; API no longer checks `at_hash` (it never receives the access token) |
| Self-run stack (`deploy/self-run/compose.yaml`, `scripts/self_run.sh`) | #87 | Run from clean volumes: up, smoke, browser sign-up, restart keeps data, reset |
| Postgres store for several hosts (`DISCOVERY_DATABASE_URL`) | #93 | SQLite stays the default; tested on 16 and 17, two local API processes; not deployed |
| Web tooling: Vite 8, Vitest 4, package renamed `discovery-web` | #90 | `npm audit` reported 0 findings |
| API dependencies: FastAPI 0.167, Pydantic 2.14, PyJWT replaces `python-jose` | #91 | Owner accepted the stricter token checks: no `aud` claim means 401 |
| Hosted plan; both hosted and self-run | #111, #112 | `docs/gtm/HOSTED_PLAN.md`. Decision 14: offer both, from one codebase; the hosted service is planned, not available. Decisions 15 to 19 open |
| Public hostname `discovery.koraiq.dev` | #92 | Decision 13; now serves the landing page only (proxied CNAME to `discovery-landing.pages.dev`) |
| Agentic search spike and roadmap | #82 | Research only (`docs/research/agentic-search-spike.md`); its first item became #107 |
| Self-run hybrid by default | #104 | Embedder container (Arctic Embed 2.0 medium, CPU, pinned revision); `DISCOVERY_LOCAL_EMBEDDING_SERVICE_HOST` (one Compose service name, `local` environment only); about 2.2 GB RAM and 7 GB disk measured |
| LightGBM trainer fix | #95 | float64 arrays; falling back to linear now logs a warning; real LightGBM ran only in CI |
| Flaky events test | #105 | Uses distinctive sentinel values instead of "c1" |

- Data store: SQLite by default, Postgres when `DISCOVERY_DATABASE_URL` is set (`app/storage`,
  `docs/POSTGRES_STORE_DESIGN.md`). Store tests run on both with `DISCOVERY_TEST_POSTGRES_URL`.
- Local development uses OpenSearch 3.10.1. The pilot VM's cloud-init still pins 2.15.0 (Azure on hold).
- Deployed pilot: last known images `d95a10d` (2026-11-11). Not re-checked; none of the work since is deployed.

## Search defaults (what the code does today)

| Setting | Default | Notes |
|---|---|---|
| Lexical (BM25) | on | Japanese and Chinese text is split into character bigrams (`cjk_bigram`), mapping `v2`. |
| `embedding_provider` | `hashing` | `local` (Arctic Embed 2.0 medium via `scripts/local_model.sh`) or `azure_openai` are the real models. |
| Vector and hybrid | on only with a real embedding model (the self-run stack ships one, so it is hybrid there) | The hashing embedder scored below BM25 everywhere (WANDS fused 0.610 vs BM25 0.677). Explicit `DISCOVERY_FEATURE_*` flags win. |
| `hybrid_vector_weight` | 3.0 | Weighted RRF, vector counted 3 to 1 against lexical (`DISCOVERY_HYBRID_VECTOR_WEIGHT`). |
| `hybrid_vector_weight_cjk` | 2.0 | The same for queries with kana or CJK characters (`DISCOVERY_HYBRID_VECTOR_WEIGHT_CJK`). Chosen on Japanese; Chinese not benchmarked. |
| `no_model` | `True` | Model use is optional and off by default. |
| `intent_provider` | `none` | The intent layer stays off. |
| `rewrite_provider` | `none` | Scheduled rewrites stay off; a live provider also needs `no_model=false` and the account's opt-in. |
| Suggestion mining | daily | `DISCOVERY_SUGGESTION_MINING_SECONDS=86400`; control plane only. |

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
- The self-run package: one host, http on 127.0.0.1; its backup commands were not run. Hybrid by default was run from
  an empty start, restart, mode switch and reset (#104).
- MCP tools with a real MCP client (Claude Desktop or Claude Code): only `curl` was run against `/v1/mcp`.
- Search-engine indexing of the landing page: allowed, sitemap not yet submitted to Google Search Console.
- Postgres store: TLS to the database, separate machines, and the full self-run stack on Postgres. Checked only with two
  API processes on one machine. With SQLite, leases and jobs still cover one host only.
- Public keys were checked in a local browser only. Accepted risks (documented): the key is visible in the page, the
  origin check stops other websites but not scripts, fake events can skew analytics, abuse can use the account's quota.
- Chinese: the CJK vector weight comes from Japanese data only.
- Real head, torso and tail by traffic: no production traffic exists yet.
- Admin console: the Vite dev server, a real MCP client proposing a rewrite, and browsers other than Chromium.
- Start-up copy to Postgres (#121): CI only; no live local run (the only Postgres on this machine belongs to another
  project, and `psycopg` is not installed locally).
- Scheduled rewrites (#122): live-checked with the `scripted` provider only; no call to Azure OpenAI or the Claude CLI.
  No local chat model is bundled for self-run.
- Suggestion mining and rewrites on real traffic: none exists yet, so the thresholds and the rescued share are unmeasured.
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
- The Cloudflare token in `CLOUDFLARE_API_TOKEN` is shared with the sibling analytics product (owner's choice). It can
  read the zone but not DNS records, so the workflow's DNS step prints `UNREADABLE` and moves on; that is expected.
  Changing that token for the other product breaks this repo's deploy.
- A Mac that resolved `discovery.koraiq.dev` before the DNS record existed may cache the miss; test with
  `curl --resolve discovery.koraiq.dev:443:104.21.16.1 https://discovery.koraiq.dev/`.
- Without `psycopg` installed locally, the full suite stops at `tests/test_postgres_store.py`; CI runs it on Postgres.

## Next actions

1. Under way: disjunctive facets (counts for the other values of a filtered key). Other candidates: keyword search over
   attribute values; rebuild cancellation and orphan clean-up; the engine interface for Meilisearch; from section 3 of
   `docs/gtm/HOSTED_PLAN.md`: Redis for rate limits and the config-version signal, region pinning, console sign-in
   through an identity provider with team roles, billing, privacy, tenant isolation tests. See `docs/BACKLOG.md`.
2. Needs the owner's yes: sign-off on the mining thresholds and the scheduled-rewrite defaults; connect a real MCP client to a local stack with `DISCOVERY_MCP_ENABLED=true` (it changes their
   Claude configuration); submit the sitemap in Google Search Console (their Google account).
3. Still the owner's: decisions 15 to 19 in `docs/gtm/POSITIONING.md` (the hosted service's first customer, licence,
   cloud and first region, prices, lifting the Azure hold), and any public claim beyond built features. Do not decide
   or publish.
4. On hold until the owner says Azure is fixed: compare with `text-embedding-3-small`; re-check the live pilot.
5. Deferred by the owner: a full-corpus TREC 2023 run.
