# Positioning: agentic-search-discovery

> **Draft. Not approved for public use; pricing and every public claim need the owner's sign-off.**

Prepared 2026-12-10 against `origin/main` after PR #72. Competitor facts were read from public pages on 2026-12-10.
Section 5 is internal only. On 2026-12-11 the owner decided open decisions 2, 4 and 5 (see section 7); everything else here is still a draft.

## 1. What it is

**One line:** A self-serve product search API on OpenSearch: hybrid keyword and vector search, merchandising rules,
search analytics and click and conversion events, with model use optional and off by default.

**Short description.** A business signs up for an account, gets an API key, and loads its products. Its shoppers'
queries run as hybrid search: keyword (BM25) and vector results fused together on OpenSearch, with the vector side
switched on only when a real embedding model is configured. The business can steer results without code changes:
pin, boost, bury and hide rules, one-way and two-way synonyms, filters and facets. Queries that find nothing can be
rescued by rewrites, which are suggested offline and used only after a person approves each one. Every search is
logged for analytics, and clicks, add-to-carts and purchases can be sent back as events in the OpenSearch User
Behavior Insights (UBI) 1.3.0 format, then exported in the same format. No model runs at query time; model use is
optional and off by default.

**What "agentic" means today:** nothing shipped. The name describes the roadmap. The intent layer that would interpret
queries with a model is off (`intent_provider=none`), and offline tests did not show it helping
(`docs/research/retrieval-benchmarks.md`, LLM query expansion section). Do not describe the product as agentic or as
"AI search" in public copy until the owner decides otherwise.

**What it is not yet** (from `docs/CATALOG_API.md`, "Not done yet", and `docs/handoffs/CLAUDE_CODE_HANDOFF.md`):

- Not a hosted service. There is no public managed offering; the pilot deployment is on hold and predates this API.
  Decided 2026-12-11: launch self-run first (decision 5).
