# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-07, from `origin/main` at `26f56da` (after PR #47). Supersedes the 2026-12-01 note; history is in `git log`.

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

- No open PRs. CI on `main` passed on 2026-12-06 (PR #47). Licence is Apache 2.0 (PR #28).
- Local check on 2026-12-07 at `26f56da`: `pytest` 643 passed, 8 skipped (OpenSearch integration tests without
  `DISCOVERY_TEST_OPENSEARCH_URL`); `ruff check` clean.
- Deployed pilot: last known images `d95a10d` (2026-11-11). Not re-checked, and none of the work since is deployed.

## Search defaults (what the code does today)

| Setting | Default | Notes |
|---|---|---|
| Lexical (BM25) | on | Japanese and Chinese text is split into character bigrams (`cjk_bigram`), mapping `v2`. |
| `embedding_provider` | `hashing` | `local` (Arctic Embed 2.0 medium via `scripts/local_model.sh`) or `azure_openai` are the real models. |
| Vector and hybrid | on only with a real embedding model | The hashing embedder scored below BM25 everywhere (WANDS fused 0.610 vs BM25 0.677). Explicit `DISCOVERY_FEATURE_*` flags win. |
| `hybrid_vector_weight` | 3.0 | Weighted RRF, vector counted 3 to 1 against lexical (`DISCOVERY_HYBRID_VECTOR_WEIGHT`). |
| `no_model` | `True` | Model use is optional and off by default. |
| `intent_provider` | `none` | The intent layer stays off. |

## Evidence behind the defaults

- Weighted fusion: on held-out halves, weight 3 beat equal fusion by +0.013 nDCG@10 on WANDS, +0.030 on ESCI English,
  +0.033 Spanish and +0.013 Japanese. TREC showed no clear change. The weight was chosen on the same sets, so it is not
  itself a held-out number.
- Japanese BM25 on the ESCI ja pool: whole runs 0.371, single characters 0.515, bigrams 0.594 nDCG@10. Kuromoji was not
  tried (it needs a plugin).
- Intent layer: no model beat the BM25 baseline outside noise on real ESCI (Azure, local Ollama models, Claude Haiku).
  Offline Haiku expansion lowered hybrid nDCG on WANDS by 0.046. Do not quote the golden-corpus +0.19.

## Not verified

- Weighted fusion combined with bigram Japanese BM25: the Japanese fusion run used single characters, and
  `scripts/fusion_weight_benchmark.py` has no bigram option yet.
- A clean install of `scripts/local_model.sh` with the pinned `scripts/local_model/requirements.txt`. The pins were
  tested by downgrading an existing environment.
- Anything on Azure.

## Gotchas

- `scripts/local_model/server.py` loads the model with `trust_remote_code=True` and no pinned revision. The remote code
  ships in the model's own repository, so one `revision=` pins both weights and code.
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

1. Pin the model revision in `scripts/local_model/server.py`.
2. Add a bigram option to `scripts/fusion_weight_benchmark.py`, re-run fusion on ESCI ja and confirm weight 3 holds.
3. Regenerate the intent-layer diagram if it says anything stale.
4. On hold until the owner says Azure is fixed: compare with `text-embedding-3-small`; re-check the live pilot.
5. Optional, ask first: a full-corpus TREC run (memory), and head/torso/tail analysis (needs a query log).
