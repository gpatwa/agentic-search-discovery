# Chapter plan: a live intent model, behind gates

Status: **proposal for the owner's review.** Nothing here is built, approved or run. Written 2026-11-12.
It follows `docs/DISCOVERY_INTENT_GATEWAY_CHAPTER_PLAN.md`, whose steps 1 to 5 are merged (typed rewrites, catalogue
guardrail, head-query cache, telemetry, fake-provider evaluation).

Model use stays optional and off by default. Today the only live model call is Azure OpenAI embeddings. Nothing in this
plan changes a README claim; that is gate G7 below.

## Goal

Put one real model behind the existing `QueryUnderstandingProvider` interface, prove on evidence that it helps without breaking the
safety boundary, and keep the deterministic path as the fallback and kill-switch target. "Helps" is defined before any
live call, not after (gate G3).

## What already exists (verified in the repo)

- `QueryUnderstandingProvider` and `GuardedIntentGenerator`: provider output is untrusted, validated, and checked to leave parser-owned
  meaning and caller catalog IDs unchanged; any failure falls back to the deterministic intent.
- Guardrail, cache and telemetry from the previous chapter; an evaluation harness that so far only exercises fakes.
- `IntelligenceSafetyPolicy`: kill switch, input and output token budgets, redaction, prompt-injection quarantine.
- Config gates: `no_model=True` by default; model-backed features (`features.llm`, `learned`, Azure embeddings) refuse to
  start unless `no_model=False`. Azure auth modes `key`, `managed_identity`, `az_cli` already exist for embeddings.
- `app/embedding/azure_openai.py` is the pattern to copy: hard cap on calls per process, bounded retries on throttling only,
  errors that carry the HTTP status and never the input, construction makes no network call.
- ADR-IMD-076 already says LLM use is offline or shadow only, never creates candidates, and falls back on timeout,
  malformed output, injection or kill switch.

## Owner decisions recorded 2026-11-12 (selections made in session; not infrastructure approvals)

| Gate | Decision |
|---|---|
| G1 | Reuse `compass-pilot-openai` for now (crosses the Compass product boundary, as the embeddings already do). |
| G2 | The redacted query text may be sent, for the pilot only; no user, tenant or session identifiers. Note: the shared safety policy redacts secret-shaped values only, not emails or phone numbers. |
| G3 | Guardrail and safety bars first: 0 contract violations served, fallback rate at most 5%, p95 latency under 1.5 s, relevance comparison on the ESCI subset. No quality claim from the 30 synthetic queries. |
| G4/G5 | Live calls approved for stage 2 (offline evaluation script, not serving), ceiling about USD 5. Not approved: shadow mode, serving (G6), README claim changes (G7). |

## Stages

Each stage ends with a PR that CI has passed. Stages 2 to 4 also need the owner's go-ahead in the session where they run;
CLAUDE.md forbids live validation and cloud changes otherwise.

**Stage 0: decisions (owner).** Answer the open questions below and record the answers in this file.

**Stage 1: provider code, fakes only (no approval needed).** A `ChatQueryUnderstandingProvider` implementing `QueryUnderstandingProvider` over an
injected HTTP client, so tests use a fake transport.
- Prompts are versioned constants, one per rewrite kind (synonym, broader, substitute), asking for strict JSON that matches
  `StructuredDiscoveryIntent`. The user's query goes in as quoted data, never concatenated into instructions.
- Input passes through `IntelligenceSafetyPolicy.inspect` first; output through `inspect_output`, then the adapter's own
  validation and the catalogue guardrail. Reuse, do not duplicate.
- Hard caps: calls per process, output tokens per call, a per-process spend ceiling, a timeout, bounded retries on 429/5xx
  only. Errors carry status only, never the query or response body.
- Wiring behind `no_model=False` and a new explicit flag, default off; the kill switch wins over everything.
- Tests: fake transport covering success, malformed JSON, over-long output, injection text in the query, timeout, 429 then
  success, cap reached, kill switch on, and "no network call at construction". Telemetry cost field uses the configured
  per-call estimate.

**Stage 2: offline evaluation with live calls (owner approval, G1 to G5).** Run the stage 1 provider on an agreed query set
in a script, not in serving. Compare against the deterministic path on the metrics fixed in G3. Output a report; nothing
is served.

