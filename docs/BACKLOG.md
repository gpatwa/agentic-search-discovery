# Backlog

Work the owner has accepted as future scope but not scheduled. Nothing here is built. Add an item when it is agreed, and
remove it when the pull request that delivers it merges.

## Self-serve catalogue API (follow-ups to [CATALOG_API.md](CATALOG_API.md))

- **Sign-up, what is left:** the API verifies sign-in tokens and rate-limits sign-up and key creation (see
  CATALOG_API.md). Not done:
  - Connect a real identity provider tenant (Microsoft Entra External ID, or self-hosted Keycloak or Ory Kratos), and
    build a sign-up page or flow that obtains the token and calls `POST /v1/accounts`.
  - Edge rate limiting or a WAF in front of the API (Azure API Management or a Front Door rule).
  - Per-key search rate limits.
- **Server-side catalogue sync:** partial attribute updates, bulk delete and full catalogue sync exist (see
  CATALOG_API.md). Left:
  - Scheduled sources (cloud storage, SFTP, a shop platform): wait for the first design partner to name one.
  - Parallel batches into one sync: they are sent one after another today.
- **Background rebuilds, what remains:** a queued job is not handed to another process when its process stops (it is
  failed after three lease periods).
- **Measure `compact` memory:** the k-NN native memory statistic read 0 on OpenSearch 3.10.1, so the memory saving of
  the `compact` profile is unmeasured. See `docs/CATALOG_API.md`.
