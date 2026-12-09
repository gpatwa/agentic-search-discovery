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
- **Hybrid search for customer catalogues:** `/v1/catalog/search` is lexical (BM25) only. Wire in the embedding model
  and weighted RRF fusion, as product search does.
- **Postgres account store:** SQLite suits one API process. Several processes or hosts need a Postgres implementation
  of the `AccountStore` protocol.
- **Account deletion:** remove an account, its keys and its product index.
- **Per-account quotas:** limits on product count, request rate and index size.

## Security and governance

- **Permission filtering (document-level access control):** each user sees only the documents they may open in the
  source system. Needed before workplace search over sources such as SharePoint, Google Drive or Confluence. Evaluate
  existing connector frameworks (Onyx, Elastic connectors, Airbyte, LlamaIndex readers) before building anything; their
  permission sync is often limited to paid editions or some connectors.