**Stage 3: shadow mode (owner approval).** In the pilot, call the model on a sample of real queries, log the comparison with
the redacted telemetry, and serve only the deterministic result. This stage needs the sign-in wall and data handling in G2
settled, because it sees real user text.

**Stage 4: limited serving (owner approval, final go/no-go).** Only if shadow results meet the thresholds from G3. Start
with a small cohort behind the flag, with an automatic rollback on the guardrail-drop or fallback rate leaving a band.

## Gates (human decisions; never inferred)

| # | Gate | Why it is the owner's |
|---|---|---|
| G1 | Which model and which Azure account | `compass-pilot-openai` belongs to the Compass pilot (see `docs/DISCOVERY_STATUS.md`); a Discovery-owned account avoids crossing the product boundary. I have no verified facts about the `gpt-6-luna` deployment's capabilities or price and will not assume any. |
| G2 | Data handling | Query text leaves our boundary to the model service. Decide retention, logging and whether any user or tenant data may be sent; the plan assumes the raw query only. |
| G3 | What "better" means and the thresholds | Metrics, minimum query-set size, and pass bars (for example guardrail-drop rate, fallback rate, p95 latency, spend per 1,000 queries) are policy thresholds. The 30 synthetic golden queries are too few and too synthetic to support a quality claim. |
| G4 | Budget | Per-day and total spend ceiling, and who is paid for it. |
| G5 | Running live calls at all | Per CLAUDE.md, each live run needs an explicit request in that session. |
| G6 | Promotion | Moving from offline to shadow to serving is a go/no-go. |
| G7 | Public claims | README keeps "model use optional and off by default" until the owner approves new wording based on measured results. |

## Cost (not yet estimable)

Cost per 1,000 queries depends on the chosen model's price, prompt length and the cache hit rate. I have no verified price,
so this plan does not state one. Stage 1 makes the estimate computable from telemetry (per-call cost field times miss rate);
stage 2 produces the first real number. The cache matters most here: head queries repeat, and the earlier evaluation shows
how the hit rate is measured.

## Deferred on purpose

- Semantic cache: needs an embedding call per lookup and a similarity threshold (a G3-style policy number). Consider only
  after exact-cache hit rates on real traffic show what is left to gain.
- Distilling a smaller model from the teacher's output: only worthwhile with real traffic and an agreed quality bar.
- Web-search grounding: does not fit a catalogue product.
- Personalised intent: no consented behavioural data exists.

## Risks

- **Prompt injection through the query.** Mitigated by policy inspection, quoted-data prompts, strict output validation and
  the closed contract; still needs adversarial tests before stage 2.
- **Silent quality regression after a model or prompt change.** Version the prompt, key the cache by prompt and model
  version (the cache already keys by intent version and provider name), and re-run the stage 2 evaluation on every change.
- **Spend runaway.** Hard caps in code, a budget in G4, and the kill switch.
- **Misleading evidence.** Fake-provider numbers prove plumbing only; any report from stage 2 onward must say what data it
  used and how large it was.

## Open questions for the owner

1. G1: a Discovery-owned Azure OpenAI account, or reuse the Compass one for now? Which model?
2. G2: is sending the raw query text to the model service acceptable for the pilot, and for how long may it be retained?
3. G3: which metrics and pass bars, and where will a larger labelled query set come from (the public ESCI subset in
   `docs/DISCOVERY_ESCI_SCOPE.md`, or something else)?
4. G4: spend ceiling for stage 2.
5. Do you want stage 1 started now? It needs no live call and no cloud change.

## Stage 2 result (run 2026-11-12, owner-approved)

One offline run of `python -m app.evaluation.intent_live_eval`: deployment `gpt-6-luna` on `compass-pilot-openai`, the 30
synthetic golden queries, account key read into process memory only (the Azure CLI identity got HTTP 401 because the Owner
role has no data-plane access; no role was changed). Nothing was served.

| Bar (G3) | Result | Met? |
|---|---|---|
| Contract violations served | 0: every answer went through strict validation and the guardrail; parser meaning preserved on 30/30 | yes |
| Fallback rate at most 5% | 1 of 30 (3.3%), reason `provider_invalid` | yes |
| p95 latency under 1.5 s | p50 3.7 s, p95 9.8 s | **no** |
| Relevance on the ESCI subset | not run: no ESCI data is present locally and downloading it was not approved | open |