- **Postgres store, follow-ups:** the store exists (see [POSTGRES_STORE_DESIGN.md](POSTGRES_STORE_DESIGN.md)). The copy command
  (#96) and the automatic copy at start-up (#121) exist. Left: shared rate limits for several hosts (Redis); and
  passwordless cloud sign-in to the database (for example Entra tokens).
- **Account deletion, follow-ups:** deletion exists (see CATALOG_API.md). Left: a grace period or undo; removing an
  account's queries from OpenSearch query-insights data and from backups.
- **Facets, follow-ups:** facet counts exist (see CATALOG_API.md). Left: case-insensitive grouping (needs a keyword normalizer,
  so a rebuild); facets over all matches for hybrid search, not just the top 100; and batching the disjunctive
  recounts into one `_msearch` (hybrid search now sends up to 2 + 2N sequential requests for N filtered facet keys,
  at most 10; keyword search with merchandising rules, 1 + N).
- **Searchable attributes, follow-ups:** keyword search over chosen text attributes exists (see CATALOG_API.md).
  Left: a weight per attribute; attributes in the embedded text; a relevance benchmark, such as WANDS `product_class`.
- **Changing an attribute's type:** a full catalogue sync does it, since its index starts empty (see CATALOG_API.md).
  Left: there is no way to change one key's type without sending the whole catalogue again.
- **Zero-result rewrites, follow-ups:** the offline suggestion job, review routes and the once-only fallback exist (see
  CATALOG_API.md). Left: measure the rescued share on real traffic (`rescued_searches` against zero-result searches)
  and whether rescued searches get clicks; scheduled runs exist behind two gates (an operator-named provider and a
  per-account opt-in); owner sign-off on their defaults (daily, 50 queries, 3 candidates, 50 pending, the disclosure
  text); a local chat model for self-run, if wanted (none is bundled). Blanket expansion
  stays off (it lowered hybrid nDCG@10 by 0.046 on WANDS).
- **Autocomplete, follow-ups:** suggest exists (see CATALOG_API.md, Autocomplete and query suggestions). Left: a
  `search_as_you_type` or edge n-gram field for very large catalogues (needs a rebuild); typo tolerance in prefixes; logging which suggestion a shopper
  picked (UBI events need a product from a search's results, so a suggestion pick does not fit them today); a
  separate per-IP limit for suggest if the shared public-key limits prove tight; owner sign-off on the mining
  thresholds (5 searches on 2 days) and on suggest not being metered. The thresholds count searches, not people (no
  end-user identity), so one person can still make a completion; the merchant's block list is the control today.
  Mining now runs on its own on the control plane (`app/jobs`), with status, "Refresh now" and block-list screens in
  the console. Left: a review step so new completions wait for a person, as rewrites do;
  a shared list of offensive words applied by default.
- **Refinement chips (Pinterest-style guided search, agreed 2026-12-21):** chips under the search box that narrow a
  query, such as "Crochet" for "christmas ideas", like Pinterest's guided search. Not facets: no counts and no
  attribute fields; the chips come from search behaviour. Offline only, no model:
  - Mine: for each mined query Q, take the mined queries that are Q plus one or two words (from the same job as query
    completions, `app.suggestions.mine`, with the same thresholds, privacy filter and block list). The extra words are
    the chips. Keep a chip only if Q plus the chip still finds products.
  - Serve: return `refinements` with search results (or from a small data-plane route), not metered or logged beyond
    search itself.
  - Request shape: the chip travels as its own field (for example `refine: ["crochet"]`); the query `q` is not
    rewritten, so the original query and the refinement are measured separately. Log the refinement and the step depth
    (as Pinterest's `add_refine` and `journey_depth` do).
  - Console: chips per query, block a chip, and which chips lead to clicks.
  - Order: after disjunctive facets. Move it first if the target customers browse for inspiration (home decor,
    fashion) more than they search a catalogue.
- **Filter extraction from natural-language queries:** price limits ("red sofa under $500") are read by fixed rules
  (see CATALOG_API.md, Price limits). Left: other attributes, such as colour or size, and vague prices ("cheap"). If
  search logs show the need, a model could propose price ranges offline, for a person to approve.
- **Click and conversion events, follow-ups:** the scoped public key and CORS are built (see CATALOG_API.md, Public
  keys and browsers) and wait for the owner's security review. Remaining: impressions (what was shown, not only what
  was clicked) and attribution beyond the same `query_id` (for example a purchase later in a visit). Follow-ups for
  public keys: a quota per public key, separate from the account's; signed or verified events (for example
  server-issued tokens); bot detection.
- **Per-account quotas, what remains:** shipped: plans (`free`, `usage`), monthly search and event counters, and
  free-plan limits on products and searches per month, off by default (see CATALOG_API.md, Plans and usage). Request
  rate per key already exists. Left: index size and storage quotas, and a scoped usage export or billing.

- **Query understanding, follow-ups:** plural matching and product-type ranking exist (see CATALOG_API.md, Keyword
  matching). Misspelled words are corrected from the catalogue's own words (Spelling, same document). Left: offline
  model labels for popular queries (reviewed by a person, served from a snapshot). On WANDS perfect labels would add at most 0.026 to keyword search and 0.007 to hybrid search (see
  [research/retrieval-benchmarks.md](research/retrieval-benchmarks.md)), so real search logs should decide first.

## Agentic roadmap (spike 2026-12-11, see [research/agentic-search-spike.md](research/agentic-search-spike.md))

- **MCP tools (recommended first):** built: `POST /v1/mcp`, off by default (`DISCOVERY_MCP_ENABLED`), with read tools
  over analytics, rules, synonyms and rewrites, a search preview, and proposal-only writes (a `suggested` rewrite, a
  disabled rule, a disabled synonym set). See CATALOG_API.md, MCP tools. Waiting for the owner's sign-off on the auth
  surface and the proposal-only scope. Follow-ups: OAuth for hosted clients; a per-key rate limit on tool calls; the 2026-07-28 MCP revision (stateless, no
  `initialize`); an audit trail of MCP writes beyond the API log and the rewrite's `source`.
- **Customer-enabled agentic backend (optional):** let a customer route searches through their own OpenSearch agentic
  pipeline and model, as a setting they switch on. The query-time model call is theirs, in their cluster.
- **Real-model test:** check DSL quality from a real model on the fixture catalogue. Needs the owner's approval for a
  model download or an API key.

## Search engines: Meilisearch support (agreed 2026-12-10)

Meilisearch would run as a second engine behind the same API, not as a fork: the layer above the engine (accounts,
merchandising, rewrites, analytics, evaluation) stays this repository's. Do the items in this order; each later one
depends on the earlier ones. The engine interface (`app.engine.SearchEngine`, see
[DISCOVERY_ARCHITECTURE.md](DISCOVERY_ARCHITECTURE.md)) is done.

- **Meilisearch benchmark (decision gate):** before any adapter, run WANDS and ESCI (en, es, ja) on Meilisearch
  Community Edition in Docker: keyword only, and hybrid with the same Arctic Embed vectors supplied by us. Compare
  nDCG@10 with the current BM25 and weighted-RRF numbers in `docs/research/retrieval-benchmarks.md`, and check
  Japanese with its built-in tokenizer. Needs the owner's go-ahead for the image pull; the owner decides go or no-go
  from the result.
- **Meilisearch adapter (Community Edition only):** implement the engine protocol on Meilisearch, behind a setting
  such as `DISCOVERY_SEARCH_ENGINE=opensearch|meilisearch`. Map: products and attributes to documents and filterable
  attributes; facets; synonyms; vectors as user-provided embeddings; rebuilds to a new index plus an index swap;
  account deletion to deleting the account's indexes. Known differences to settle in the design, checked against the
  docs at the time: Meilisearch blends keyword and vector results with its own ratio rather than our weighted RRF, so
  either accept its blend or fuse in our layer; merchandising rules and approved rewrites stay in our layer for both
  engines. Same tests, run against both engines, plus a live check.
- **Licence boundary:** use only the MIT-licensed Community Edition. The Enterprise Edition is under BUSL-1.1 and
  needs a commercial agreement for production; sharding (one index across machines) is Enterprise-only. So each index
  runs on one machine. Any use of Enterprise binaries needs the owner's explicit approval (licensing gate).
- **Ideas to borrow, engine-independent:** prefix search as you type (ties in with autocomplete);
  browser-safe limited keys in the style of Meilisearch tenant tokens (this is phase 2 of click and conversion events,
  and also covers search from a browser); an InstantSearch-compatible response so existing front-end widgets work.

## Infrastructure

- **Pilot search VM on OpenSearch 3.10.1:** local development moved to 3.10.1 on 2026-12-09, but
  `infra/terraform/azure-discovery-pilot/search-vm.cloud-init.tftpl` still runs 2.15.0. Azure work is on hold; when it
  resumes, upgrade the VM and re-check first start with the security plugin on (the 2.15 notes in
  `DISCOVERY_SEARCH_VM_NETWORKING.md` may not hold for 3.x).

## Security and governance

- **Permission filtering (document-level access control):** each user sees only the documents they may open in the
  source system. Needed before workplace search over sources such as SharePoint, Google Drive or Confluence. Evaluate
  existing connector frameworks (Onyx, Elastic connectors, Airbyte, LlamaIndex readers) before building anything; their
  permission sync is often limited to paid editions or some connectors.
