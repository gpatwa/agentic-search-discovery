# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-08, after PR #52 and the Japanese weight change. Supersedes the 2026-12-01 note; history is in `git log`.

## Read first

- `CLAUDE.md`: the rules. It is binding.
- `docs/DISCOVERY_ARCHITECTURE.md`: the components.
- `docs/research/retrieval-benchmarks.md`, `embedding-model-options.md` and `relevance-judge-calibration.md`: every
  relevance number and how it was measured.
- `docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md`: the intent-layer log.
- `docs/DISCOVERY_STATUS.md`: older register. Where it disagrees with this file, this file wins.

## Standing rules from the owner

- **Azure is on hold.** No deploys, cloud changes, Terraform apply or live validation unless the owner asks in the
  current task.
- Local work is fine: Docker, a local OpenSearch, the local embedding model, and Claude CLI runs when the owner asks.
- LLM query rewrite and expansion are built offline into a snapshot. They are never called live at query time.
- Branch from `origin/main` for every change. Merge your own PR once every check is green
  (`gh pr merge <n> --auto --merge`).
- Benchmark datasets (WANDS, ESCI, TREC): the owner decided their terms are not a blocker for internal evaluation. They
  are never shown to customers and never committed; data stays outside the repository.
- Never claim a test or benchmark passed unless you ran it. Say what you did not run.

## State

- Local check on 2026-12-08 with the CJK weight change: `pytest` 645 passed, 8 skipped (OpenSearch integration tests
  without `DISCOVERY_TEST_OPENSEARCH_URL`); `ruff check` clean. Licence is Apache 2.0 (PR #28).
- Local stack on 2026-12-08: a clean `scripts/local_model.sh` install (new venv, pinned packages, empty Hugging Face
  cache) served the model at the pinned revision and `check` gave 768 dimensions. Against OpenSearch 2.15 in Docker the 6
  OpenSearch integration tests passed. The bootstrap indexed 43 items with the model's vectors on analyzer
  `imd-analyzer-v2`, which splits `推理小説` into `推理`, `理小`, `小説`. Through the API, a Japanese query that matched an
  added Japanese item on both sources scored 3/61 (vector weight 2), and an English query scored 4/61 (weight 3).
- OpenSearch 3.10.1 (Lucene 10.6) on 2026-12-09, local Docker: `pytest` with `DISCOVERY_TEST_OPENSEARCH_URL` set gave
  680 passed, 1 skipped (lightgbm not installed), so all 7 live-cluster tests passed. The bootstrap indexed 43 items with
  768-dim model vectors; experience search returned lexical plus vector evidence; the catalogue API hybrid scenario gave
  the same results and scores as on 2.15; the `cjk_bigram` analyzer gives the same pairs. The pilot VM's cloud-init
  still pins 2.15.0 (Azure on hold; see `docs/BACKLOG.md`).
- Deployed pilot: last known images `d95a10d` (2026-11-11). Not re-checked, and none of the work since is deployed.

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

- Chinese: the CJK weight comes from Japanese data only.
- Real head, torso and tail by traffic: no query log exists here (pilot telemetry is on Azure).
- Anything on Azure.

## Gotchas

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

1. On hold until the owner says Azure is fixed: compare with `text-embedding-3-small`; re-check the live pilot.
2. Deferred by the owner (2026-12-08): a full-corpus TREC 2023 run. About 5.5 to 10 hours of embedding on a Mac, and the
   in-memory BM25 will not hold 1.1 million products.
3. A real head/torso/tail analysis needs a query log.
4. Accepted future scope, not scheduled: see [BACKLOG.md](../BACKLOG.md). Permission filtering is scoped later as part
   of security and governance.