Other facts: 41 HTTP requests for 30 queries (the extra 11 were retries; the status codes were not recorded); the guardrail
dropped 77 of 266 suggestions (29%). Cost is not computed because no verified price is known. This says nothing about
relevance quality, and 30 synthetic queries are a small sample.

**Reading.** The live path is safe at the contract level but too slow for the query path as configured. Per G6 this does not
move to shadow or serving. Options for the owner: a faster deployment or lower reasoning effort (unverified), or the
Instacart-style split: precompute intents for head queries offline into the cache and serve only cache hits online.

## Offline head-query precompute (built 2026-11-12, owner-selected route)

`app/intelligence/precompute.py` and `python -m app.evaluation.intent_precompute`: pick the most frequent normalised
queries from a log, run each once through the live provider plus strict validation and the catalogue guardrail, and save a
snapshot (JSON, per query only `expansions` and `rewrites`). `PrecomputedQueryUnderstanding` serves it with no model and no
network; a missing query raises `QueryIntentMiss`, the adapter falls back to the deterministic intent, and telemetry records
`provider_miss`. The served intent is rebuilt from the real query's parse, so an entry cannot alter parser-owned meaning,
and every hit is re-validated. Loading refuses a snapshot from another intent version. A snapshot holds query text and
model suggestions: handle it like the query log.

Run on the 30 synthetic golden queries, with the first 15 acting as the "log" and `gpt-6-luna` as the model (account key in
process memory only, 15 HTTP requests, no retries):

| Measure | Result |
|---|---|
| Head queries kept in the snapshot | 15 of 15 |
| Hit rate over all 30 queries | 0.50 (all hits are the 15 head queries) |
| Hit rate on the 15 held-out queries | 0.00 (they fall back to the deterministic path, as designed) |
| Serve latency from the snapshot | p50 0.10 ms, p95 0.19 ms (in-process, excludes network and the API) |
| Model calls while serving | 0 |
| Parser meaning preserved | 30 of 30 |

So the latency bar (p95 under 1.5 s) is met for served hits, because the model is off the query path. What this does not
show: the golden queries are all distinct, so the "head" here is just the first half and the 0.50 hit rate is an artefact
of that split, not a traffic estimate. A real hit rate needs a real query log. Relevance is still unmeasured (G3), and the
snapshot is not wired into the API routes. Shadow mode and serving remain gated (G6).

## Wired into search (2026-11-12, owner-requested; off by default)

Set `DISCOVERY_INTENT_SNAPSHOT_PATH` to a snapshot file and `/v1/search` adds up to 3 extra lexical sources (named
`intent_lexical_1..3`, top 10 each) for the precomputed suggestions of that query, fused with the normal source by the
existing fusion. Unset (the default), nothing changes. Properties:

- No model call while serving; the query path only reads the loaded snapshot.
- Extras use the same retriever, eligibility and blocked-ID handling as the main source; suggestions come from the validated,
  guardrailed adapter, so they cannot widen what a caller may see.
- A missing or invalid snapshot file is logged and ignored at startup; any adapter error is swallowed per request. Search
  never fails because of this feature.
- The extra source names show in the decision trace's retrieval-stage reason codes; the adapter's outcomes (ok, miss) are
  recorded in-process on `app.state.intent_observer` (no endpoint was added).

Smoke run (not an evaluation): the live-built snapshot loaded over the fictional demo catalog; six head queries returned
`provider_ok` with the three extra sources in the trace, and an unseen query returned `provider_miss` with only the normal
source. Result counts there mean nothing, because the snapshot was built from the golden queries, not this catalog.

**Still unmeasured: whether the suggestions improve relevance.** The extras get equal weight in fusion, so they can change
rankings. Per G6 this stays off until the owner sets thresholds and a relevance comparison (ESCI subset or a real query log)
shows it is better. README claims are unchanged.

## Relevance evaluation on the golden corpus (2026-11-12)

`python -m app.evaluation.intent_relevance`: runs the real `LocalSearchService` over the golden experiences for every golden
query, once as the deterministic baseline and once with a snapshot, and scores both against the golden graded judgments
(k=10). The snapshot is built from query text only (`gpt-6-luna`, 30 live requests plus 7 retries, 27 of 30 queries got an
entry), never from judgments. A control attaches the same suggestions to the wrong queries (values rotated by one).

27 queries have at least one relevant judgment and were scored.