- No connected identity provider yet (a sign-up page exists in the web app, `/signup`, merged in PR #75); no per-account quotas or per-key limits.
- Events come from the customer's server only. Every API key is full power, so browser-side events and search need a
  scoped public key, which is a security-gated backlog item.
- One host by default (SQLite). Several hosts need the customer's own Postgres; rate limits are still per process.

## 2. Ideal customer and use cases (hypotheses)

These are **hypotheses**, not findings. No customer has been interviewed and no production traffic exists.
Decided 2026-12-11: test **Hypothesis B** first (decision 4). B is still untested with customers; A and C stay listed.

- **Hypothesis A: small and mid-size online shops with a merchandiser but no search engineer.** They want pin, boost
  and hide rules and synonyms through an API, and a zero-result report they can act on, without running a search
  cluster. Use cases: seasonal campaigns (rules with start and end times), fixing zero-result queries, promoting
  brands or stock.
- **Hypothesis B: teams already on OpenSearch, or required to keep data in their own environment.** They value the
  Apache 2.0 licence, the open UBI event format and the ability to run it themselves. Use cases: adding hybrid search
  and merchandising on top of an existing OpenSearch skill set; keeping behaviour data portable.
- **Hypothesis C: shops selling in Japanese (and possibly other CJK languages).** Keyword search that splits Japanese
  into character pairs, plus a vector weight chosen on Japanese data. Use case: Japanese and mixed-language catalogues.
  Chinese has not been benchmarked, so this hypothesis is Japanese-only for now.

## 3. Differentiators (only what the code supports)

| Differentiator | What exactly | Where in the code or history |
|---|---|---|
| Open event format and export | Clicks, add-to-carts and purchases accepted as UBI 1.3.0 events; searches and events exported as UBI 1.3.0 JSON lines (`GET /v1/analytics/ubi-export`). Field names in the query log follow UBI (`query_id`, `user_query`, `query_response_hit_ids`). | PR #71; `services/discovery-api/app/routes/catalog.py` (ubi-export route); `app/analytics/query_log.py`; `docs/CATALOG_API.md` "Click and conversion events" |
| Deterministic merchandising | Rules (pin, boost, bury, hide) with query conditions, time windows and priorities; one-way and two-way synonyms. No model involved; applied on the next search with no re-index. Responses list `applied_rules` and `expanded_queries`. | PRs #63, #64; `app/merchandising/engine.py`, `app/merchandising/models.py`; `docs/CATALOG_API.md` "Merchandising" |
| Models offline only, with a person in the loop | Zero-result rewrites are suggested by an offline command, checked against the catalogue, and used only once a person approves them; nothing over HTTP can start a model call. `no_model` defaults to true and every model provider refuses to start without turning it off. | PR #65; `app/merchandising/models.py` (`RewriteStatus`, approval rule); `app/config.py` (`no_model: bool = True` and its checks) |
| Apache 2.0 licence | The whole repository is Apache 2.0. | `LICENSE`, `NOTICE`, `README.md` |
| Per-locale handling, Japanese bigrams | Japanese and Chinese text is split into overlapping character pairs in both the in-memory and the OpenSearch analyzers (`cjk_width`, `cjk_bigram`); queries with kana or CJK characters use a lower vector weight (2 instead of 3). Normalisation (NFKC, case folding) means `Sofa` and `ＳＯＦＡ` count as one. | PR #47 (bigrams, `app/opensearch/products.py`, `app/search/mapping.py`, `app/search/lexical.py`); PR #53 (`hybrid_vector_weight_cjk` in `app/config.py`) |
| Built on OpenSearch | Standard OpenSearch indexes and analyzers; no proprietary engine. | `app/opensearch/`; `docs/DISCOVERY_ARCHITECTURE.md` |
| Privacy by default in analytics | No end-user identity, IP address or headers stored with searches or events; 90-day retention by default; confirmed account deletion removes indexes and every account table. | PRs #61, #69, #71; `docs/CATALOG_API.md` "Search analytics", "Deleting an account" |

Not differentiators, so not to be claimed: hybrid search (every competitor below offers it), relevance quality against
a named competitor (never measured), scale (only small catalogues and single hosts tested), and anything "agentic".

## 4. Comparison

All competitor facts were read on **2026-12-10** from the sources listed under the table. "Not found" means the pages
read did not say; it is not a claim that the feature is absent. Prices change; re-check before any use.

| | Hosting model | Pricing model | Hybrid / vector | Merchandising | Analytics / events | Licence |
|---|---|---|---|---|---|---|
| **This product (today)** | Self-run only; no managed service exists yet | None set (see section 6) | Yes, BM25 plus vectors by weighted RRF, when a real embedding model is configured | Pin, boost, bury, hide, time windows, synonyms (API only, no UI) | Query log, click and conversion events, UBI 1.3.0 export | Apache 2.0 |
| **Algolia** | Hosted by Algolia [A1]; no self-host option found | Plans Free, Grow, Grow Plus, Elevate; metered on search requests and records (Grow: $0.50 per extra 1K searches, $0.40 per extra 1K records; Grow Plus: $1.75 per extra 1K searches); Elevate custom with annual contract [A1] | NeuralSearch, "hybrid semantic (vector) and keyword" [A2]; listed under Elevate [A1] | Rules to pin, hide, boost, bury, with validity periods [A3]; 10 rules per index on Free and Grow, 10,000 on Grow Plus and Elevate [A1] | Insights API click and conversion events [A4]; 7 to 90 days retention by plan [A1]; **export not found** | **Not stated on pages read (unverified)** |
| **Typesense Cloud** | Managed dedicated clusters, or self-host the same open-source binaries [T1, T2] | By cluster resources (memory, vCPU, nodes) and bandwidth; "We don't charge by records or search operations" [T1, T3]; dollar figures not captured | Vector search and hybrid (keyword plus embedding field) [T3, T4]; hybrid details read from a summary, **not verified verbatim** | Curation sets: pin, hide, replace query, time windows; synonyms [T5]; UI in Cloud only, self-host is API-only [T2] | Analytics rules and search, click, conversion and visit events [T6]; **no export endpoint found**; **conflict:** the GitHub README says it lacks server-based search analytics [T3], the current docs say otherwise [T6] | GPL-3.0 server [T3] |
| **Meilisearch Cloud** | Managed Cloud, or self-host free [M1, M2] | **Conflict between sources:** pricing page shows fixed monthly instance sizes from $20/month (XS) with a 14-day trial [M1]; billing docs also describe a usage plan ("Build") at $0.40 per extra 1K searches and $0.30 per extra 1K documents [M3] | "Full-text, vector and hybrid search" [M1, M4] | Search Rules: pin, boost, deboost, hide [M5]; 3 rules included per Cloud project, add-on $25/month for 10 [M6]; availability on self-host **not verified** | Analytics dashboard, click and conversion events via `POST /events` [M7]; **export not found**; analytics appears to be Cloud-only (**unverified**) | Community Edition MIT; Enterprise Edition BUSL 1.1 or commercial [M2] |
| **Elasticsearch, self-run** | Self-managed (also Elastic Cloud, not reviewed) | Resource-based subscriptions, prices by sales contact [E1] | RRF for hybrid search listed in the feature matrix [E1]; **which tier includes it not verified** | Query rules and pinned retriever listed [E1]; **tier not verified** | Not reviewed | Elastic License 2.0, SSPL or AGPLv3 [E2] |
| **OpenSearch, self-run** | Self-managed (managed offerings from cloud vendors not reviewed) | Free software; you pay for infrastructure | Hybrid search with normalisation and RRF [O2] | **No merchandising rules UI found** in core docs; Querqy rewriting plugin listed [O4] (not read) | User Behavior Insights (UBI) schemas and collector [O3] | Apache 2.0 [O1] |
| **Coveo** | Cloud platform; "hybrid deployments" refers to indexing on-premises content [C1] | No public prices ("Request Pricing"); annual or three-year subscriptions; units of 100K queries per month; commerce 100K queries and recommendations with 100K catalogue items [C1] | "Hybrid Search" listed [C1]; Catalog Semantic Encoder for commerce [C3] (page not read) | Featured results [C2]; Merchandising Hub with pin, boost, bury and more [C1, C3] | Behaviour, search and conversion insights; "Data Export, Snowflake Reader & Data Share" listed [C1]; mechanics not read | **Not stated on pages read (unverified)** |

**Sources (all read 2026-12-10):**

- [A1] https://www.algolia.com/pricing
- [A2] https://www.algolia.com/products/features/neuralsearch
- [A3] https://www.algolia.com/doc/guides/managing-results/rules/rules-overview/
- [A4] https://www.algolia.com/doc/guides/sending-events/getting-started/
- [T1] https://cloud.typesense.org/pricing
- [T2] https://typesense.org/docs/guide/typesense-cloud-vs-self-hosted.md
- [T3] https://github.com/typesense/typesense
- [T4] https://typesense.org/docs/30.2/api/vector-search.md
- [T5] https://typesense.org/docs/30.2/api/curation.md
- [T6] https://typesense.org/docs/30.2/api/analytics-query-suggestions.md
- [M1] https://www.meilisearch.com/pricing
- [M2] https://github.com/meilisearch/meilisearch
- [M3] https://www.meilisearch.com/docs/capabilities/platform/billing/pricing_model
- [M4] https://www.meilisearch.com/docs/capabilities/hybrid_search/overview.md
- [M5] https://www.meilisearch.com/docs/capabilities/search_rules/overview.md
- [M6] https://www.meilisearch.com/docs/capabilities/search_rules/pricing.md
- [M7] https://www.meilisearch.com/docs/capabilities/analytics/advanced/events_endpoint.md
- [E1] https://www.elastic.co/subscriptions (feature matrix read as text; tier columns were lost)
- [E2] https://www.elastic.co/pricing/faq/licensing
- [O1] https://github.com/opensearch-project/OpenSearch
- [O2] https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/index/ (navigation only; article body not read)
- [O3] https://docs.opensearch.org/latest/search-plugins/ubi/index/ (navigation only; article body not read)
- [O4] https://docs.opensearch.org/latest/search-plugins/
- [C1] https://www.coveo.com/en/pricing
- [C2] https://docs.coveo.com/coveo-platform/tune-relevance/manage-rules/result-ranking/manage-featured-result-rules.md
- [C3] https://docs.coveo.com/llms.txt (documentation index; linked pages not read)

**Open gaps in this table:** the licences of Algolia and Coveo (likely proprietary, but not stated on the pages read);
Typesense Cloud prices in dollars; which Elastic tier includes RRF and query rules; Meilisearch's pricing conflict and
self-host availability of Search Rules; event export for Algolia, Typesense and Meilisearch.

## 4b. The "agentic search" landscape (researched 2026-12-11)

Web research on 2026-12-11. Vendor and aggregator figures are marketing or second-hand, not verified.

- **OpenSearch itself.** Amazon OpenSearch Service added managed Agentic Search in November 2025 (from version 3.3):
  natural-language questions become OpenSearch queries, with the reasoning summarised
  ([AWS](https://aws.amazon.com/about-aws/whats-new/2025/11/opensearch-service-agentic-search)). The open-source project
  calls agentic search production-ready in 3.6, its first long-term-support release: query rewriting into sub-queries,
  reranking, fallback queries, memory across interactions and native MCP support
  ([OpenSearch](https://opensearch.org/blog/unpacked-at-open-source-summit-na-2026-inside-opensearchs-massive-leap-into-the-agentic-era/),
  [Aiven](https://aiven.io/blog/opensearch-36-agentic-applications-meet-long-term-support)). Hypothesis-B customers
  therefore already get "agentic search" from their engine. Not yet checked: what local OpenSearch 3.10.1 provides.
- **Commercial e-commerce search marketed as agentic.** Constructor (enterprise, an AI shopping agent; one source quotes
  $50,000+ a year), Bloomreach (agentic search with customer data), Nosto ("Huginn" agent), Luigi's Box (EU, GDPR; one
  source quotes from about $500 a month), Experro, Clerk.io and Klevu
  ([Luigi's Box](https://www.luigisbox.com/blog/agentic-search-platforms/),
  [Nosto](https://www.nosto.com/blog/constructor-alternatives/),
  [Bloomreach](https://www.bloomreach.com/en/blog/bloomreach-alternatives)). Rankings come from vendor-written pages.
- **Funded "agentic commerce" startups**, mostly a different problem (making shops readable and buyable by outside AI
  agents, not improving a shop's own search): firmly ($15M Series A, November 2026; Ask Agent adds natural-language
  discovery to shop sites), Wilgot ($3M seed, November 2026; brand visibility in AI assistants), ShopAgentic (EUR 1.9M
  pre-seed), Agent.Shop ($2M seed, aggregator source); agent payments and identity (Basis Theory, Nekuda, Skyfire, close
  to $50M combined per one overview)
  ([Rye](https://rye.com/blog/agentic-commerce-startups),
  [firmly](https://retailtechinnovationhub.com/home/2026/11/6/agentic-commerce-startup-firmly-announces-15-million-series-a-led-by-squarepoint-capital),
  [Wilgot](https://retailtechinnovationhub.com/home/2026/11/20/swedish-agentic-commerce-startup-wilgot-secures-3-million-in-seed-funding-round-led-by-industrifonden),
  [ShopAgentic](https://thenextweb.com/news/shopagentic-1-9m-pre-seed-agentic-commerce)).

**What it means here.** "Agentic" is a crowded word, and the engine under our target customers now ships it. The pitch
that holds for Hypothesis B is the layer OpenSearch does not give out of the box: merchandising rules, synonyms and
human-approved zero-result rewrites, multi-tenant keys, search analytics and UBI click events. A low-cost route to a
true agentic roadmap is to build on OpenSearch's agentic search and MCP rather than a separate agent (needs a spike).
The owner decided this in section 7, decision 2: keep the name and lead with that layer.

## 5. Proof points

> **Internal; needs a decision before any public use.** These numbers come from WANDS, ESCI and TREC Product Search
> 2023. The owner's rule is that these datasets are used for internal evaluation only and are never shown to customers.
> Copied from `docs/research/retrieval-benchmarks.md` (2026-12-05 to 2026-12-08). Metric: nDCG@10. Intervals are 95%
> paired bootstrap. ESCI and TREC are scored over pools, so absolute scores are higher than on a full catalogue and are
> not catalogue-scale numbers. The embedding model is Arctic Embed 2.0 medium.

**Model against BM25** (change against BM25 in brackets):

| Dataset | Queries | BM25 | Arctic alone | BM25 + Arctic (equal fusion) |
|---|---|---|---|---|
| WANDS (en, full catalogue, 42,994 products) | 480 | 0.677 | 0.781 (+0.103) | 0.777 (+0.100) |
| ESCI en (pool) | 300 | 0.596 | 0.694 (+0.098) | 0.655 (+0.059) |
| ESCI es (pool) | 300 | 0.542 | 0.667 (+0.126) | 0.632 (+0.090) |
| ESCI ja (pool), character split | 300 | 0.515 | 0.611 (+0.096) | 0.603 (+0.089) |
| TREC 2023 (pool) | 60 | 0.761 | 0.811 (+0.050) | 0.807 (+0.046) |

Every interval for the model against BM25 excludes zero. **TREC is weak:** its model-alone interval is +0.004 to
+0.090, wide because there are only 60 queries.

**Weighted fusion (the service default, vector weight 3), held out against equal fusion:**

| Set | Held-out against equal (95% interval) |
|---|---|
| WANDS | +0.013 (+0.003 to +0.022) |
| ESCI en | +0.030 (+0.018 to +0.041) |
| ESCI es | +0.033 (+0.021 to +0.046) |
| TREC 2023 | -0.003 (-0.016 to +0.008) |

The weight 3 was picked from these same sets, so the default itself is not a held-out number. TREC shows no clear
change.

**Japanese (weak or mixed results):**

- Keyword search with character pairs (bigrams) against single characters, BM25 only on the ESCI ja pool: 0.594 against
  0.515, +0.080 (interval +0.059 to +0.101).
- With bigram BM25, equal fusion beats the model alone: +0.025 (interval +0.009 to +0.040).
- Weighting the model more no longer helps in Japanese: held-out against equal fusion is +0.001 (-0.006 to +0.008), and
  w=3 scores 0.632 against 0.635 for w=1. Both halves chose weight 2, which is why Japanese and Chinese queries use
  weight 2; the differences between weights 1 to 2 (0.635 to 0.637) and 3 (0.632) are within noise.
- On the shortest third of Japanese queries, w=3 trails equal fusion: -0.016 (interval -0.038 to +0.004).
- Chinese uses the same tokenizer and weight but has not been benchmarked.

**Results that argue against claims:**

- The model-free hashing embedder (the default without a real model) scores 0.610 fused with BM25 against BM25's 0.677
  on WANDS (-0.067, interval -0.085 to -0.050). Hybrid search needs a real embedding model; that is why vectors are off
  by default without one.
- Offline LLM query expansion lowered hybrid nDCG@10 on WANDS by 0.046 (interval -0.060 to -0.033). The intent layer
  stays off.
- Not measured: full-catalogue TREC, real head and tail traffic (no query log), the Discovery catalogue itself, Chinese,
  and any comparison against a competitor's engine.

## 6. Pricing hypothesis (options only, no recommendation)

**Cost floor.** From `docs/DISCOVERY_PHASE2_COST_MODEL.md` (an estimate prepared 2026-11-02, not a measurement; sized
for 2,500 to 25,000 documents on one small OpenSearch node, Azure list prices for `eastus`):

| Hosting option | Estimated monthly cost (USD) |
|---|---|
| Lean, on demand: OpenSearch on an Azure B2s VM, about 40 hours a month | about 12 |
| Lean, scale to zero on Container Apps | about 4 to 9 |
| Always on, Azure B2s VM with 64 GiB disk | about 41 |
| Always on, Amazon OpenSearch `t3.small.search` | about 28 (third-party prices, unverified) |
| Add PostgreSQL once real catalogue data needs an authoritative store | add about 16 to 19 (compute price unverified) |

These figures cover one small single-node cluster with no high availability, no support and no operations time. A
paid service would also need multi-account capacity planning, backups, monitoring and an embedding model host; none of
those are costed yet. Treat the always-on figures (about 28 to 41 per month per cluster) as the lowest floor, not the
real cost.

**Options to evaluate** (all hypotheses):

1. **Free tier plus usage. Chosen by the owner 2026-12-11 (decision 6); no prices are set.** A free allowance of
   searches and records, then metered usage. Familiar to buyers of Algolia and Meilisearch's usage plan. The API now
   has the mechanics: a `free` plan with optional caps on products and monthly searches, a `usage` plan with no caps,
   and per-account monthly counters of searches and events (see `docs/CATALOG_API.md`). Caps are off by default and
   no allowance size is decided. There is no billing, and plans change only through an operator command.
2. **Per search.** A price per 1,000 searches. Simple to explain; revenue tracks the cost driver only loosely, since the
   node size is set by heap, not by query volume.
3. **Per record.** A price per 1,000 products indexed. Closer to memory use when vectors are on; penalises large
   catalogues with low traffic.
4. **Flat tiers.** Fixed monthly tiers by catalogue size and features (for example, vectors and event export in higher
   tiers), as Typesense Cloud and Meilisearch's instance plans do by resource size. Predictable for buyers; needs
   limits enforced per tier.
5. **Self-run with paid support** (implied by the Apache 2.0 licence): free software, revenue from support or a hosted
   option later. Decided 2026-12-11: self-run first, with optional paid support planned (not available yet, no terms or
   price set); a managed service may come later (decision 5). The pricing model is decided (option 1, decision 6);
   no price is set.

## 7. Decisions for the owner

Decided on 2026-12-11 (2, 4, 5, 6, 10, 11, 12); the rest are open.

1. **Open. Public use of this document:** approve, edit or reject each public claim before the landing page uses it.
2. **Decided 2026-12-11 (after section 4b): keep the name "Agentic Search Discovery"; lead the copy with the
   merchandising and analytics layer.** Copy must still say plainly that the agentic capability is on the roadmap and
   not built today.
   Also decided 2026-12-11: public copy does not name the underlying engine; it says "our core search engine".
   Technical docs (README, quickstart, API reference) still name it.
3. **Open. Benchmarks:** whether any benchmark number may ever be shown publicly, given the rule that WANDS, ESCI and
   TREC are internal only; or whether to build a public benchmark on data the owner may publish.
4. **Decided 2026-12-11: first customer is Hypothesis B** (teams already on OpenSearch, or required to keep data in
   their own environment). Still untested with customers; how to test it (interviews, a pilot) is not decided here.
5. **Decided 2026-12-11: hosting is self-run first.** Customers run it themselves under Apache 2.0, with optional paid
   support planned (not available, no terms or price). A managed service may come later.
6. **Decided 2026-12-11: pricing model is free tier plus usage (option 1 in section 6).** No prices are set, and the
   size of the free allowance is not decided; any price still needs the owner's sign-off.
7. **Open. Competitor claims:** whether the comparison table may appear publicly at all, and if so who re-verifies it
   before each publication.
8. **Open. Prerequisites for a public launch:** whether a scoped public key (browser events and search), a connected
   identity provider and the Postgres store must land first. Per-account quotas now exist in the API (decision 6). For a self-run launch the customer
   operates their own identity provider, quotas and stores, so those prerequisites apply to a later managed service.
9. **Open. Japanese positioning:** whether to market Japanese support given mixed fusion results, and whether to
   benchmark Chinese before claiming it.
10. **Decided 2026-12-11: Keycloak is the identity provider for sign-in.**
11. **Decided 2026-12-11: local only for now.** Sign-in and the rest run on the owner's machine; nothing is deployed
    to a cloud and no live customer environment exists.
12. **Decided 2026-12-11: landing page claims are limited to built features.** The agentic capability stays described
    as a roadmap item, not as a product.
13. **Decided 2026-12-11: public hostname `discovery.koraiq.dev`** (the owner's domain `koraiq.dev`). Planned layout:
    the landing page, sign-up and demo on `discovery.koraiq.dev`; the API on `api.discovery.koraiq.dev` once it is
    hosted separately. Sibling products may use other subdomains of `koraiq.dev`. Nothing is configured: no DNS
    record, no hosting and no certificate yet, and decision 11 (local only) still holds. `.dev` is on the browsers'
    HSTS preload list, so every host under it must serve HTTPS from day one.
    Cloudflare Pages is prepared for the landing page, not deployed ([CLOUDFLARE_LANDING.md](../CLOUDFLARE_LANDING.md)).
14. **Decided 2026-12-16: offer both a hosted service and self-run (including on-premises).** One codebase serves
    both: self-run keeps the single-container default (`DISCOVERY_ROLE=all`), and hosted runs the control and regional
    data planes in [HOSTED_PLAN.md](HOSTED_PLAN.md). Self-run is what exists today (decision 5); the hosted service is
    planned, not available, and decision 11 (local only) holds until decision 19 is made.
15. **Open. Customer for the hosted service:** decision 4's customer (teams on OpenSearch or keeping data in their own
    environment) stays the self-run and on-premises customer. Which customer the hosted service targets first is open.
16. **Open. Licence:** stay Apache 2.0 (open self-run code, revenue from the hosted service and support; anyone may also
    host the code) or change the licence.
17. **Open. Cloud and first region:** Azure (existing Terraform; OpenSearch from a managed provider or self-run) or AWS
    (managed OpenSearch Service; no infrastructure code yet); the first region goes where the design partners are.
18. **Open. Prices** for the free and usage tiers (decision 6 set the model only).
19. **Open. Azure hold:** lifting it for staging (phase 2 of the plan). Phase 1 needs no cloud.
20. **Decided 2026-12-24: design partner contact on the landing page.** Contact by email at `discovery@koraiq.dev`. The
    page may promise help loading a catalogue and setting up search in the partner's environment, and that feedback
    shapes what is built next. It promises no price, service level or time.
