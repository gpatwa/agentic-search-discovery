# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-10, after PR #76 (go-to-market drafts). PR #75 (sign-up page) is open, waiting for the owner's
security approval. Supersedes the earlier 2026-12-10 note; history is in `git log`.

## Read first

- `CLAUDE.md`: the rules. It is binding.
- `docs/CATALOG_API.md`: the self-serve catalogue API, the current track: accounts, keys, loading, search,
  merchandising, analytics and events.
- `docs/QUICKSTART.md`: the five-minute local path with `curl`.
- `docs/gtm/POSITIONING.md`: draft positioning, competitor table and open decisions. Not approved for public use.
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

- `origin/main` after PR #76. Last API code change was #71: `pytest` 948 passed, 8 skipped; `ruff check` clean. CI
  green on #71 to #76.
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

- Go-to-market groundwork (2026-12-10), run as parallel sessions from one coordinating session:

| Item | PR | State |
|---|---|---|
| README catalogue section, `docs/QUICKSTART.md` | #73 | Merged; every quickstart command run as written on local OpenSearch |
| `docs/gtm/POSITIONING.md` | #74 | Merged; draft, not approved for public use; section 7 lists 9 open decisions |
| `/signup` page in `apps/discovery-web` | #75 | **Open, not merged.** Security gate: the owner said "not yet". Open mode plus generic OIDC with PKCE, no provider chosen, no new packages. CI green, 126 web tests |
| `apps/landing/` static landing page | #76 | Merged; draft banner; not deployed; leaves out benchmarks, prices, competitor table and "agentic" claims |

- Data store: SQLite now, behind protocols (`AccountStore`, `RebuildStore`, `QueryLog`, `MerchandisingStore`) so
  Postgres can replace it.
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
- A real identity-provider tenant for verified sign-up, in the API and in the `/signup` page (#75); both were tested
  only against local fakes.
- The web app's nginx sends no Content-Security-Policy header; add one before a public launch (the sign-up page shows
  the API key).
- Several hosts: the rebuild lease and jobs cover processes on one host only.
- Events from shoppers' browsers: every API key is full power, so browser use needs a scoped public key and CORS. This
  is a security-gated follow-up in the backlog; today events come from the customer's server.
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

1. PR #75 (sign-up page) waits for the owner's security approval. Do not merge it without their explicit yes. The
   landing page's "Sign up" link 404s until it merges and the landing page is served from the web app's address.
2. Go-to-market decisions are the owner's (`docs/gtm/POSITIONING.md` section 7): identity provider, pricing, which
   public claims to approve, hosting and domain, and whether a public demo exists. Do not decide or publish any.
3. The owner picks the next backlog item. Candidates: a scoped public key and CORS (unblocks browser events and
   browser search; security gate); autocomplete and query suggestions; facet follow-ups; Redis for rate limits; the
   Postgres store; per-account quotas; filter extraction from natural-language queries; the Meilisearch engine
   interface and benchmark gate.
4. On hold until the owner says Azure is fixed: compare with `text-embedding-3-small`; re-check the live pilot.
5. Deferred by the owner: a full-corpus TREC 2023 run.