| Metric @10 | Baseline | With suggestions | Delta | Wins / losses / ties | Control (shuffled) delta |
|---|---|---|---|---|---|
| nDCG | 0.377 | 0.567 | +0.191 | 14 / 3 / 10 | -0.000 |
| Recall | 0.451 | 0.698 | +0.247 | 11 / 2 / 14 | +0.080 |
| MRR | 0.370 | 0.577 | +0.208 | 13 / 2 / 12 | -0.003 |

Reading: on this corpus the suggestions help, and the gain is not just "an extra source changes the ranking": the shuffled
control leaves nDCG and MRR flat (recall rises slightly, which is plain broadening). Two categories got clearly worse
(typo and near-duplicate-suppression, nDCG delta -1.0 each: the extra sources pull in the very near-duplicates or
misspelling matches the baseline avoided).

**What this is not.**
- It is not the ESCI comparison from G3: no ESCI data is present and the download was not approved.
- 27 scored queries and 62 judgments (unjudged results count as grade 0) on a roughly 45-document synthetic catalogue,
  with queries and judgments written by the same hand as the fixtures. It shows direction on this corpus, not a quality
  claim, and no significance test was run.
- The G3 safety bars were met earlier except live latency, which the snapshot design removes from the query path. The
  numeric relevance pass bar was never set, so there is no pass or fail yet.
- README claims stay unchanged and the wiring stays off by default until you decide (G6, G7).

## Real ESCI evaluation (2026-11-12, owner-approved download; local benchmark only)

Data: Amazon Shopping Queries (ESCI), `shopping_queries_dataset_examples.parquet` (51.3 MB) and `..._products.parquet`
(1.11 GB) from github.com/amazon-science/esci-data (Git LFS), SHA-256 checked against the LFS pointers. Kept in an untracked
scratch folder; never committed or copied anywhere. Cite Reddy et al. (2022), arXiv:2206.06588. The data terms are still not
confirmed by the owner (`license_status` stays `unconfirmed`); this is a local benchmark only, no hosted use.

The first real-data run exposed a bug the synthetic fixtures could not: `product_search.build_report` split
`products.jsonl` with `splitlines()`, which breaks on U+2028 and U+0085 inside real titles (fixed in PR #16, with a
regression test that fails before the fix).

Setup: the existing ingest builds the US 25,000-product subset (seed 7; 482,088 candidates, 17 quarantined for control
characters). BM25 baseline on the 4,717 held-out queries: nDCG@10 0.449, Exact recall@10 0.619, but only 10% of the top 10
is judged at all (90% unjudged counts as grade 0), so absolute numbers are conservative. Then
`python -m app.evaluation.product_intent_eval`: a deterministic sample of **200 held-out queries** (never dev queries), a
live snapshot from `gpt-6-luna` with a retail-products prompt (344 HTTP requests incl. retries, 739 s; 161 of 200 queries
kept an entry after validation and the catalogue-vocabulary guardrail), then BM25 versus BM25 fused with up to 3
suggestions (RRF k=60, equal weights, top 10 per suggestion; the same shape as the search wiring), and a control with the
suggestions attached to the wrong queries.

| Configuration | nDCG@10 (200 queries) | Paired delta vs baseline (95% bootstrap CI) | Wins / losses / ties |
|---|---|---|---|
| BM25 baseline | 0.441 | n/a | n/a |
| BM25 + suggestions | 0.450 | +0.009 (-0.026 to +0.041) | 44 / 35 / 121 |
| Control: wrong suggestions | 0.180 | -0.261 (-0.304 to -0.219) | 1 / 101 / 98 |

**Reading.** On real ESCI data the suggestions did **not** measurably improve relevance: the interval includes zero. This
does not replicate the +0.19 nDCG seen on the 30-query synthetic golden corpus, which should be treated as an artefact of a
tiny, hand-written corpus. The control shows two things: the suggestions do carry query-specific information (wrong ones
hurt a lot), and equal-weight fusion is risky, because bad suggestions drag results down far more than good ones lift them.

**Not tried, and not claimed.** Down-weighting suggestions, a score threshold, or a different prompt; any of these would be
tuned on the dev split, not the held-out one, and needs more live calls. Other limits: one 25k subset, one model, one
seed, one sample of 200; judged share is only 10%; BM25 is a floor, not the pilot's OpenSearch ranking.

**Consequence for the wiring.** Keep `DISCOVERY_INTENT_SNAPSHOT_PATH` unset (the default). Nothing here supports turning
it on for product search, and the golden-corpus gain should not be quoted as evidence. README claims are unchanged.

