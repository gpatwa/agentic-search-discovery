# Backlog

Work the owner has accepted as future scope but not scheduled. Nothing here is built. Add an item when it is agreed, and
remove it when the pull request that delivers it merges.

## Self-serve catalogue API (follow-ups to [CATALOG_API.md](CATALOG_API.md))

- **Sign-up protection:** rate limiting, abuse controls and email verification on `POST /v1/accounts`. Until then,
  keep `DISCOVERY_SIGNUP_ENABLED` off anywhere public. Use an existing framework rather than building these:
  - Sign-up, email verification and bot or brute-force protection from an identity provider: Microsoft Entra External
    ID (the API already validates Entra tokens for staff), or self-hosted Keycloak or Ory Kratos. The API would then
    issue `dsk_` keys only to a signed-in user.
  - Rate limiting from a library such as `slowapi` for FastAPI, or at the edge (Azure API Management, or a Front Door
    WAF rule).
- **Background rebuilds:** profile changes and re-indexing run inside the request. Large catalogues need a background
  job with progress (`_reindex` with `wait_for_completion=false`, or a worker for re-embedding), and a lock that holds
  across API processes.
- **Measure `compact` memory:** the k-NN native memory statistic read 0 on OpenSearch 3.10.1, so the memory saving of
  the `compact` profile is unmeasured. See `docs/CATALOG_API.md`.
- **Postgres account store:** SQLite suits one API process. Several processes or hosts need a Postgres implementation
  of the `AccountStore` protocol.
- **Account deletion:** remove an account, its keys, its product index and its search log.
- **Facets, follow-ups:** facet counts exist (see CATALOG_API.md). Left: disjunctive facets (counts for the other
  values of a key being filtered, so selecting "Sofas" still shows "Tables (3)"); numeric range buckets and
  histograms (today a number gives only min, max and count); case-insensitive grouping (needs a keyword normalizer,
  so a rebuild); and facets over all matches for hybrid search, not just the top 100.
- **Keyword search over attribute values:** attributes are filter-only; they are not in the searched fields or the
  embedded text, so "Sofas" in a category does not help a query find a product.
- **Changing an attribute's type:** the first value seen fixes a key's type, and conflicting products are rejected at
  load. Changing it (text to number, say) needs a rebuild that rewrites the stored values; there is no route for that.
- **Zero-result rewrites, follow-ups:** the offline suggestion job, review routes and the once-only fallback exist (see
  CATALOG_API.md). Left: measure the rescued share on real traffic (`rescued_searches` against zero-result searches)
  and whether rescued searches get clicks; scheduled suggestion runs per account; a UI for review. Blanket expansion
  stays off (it lowered hybrid nDCG@10 by 0.046 on WANDS).
- **Filter extraction from natural-language queries:** for example "red sofa under $500" to a query plus filters.
  The filters themselves exist now (`filters` on search); what is left is the model step that proposes them from the
  query and the check that keeps its output inside the account's attribute keys and values.
- **Click and conversion events:** an endpoint for `query_id` plus clicked product, so analytics can report
  click-through and low-engagement queries, not only zero results.
- **Per-account quotas:** limits on product count, request rate and index size.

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
