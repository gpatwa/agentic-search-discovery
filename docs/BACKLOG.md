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
- **Re-index a catalogue:** rebuild an account's index with vectors for the current model, for indexes created
  before a model was configured or after the model changes. Until then they stay keyword-only.
- **Vector profiles a customer can pick:** `accurate` (Lucene HNSW, uncompressed, today's behaviour), `compact`
  (FAISS with compression or on-disk mode, for large catalogues) and `exact` (comparison with every vector, for small
  catalogues). Named profiles rather than engine names, so the engine or the search backend can change underneath.
  Needs the re-index item above, since the engine is fixed when an index is created, and a benchmark of each profile's
  recall and memory before customers are told what it costs.
- **Postgres account store:** SQLite suits one API process. Several processes or hosts need a Postgres implementation
  of the `AccountStore` protocol.
- **Account deletion:** remove an account, its keys and its product index.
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