## ESCI weight tuning on the dev split (2026-11-12, owner-approved)

`python -m app.evaluation.product_intent_tune`. Protocol fixed before any dev result: dev and held-out queries are disjoint
(by hash); a grid of suggestion weight (0, 0.1, 0.2, 0.3, 0.5, 1.0) x suggestions per query (1 or 3) in weighted
reciprocal-rank fusion; select the highest mean paired nDCG delta on **dev**; call it validated only if its 95% bootstrap
interval is above zero; score the chosen setting once on the held-out sample used before. Dev snapshot: 200 dev queries,
live `gpt-6-luna`; only 80 of the 200 ended with a usable suggestion entry (the held-out snapshot had 161 of 200; I did not
investigate why, so the dev result rests on fewer queries than intended).

| Dev result (200 queries, 80 with suggestions) | Mean nDCG@10 delta (95% CI) |
|---|---|
| weight 0.1 / 0.3 / 0.5 / 1.0, 3 suggestions | +0.008 / +0.012 / +0.015 / +0.016 (all intervals include 0) |
| weight 0.1 / 0.3 / 0.5 / 1.0, 1 suggestion | +0.005 / +0.011 / +0.012 / +0.015 (all intervals include 0) |

Chosen on dev: weight 1.0, 3 suggestions (+0.016, CI -0.001 to +0.035), **not validated** (interval touches zero). Held-out
with that setting is the earlier result: +0.009 (CI -0.026 to +0.041; 44 wins, 35 losses, 121 ties).

**Reading.** Down-weighting did not help: the delta only rises with weight, and no setting separates from zero on dev or
held-out. The effect, if there is one, is small (about +0.01 nDCG) and not distinguishable from noise at this sample size.
No setting is recommended. Not tried: a score threshold, a different prompt, a larger sample, or fusing at the score level
instead of the rank level. Same limits as before (one 25k subset, one model, BM25 baseline, 90% of the top 10 unjudged).
The wiring stays off by default; README claims are unchanged.

## Skip reasons and a local model on ESCI (2026-12-03, owner-approved; local only, no cost)

**Why a new run.** The Azure dev snapshot kept 80 of 200 queries against 161 of 200 held-out, and the cause could not be
recovered because failed queries were skipped silently. PR #22 made snapshots record a count of skipped queries by reason
(no query text, no model output). PR #23 added a local-model mode to the chat provider (loopback `http` only, no key,
non-billable) and a `--local` flag on the two ESCI scripts. The owner chose a local model for the dev snapshot.

**Setup.** ESCI re-downloaded (same two files, SHA-256 checked against the LFS pointers), the same US 25,000-product subset
rebuilt (seed 7; BM25 held-out nDCG@10 0.4486 on 4,717 queries, matching the earlier 0.449). Model: `qwen3:latest` (8.2B,
Q4_K_M) served by the Ollama already installed on this machine, with the same retail-products prompt (`intent-chat-v1`).
Held-out and dev snapshots of 200 queries each, rebuilt with this model (so they are not comparable one-for-one with the
`gpt-6-luna` snapshots), then the same protocol as before: choose weight and suggestion count on dev, score once on held-out.

**Coverage.** 180 of 200 held-out and 179 of 200 dev queries kept a usable entry. All 20 and 21 skips were
`provider_failed:ChatProviderError` (the sub-cause is not split further: invalid JSON, refusal and truncation are not
separated). 200 requests for 200 queries, so no retries and no request cap involved. Dev coverage matching held-out
means the earlier 80 of 200 was not a property of the dev queries; a request cap or throttling in that Azure run is the
likely cause, but that run's artifacts are gone, so this is a guess, not a finding.

**Relevance (nDCG@10; baseline 0.441 on the 200-query held-out sample).**

| Result | Mean delta vs baseline (95% CI) |
|---|---|
| Held-out, weight 1.0, 3 suggestions | -0.027 (-0.056 to +0.003); 34 wins, 39 losses, 127 ties |
| Held-out control, suggestions on wrong queries | -0.267 (-0.307 to -0.226) |
| Dev, weight 0.1 to 1.0 (both limits) | -0.016 to -0.047; weight 0.5 and 1.0 intervals entirely below zero |

The tuner chose **weight 0 (suggestions off)** on dev, which equals the baseline by construction on held-out. No setting
beat the baseline with this model.

**Reading.** With a local 8B model the suggestions do not help and mostly hurt a little; the shuffled control again shows
they carry query-specific information. Together with the `gpt-6-luna` result (+0.009, not distinguishable from zero) this
points at the model and prompt, not the fusion wiring. One small model, one prompt, one 25k subset, 200 queries, 10% of the
top 10 judged, BM25 baseline: nothing here says what a stronger model would do. Timing: about 25 s per query held-out
(5,005 s) and 16 s per query dev (3,298 s), acceptable offline, never on the query path.

**Not done.** Splitting the 20 skips by cause; a different prompt; another model (any download needs approval; `llama3` is
installed locally); a score threshold. The wiring stays off by default; README claims are unchanged.

## Two more models on ESCI: Claude Haiku and llama3 (2026-12-03, owner-approved)

**Why.** The `qwen3` result (previous section) left open whether a better model changes the picture. The owner asked to try
another model, then to use their Claude subscription. Same data, subset, prompt (`intent-chat-v1`, retail products), samples
(200 held-out, 200 dev), fusion and protocol as before; only the model differs.

- **Claude Haiku** through the local `claude` command (`ClaudeCliQueryUnderstandingProvider`, PR #25): every tool, settings source, slash
  command and session persistence disabled, empty temp directory, query on stdin as quoted JSON, same two-field contract and
  guardrail. It sent the redacted text of about 400 ESCI queries to Anthropic and used subscription allowance. Offline
  evaluation only; not reachable from settings or serving.
- **llama3:latest** (8B, Q4_0) through the local Ollama, local mode (PR #23). Free, nothing left the machine.

**Coverage (usable entry / 200, with skip reasons from PR #22).**

| Model | Held-out | Dev | Skips |
|---|---|---|---|
| Claude Haiku | 200 | 200 | none |
| llama3 8B | 199 | 199 | 1 and 1, `ChatProviderError` |
| qwen3 8B | 180 | 179 | 20 and 21, `ChatProviderError` |

**Relevance (nDCG@10; baseline 0.441 on the held-out sample; mean paired delta, 95% bootstrap CI).**

| Model | Held-out, weight 1.0, 3 suggestions | Chosen on dev | Wrong-query control |
|---|---|---|---|
| gpt-6-luna (earlier) | +0.009 (-0.026 to +0.041) | weight 1.0, 3 | -0.261 |
| Claude Haiku | -0.0004 (-0.041 to +0.037); 51 wins, 46 losses, 103 ties | weight 0.3, 1 suggestion: -0.003 (-0.030 to +0.025), not validated on dev (+0.010, -0.018 to +0.036) | -0.296 |
| qwen3 8B | -0.027 (-0.056 to +0.003) | weight 0 (off) | -0.267 |
| llama3 8B | -0.098 (-0.137 to -0.061); 30 wins, 77 losses, 93 ties | weight 0 (off) | -0.244 |

For llama3 every dev weight above 0 was negative with an interval below zero (-0.043 to -0.099). For Haiku every dev delta
had an interval spanning zero (-0.013 to +0.010).

**Reading.** Suggestion quality sets the outcome: the stronger the model, the closer the result gets to zero, and no model
beats the BM25 baseline by a margin that can be told apart from noise. Higher coverage did not mean better suggestions
(llama3 covered 199 of 200 and hurt most). The wrong-query control is strongly negative every time, so the suggestions are
query-specific but do not add relevant products that BM25 misses. This is a measurement of one prompt on one benchmark, not
a statement about the intent layer's value elsewhere.

**Limits.** One 25k subset, 200 queries per sample, 10% of the top 10 judged (a good suggestion that finds an unjudged
product counts as a miss), BM25 baseline rather than the pilot's ranking, one prompt, one seed. Haiku is the smallest
Claude model; a larger one was not tried. The model timings differ (Haiku about 3 s per query, llama3 about 12 s, qwen3
about 16 to 25 s) and are not a quality signal.

**Not done.** A larger Claude model; a different prompt (for example asking for the product-type terms ESCI judges as
exact); a score threshold; splitting the remaining skips by cause; a larger judged sample. The wiring stays off by default;
README claims are unchanged.

> Naming note (2026-12-04): `product_intent_eval` is now `offline_evaluation` and `product_intent_tune` is now `hybrid_weight_optimizer`. The commands above are kept as run.
